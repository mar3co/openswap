"""Pure helpers for the macOS extra. Import-safe without rumps.

The rumps app lives in ``openswap.menubar``, which re-exports these names so
existing tests and the popover keep importing from ``openswap.menubar``.
"""

from __future__ import annotations

import json
import logging
import os
import plistlib
import re
import shutil
import sys
import threading
import time
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openswap import oauth, pace, printer
from openswap.exceptions import ClaudeSwitchError, CredentialReadError
from openswap.kickoff import (
    KICKOFF_RETRY_BACKOFF_S,
    KickoffResult,
    invoke_kickoff,
    kickoff_account_eligible,
    kickoff_backoff_active,
    kickoff_failure_requires_relogin,
    kickoff_failure_signature,
    kickoff_is_due,
    kickoff_pass_complete,
    kickoff_retry_backoff,
    kickoff_time_options,
    kickoff_time_value,
    kickoff_uses_default_login,
    parse_kickoff_time,
)
from openswap.codex.desktop_app import (
    DesktopCapability,
    capability_is_fresh,
)
from openswap.autoswitch import record_manual_switch
from openswap.credentials import looks_like_api_key
from openswap.settings import atomic_write_json
from openswap.engine import (
    SENTINEL_NOTES,
    USAGE_API_KEY,
    USAGE_FOREIGN_CREDENTIAL,
    USAGE_LIVE_CREDENTIAL_MISSING,
    USAGE_NO_CREDENTIALS,
    USAGE_RELOGIN_REQUIRED,
)
from openswap.engine.identity import normalized_identity
from openswap.poll_policy import SERVE_TTL_S

REFRESH_CHOICES: tuple[int, ...] = (30, 60, 300)
AUTO_THRESHOLD_CHOICES: tuple[int, ...] = (80, 90, 95, 98)
AUTO_STRATEGY_CHOICES: tuple[tuple[str, str], ...] = (
    ("best", "Most quota left"),
    ("consume-first", "Burn weekly first"),
    ("soonest-5h", "Burn 5-hour first"),
)
AUTO_STRATEGY_HINTS: dict[str, str] = {
    "best": "Picks the account with the most quota left.",
    "consume-first": "Picks the account whose 7-day window resets soonest.",
    "soonest-5h": "Picks the account whose 5-hour session resets soonest.",
}
_HOLD_WINDOW = {
    "consume-first": "weekly",
    "soonest-5h": "5-hour",
}
TITLE_PCT_CHOICES: tuple[str, ...] = ("off", "5h", "7d", "both")
MENU_BAR_PROVIDER_CHOICES: tuple[str, ...] = ("claude", "chatgpt", "both", "logo")
MENUBAR_SETTINGS_FILENAME = "menubar_settings.json"


def chatgpt_suggestions_effective(settings: "MenuBarSettings") -> bool:
    """Suggestions require desktop features and both ChatGPT switches."""
    return chatgpt_tab_desktop(settings) and bool(
        getattr(settings, "chatgpt_auto_enabled", False)
    )


def codex_auto_hint(settings: "MenuBarSettings", *, codex_enabled: bool) -> str:
    """The Codex auto-switch row's hint; a running Codex pauses suggestions, never the reverse."""
    if not chatgpt_suggestions_effective(settings):
        return "Uses the same rotation settings as Claude Code."
    if codex_enabled:
        return "ChatGPT suggestions are paused while this is on."
    return "Turn off ChatGPT suggestions to auto-switch Codex."


def chatgpt_tab_desktop(settings: "MenuBarSettings | None") -> bool:
    """Whether the ChatGPT tab is about the desktop app (True) or Codex CLI.

    Desktop features and **Enable ChatGPT switching** decide what the tab,
    still titled Codex, does: either off, a card click selects that login for
    Codex CLI and the footer toggle is Codex auto-switching; on, a click
    reopens the ChatGPT app and the toggle is ChatGPT suggestions.
    """
    return bool(getattr(settings, "desktop_features_enabled", False)) and bool(
        getattr(settings, "chatgpt_switching_enabled", False)
    )


def chatgpt_manual_activation_allowed(
    settings: "MenuBarSettings",
    capability: DesktopCapability,
    *,
    now: float,
) -> bool:
    """True only when the persisted parent is on and a fresh process observation exists."""
    if not chatgpt_tab_desktop(settings):
        return False
    if not capability_is_fresh(capability, now=now):
        return False
    return capability.state in ("running", "stopped")


def apply_chatgpt_activation(
    cards: list[dict],
    settings: "MenuBarSettings",
    capability: DesktopCapability,
    *,
    now: float,
) -> list[dict]:
    """Mark capability-blocked rows while preserving the parent-off Settings route."""
    if not chatgpt_tab_desktop(settings):
        return cards
    if chatgpt_manual_activation_allowed(settings, capability, now=now):
        return cards
    marked = []
    for card in cards:
        shown = dict(card)
        shown["activation_disabled"] = True
        marked.append(shown)
    return marked


def desktop_capability_status_copy(capability: DesktopCapability) -> str:
    """Operator-facing capability status. Never includes paths or exception text."""
    if capability.state == "checking":
        return "Checking ChatGPT…"
    if capability.state == "unsupported":
        return "ChatGPT switching isn’t available on this Mac."
    if capability.state == "missing":
        return "ChatGPT isn’t installed."
    if capability.reason == "legacy_chat_app":
        return "This is the older ChatGPT app. Update ChatGPT to switch accounts."
    if capability.reason in ("helper_missing", "helper_not_executable"):
        return "This ChatGPT build is missing its Codex tools."
    if capability.reason in ("known_incompatible_build", "incompatible_backend"):
        return "This ChatGPT build isn’t compatible with switching."
    if capability.reason == "probe_failed":
        return "ChatGPT compatibility couldn’t be checked."
    if capability.reason == "unsupported_config":
        return "This Codex configuration isn’t supported for switching."
    if capability.reason in (
        "signature_check_failed", "signature_unverified", "unexpected_publisher",
    ):
        return "ChatGPT couldn’t be verified."
    if capability.state == "invalid":
        return "ChatGPT isn’t ready for switching."
    if capability.state == "stopped":
        return "Switch and open ChatGPT"
    if capability.state == "running":
        return "Restart ChatGPT"
    return "Checking ChatGPT…"


def menubar_settings_path(backup_root: Path) -> Path:
    """Extra display + kickoff file. Not ``settings.json`` (shared policy)."""
    return backup_root / MENUBAR_SETTINGS_FILENAME


def title_shows_5h(title_pct: str) -> bool:
    return title_pct in ("5h", "both")


def title_shows_7d(title_pct: str) -> bool:
    return title_pct in ("7d", "both")


def combine_title_pct(show_5h: bool, show_7d: bool) -> str:
    """Map the two extra toggles back to the stored ``title_pct`` value."""
    if show_5h and show_7d:
        return "both"
    if show_5h:
        return "5h"
    if show_7d:
        return "7d"
    return "off"
REFRESH_LABELS: dict[int, str] = {30: "30 seconds", 60: "60 seconds", 300: "5 minutes"}


def _remote_tasks_status_copy(
    snapshot: dict, *, enabled: bool, paused: bool,
) -> str:
    """Render only bounded status fields; never expose job/provider payloads."""
    process = snapshot.get("process_state")
    if process not in {"stopped", "starting", "running", "stopping", "stale", "unavailable"}:
        process = "unavailable"
    provider = snapshot.get("provider")
    provider_available = isinstance(provider, dict) and provider.get("available") is True
    diagnostic = provider.get("diagnostic_code") if isinstance(provider, dict) else None
    if not isinstance(diagnostic, str) or not diagnostic.isascii() or len(diagnostic) > 64:
        diagnostic = "unavailable"
    diagnostic = "".join(c for c in diagnostic if c.isalnum() or c in "_-") or "unavailable"
    active = snapshot.get("active_job")
    active_state = active.get("state") if isinstance(active, dict) else None
    if not isinstance(active_state, str) or active_state not in {
        "queued", "claimed", "starting", "running", "waiting_for_approval",
        "cancel_requested", "succeeded", "failed", "cancelled", "interrupted",
        "expired",
    }:
        active_state = "idle" if active is None else "unknown"
    # Where the running task came from (kind and client name, never its text).
    origin = _remote_task_origin(active.get("origin")) if isinstance(active, dict) else ""
    queue = snapshot.get("queue_depth")
    if type(queue) is not int or queue < 0:
        queue = 0
    provider_label = "available" if provider_available else diagnostic
    operation = snapshot.get("operation")
    if not isinstance(operation, str) or operation not in {
        "worker_enable_or_disable", "worker_admission_update", "worker_stop_requested",
        "worker_account_update", "worker_folder_update", "worker_unpair", "worker_control_busy",
        "worker_limit_update", "worker_status_checking",
    }:
        operation = None
    notice = snapshot.get("diagnostic_notice")
    if not isinstance(notice, str) or not notice.isascii() or len(notice) > 64:
        notice = None
    if notice is not None:
        notice = "".join(c for c in notice if c.isalnum() or c in "_-") or None
    remote = snapshot.get("remote_connectivity")
    service = ""
    if remote in {"online", "offline", "revoked", "expired"}:
        service = f" · service {remote}"
        seen = snapshot.get("remote_last_seen_at")
        if isinstance(seen, str) and len(seen) <= 40:
            try:
                from datetime import datetime
                parsed = datetime.fromisoformat(seen.replace("Z", "+00:00"))
                if parsed.tzinfo is not None:
                    service += f" · last seen {parsed.isoformat()}"
            except ValueError:
                pass
    tail = f" · {operation}" if operation else (f" · {notice}" if notice else "")
    return (
        f"{'enabled' if enabled else 'disabled'} · {process} · "
        f"admission {'paused' if paused else 'open'} · provider {provider_label} · "
        f"job {active_state}{origin} · queue {min(queue, 999)}{service}{tail}"
    )


_ORIGIN_KINDS = frozenset({"slack", "assistant", "portal", "test"})


def _remote_task_origin(origin) -> str:
    """`` from ChatGPT (assistant)`` for a task's submission origin, or ``""``.

    The label is the client's display name: bounded and stripped of anything
    unprintable before it reaches the menu.
    """
    if not isinstance(origin, dict) or origin.get("kind") not in _ORIGIN_KINDS:
        return ""
    label = origin.get("label")
    label = "".join(c for c in label[:100] if c.isprintable()).strip() if isinstance(label, str) else ""
    return f" from {label} ({origin['kind']})" if label else f" from {origin['kind']}"


# A job's state in plain words, for Settings › Remote's status line and Active job row.
_JOB_WORDS = {
    "queued": "task queued", "claimed": "task starting", "starting": "task starting",
    "running": "task running", "waiting_for_approval": "waiting for approval",
    "cancel_requested": "stopping the task", "succeeded": "task finished", "failed": "task failed",
    "cancelled": "task stopped", "interrupted": "task interrupted", "expired": "task expired",
}
_PROVIDER_WORDS = {"live_adapter_disabled": "live tasks off", "provider_unavailable": "account unavailable"}


def remote_job_words(snapshot: dict) -> str:
    """The active job in plain words, or "none"."""
    active = snapshot.get("active_job")
    if not isinstance(active, dict):
        return "none"
    return _JOB_WORDS.get(active.get("state"), "a task")


def _checking_live(snapshot: dict) -> bool:
    live = snapshot.get("live_setup")
    return isinstance(live, dict) and live.get("checking") is True


def remote_status_line(snapshot: dict, *, enabled: bool, paused: bool,
                       now: datetime | None = None) -> tuple[str, str]:
    """Settings › Remote's one status line: ``(tone, text)``, tone a palette key (ok, warn, crit, muted).

    Actionable states win over routine ones; the full fields stay in
    ``_remote_tasks_status_copy`` (behind Details).
    """
    operation = snapshot.get("operation")
    process = snapshot.get("process_state")
    connectivity = snapshot.get("remote_connectivity")
    if operation == "worker_status_checking":
        return "muted", "Checking…"
    if operation is not None:
        return "muted", "Applying a change…"
    if not enabled:
        return "muted", "Off"
    if process in ("starting", "stopping"):
        return "muted", f"{process.capitalize()}…"
    if process in ("stopped", "stale"):
        return "crit", "Not running"
    if process != "running":
        return "warn", "Status unavailable"
    if _checking_live(snapshot):
        # The check pauses the worker itself, so "paused" would read as the owner's own pause.
        return "muted", "Running the live task check…"
    suffix = " · paused" if paused else ""
    if connectivity == "revoked":
        return "crit", "Running · removed in OpenTag"
    expires = _remote_key_expiry(snapshot)
    if connectivity == "expired" or (expires is not None and expires <= (now or datetime.now(timezone.utc))):
        return "crit", "Running · key expired" + suffix
    if connectivity == "offline":
        return "warn", "Running · offline" + suffix
    provider = snapshot.get("provider")
    if not (isinstance(provider, dict) and provider.get("available") is True):
        code = provider.get("diagnostic_code") if isinstance(provider, dict) else None
        return "warn", "Running · " + _PROVIDER_WORDS.get(code, "tasks can't run") + suffix
    active = snapshot.get("active_job")
    job = []
    if isinstance(active, dict):
        origin = _remote_task_origin(active.get("origin")).strip()
        job = [remote_job_words(snapshot)] + ([origin] if origin else [])
    if paused:
        return "warn", " · ".join(["Paused"] + job)
    tone = "warn" if remote_reconnect_label(snapshot, now=now) is not None else "ok"
    if job:
        return tone, " · ".join(["Running"] + job)
    return tone, "Running · online · idle" if connectivity == "online" else "Running · idle"


_JOB_UNSEEN = object()


def remote_control_state(snapshot: dict, policy) -> tuple:
    """What a worker control changes: a refresh that reads a different value clears its notice."""
    active = snapshot.get("active_job")
    if snapshot.get("process_state") == "unavailable":
        job = _JOB_UNSEEN
    else:
        job = active.get("job_id") if isinstance(active, dict) else None
    return (getattr(policy, "enabled", None), getattr(policy, "paused", None),
            getattr(policy, "pinned_account_ref", None), getattr(policy, "account_allowlist", None),
            getattr(policy, "control_service_url", None), job)


def kept_control_state(notice_state, state: tuple) -> tuple | None:
    """The state a control's notice stays tied to after a refresh reads ``state``; None once the controls changed.

    A refresh that couldn't read the status can't see the running task, so
    only the settings are compared and the last task seen stays the baseline.
    """
    if not isinstance(notice_state, tuple) or notice_state[:-1] != state[:-1]:
        return None
    if state[-1] is _JOB_UNSEEN:
        return notice_state
    if notice_state[-1] is _JOB_UNSEEN or notice_state[-1] == state[-1]:
        return state
    return None


SETTINGS_PAGE = "settings"
TOKEN_PAGE = "token"
SETUP_TOKEN_PREFIX = "sk-ant-oat"
MAIN_PAGE = "main"
CHATGPT_SWITCHING_HINT = (
    "Switch the shared Codex account and restart ChatGPT. Turn off to switch Codex only."
)
SETTINGS_SECTION_GENERAL = "general"
SETTINGS_SECTION_AUTOMATION = "automation"
SETTINGS_SECTION_DESKTOP = "desktop"
SETTINGS_SECTION_REMOTE = "remote"
SETTINGS_SECTIONS: tuple[tuple[str, str], ...] = (
    (SETTINGS_SECTION_GENERAL, "General"),
    (SETTINGS_SECTION_AUTOMATION, "Automation"),
    (SETTINGS_SECTION_DESKTOP, "Desktop"),
    (SETTINGS_SECTION_REMOTE, "Remote"),
)


def settings_sections(settings: "MenuBarSettings") -> tuple[tuple[str, str], ...]:
    return tuple((key, label) for key, label in SETTINGS_SECTIONS
                 if key != SETTINGS_SECTION_DESKTOP or settings.desktop_features_enabled)

SWITCH_HISTORY_LIMIT = 10
NOTIFICATION_BUNDLE_ID = "com.opensoft.openswap.menubar"
RELOGIN_CARD_NOTE = (
    "Action required · OAuth expired. Sign in again with Claude Code."
)
CODEX_RELOGIN_CARD_NOTE = (
    "Action required · OAuth expired. Sign in again with Codex."
)
RESTORE_CARD_NOTE = "Click to restore the saved Claude login."
REMOTE_TASKS_PAIRED_OFF_NOTE = "Paired, worker off. Turn on Local worker so this Mac can take tasks."
REMOTE_KEY_RENEWS_NOTE = "Key renews automatically."


def _remote_key_expiry(snapshot: dict) -> datetime | None:
    """The saved expiry of the paired Mac's device key, or None when unknown."""
    expires = snapshot.get("remote_key_expires_at")
    if not isinstance(expires, str) or len(expires) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(expires.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _days_phrase(days: int) -> str:
    return "in less than a day" if days < 1 else f"in {days} day{'' if days == 1 else 's'}"


def remote_key_copy(snapshot: dict, *, now: datetime | None = None) -> str:
    """The device key line for the Remote section, or ``""`` when nothing is known.

    "Key renews automatically" when the registration rotates its key; "Key
    expires in N days" only when the backend lacks rotation, with the fix. An
    expired key reads as expired whatever the server supports.
    """
    renews = snapshot.get("remote_key_renews")
    expires = _remote_key_expiry(snapshot)
    left = expires - (now or datetime.now(timezone.utc)) if expires is not None else None
    # Expired wins over "renews automatically": a lapsed key renews nothing.
    if left is not None and left.total_seconds() <= 0:
        return "Key expired. This Mac can't take tasks until you reconnect it."
    if renews is True:
        return REMOTE_KEY_RENEWS_NOTE
    if renews is not False or left is None:
        return ""
    return (f"Key expires {_days_phrase(left.days)}. This server can't renew it automatically: "
            "reconnect this Mac before then.")


def remote_reconnect_label(snapshot: dict, *, now: datetime | None = None) -> str | None:
    """The Reconnect button's label when the paired Mac should reconnect, else None.

    Due when the worker reported its key expired, or when the saved expiry has
    passed or is within ``RECONNECT_WINDOW`` without automatic rotation. The
    saved expiry is read even while the worker is off, because the key keeps
    aging then; nothing here reads the Keychain.
    """
    connectivity = snapshot.get("remote_connectivity")
    if connectivity == "revoked":
        return None  # a removed Mac can only be unpaired, never reconnected
    if connectivity == "expired":
        return "Key expired · Reconnect this Mac"
    expires = _remote_key_expiry(snapshot)
    if expires is None:
        return None
    left = expires - (now or datetime.now(timezone.utc))
    if left.total_seconds() <= 0:
        return "Key expired · Reconnect this Mac"
    if snapshot.get("remote_key_renews") is not True and left <= RECONNECT_WINDOW:
        return f"Key expires {_days_phrase(left.days)} · Reconnect this Mac"
    return None


# Matches openswap.worker.connect.RECONNECT_WINDOW (not imported: this module
# stays free of worker imports at load).
RECONNECT_WINDOW = timedelta(days=7)


MISSING_LOGIN_CARD_NOTE = "Action required · Sign in with Claude Code."
RECONCILE_CARD_NOTE = "Action required · Login mismatch. Click for details."
_CLAUDE_PATH_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")


def ensure_notification_identity(
    executable: Path | None = None,
    *,
    platform: str = sys.platform,
) -> Path | None:
    """Ensure rumps can resolve a bundle identifier for notifications.

    Command-line Python tools have no app bundle, so rumps looks for an
    ``Info.plist`` beside the interpreter. uv/pipx reinstalls can recreate that
    environment; repair the tiny plist on every launch when needed.
    """
    if platform != "darwin":
        return None
    if getattr(sys, "frozen", False):
        # Inside a real .app bundle Contents/Info.plist already carries the
        # bundle id, and writing next to the executable would break the
        # code signature.
        return None
    path = (executable or Path(sys.executable)).parent / "Info.plist"
    data: dict = {}
    try:
        if path.exists():
            try:
                loaded = plistlib.loads(path.read_bytes())
            except Exception:
                loaded = None  # unreadable/corrupt — rebuild from scratch
            if isinstance(loaded, dict):
                data = loaded
        changed = False
        if not data.get("CFBundleIdentifier"):
            data["CFBundleIdentifier"] = NOTIFICATION_BUNDLE_ID
            changed = True
        if not data.get("CFBundleName"):
            data["CFBundleName"] = "openswap"
            changed = True
        if changed or not path.exists():
            # atomic: an interrupted write must not leave a half-written plist
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(plistlib.dumps(data))
            os.replace(tmp, path)
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        logging.getLogger("openswap").warning(
            "Could not prepare menu-bar notification identity: %s", exc
        )
        return None
    return path


def _json_matches_field(value: object, default: object) -> bool:
    """True when a JSON value is safe to assign onto a MenuBarSettings field.

    ``bool`` is a subclass of ``int``, so ``isinstance(True, int)`` is True.
    A JSON ``true`` must not become ``refresh_interval`` or ``kickoff_hour``.
    """
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, type(default))


@dataclass
class MenuBarSettings:
    """Extra display + kickoff, persisted as ``menubar_settings.json``.

    Auto-switch *policy* (threshold, cooldown, hysteresis) lives in
    ``settings.json`` via ``openswap.settings``, so the CLI and extra share it.
    Engine cooldown / last switch / quarantine live in ``autoswitch_state.json``.
    """

    menu_bar_provider: str = "claude"
    show_account_name: bool = True
    title_pct: str = "both"  # one of TITLE_PCT_CHOICES
    title_scoped: bool = False  # append per-model weekly limits (e.g. Fable) to the title
    refresh_interval: int = 60
    auto_switch_enabled: bool = False
    desktop_features_enabled: bool = False
    claude_desktop_guide_seen: bool = False
    chatgpt_switching_enabled: bool = False
    # Separate from Claude's live rotation: this only proposes desktop targets.
    chatgpt_auto_enabled: bool = False
    confirm_switch: bool = True  # ask before a card click swaps the live login
    kickoff_enabled: bool = False
    kickoff_hour: int = 7
    kickoff_minute: int = 0
    kickoff_last_date: str = ""  # local YYYY-MM-DD of the last kickoff run
    # The app's setup wizard was finished (Open OpenSwap), or `openswap
    # setup` had already set up the login item. The name predates the wizard.
    welcome_done: bool = False
    # ``organization_suggestion_key`` of each suggestion the user dismissed.
    hidden_organization_suggestions: list = field(default_factory=list)

    @classmethod
    def load(cls, path: Path, *, has_desktop_profiles=None) -> "MenuBarSettings":
        """Load settings, falling back to defaults on any problem.

        Unknown keys are ignored; a value whose type doesn't match the field
        default is dropped (that field keeps its default). A missing or
        unparseable file yields all-defaults. ``title_pct`` must be one of
        ``TITLE_PCT_CHOICES``.
        """
        defaults = cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError):
            return defaults
        if not isinstance(raw, dict):
            return defaults
        kwargs = {}
        for f in fields(cls):
            if f.name not in raw:
                continue
            value = raw[f.name]
            if not _json_matches_field(value, getattr(defaults, f.name)):
                continue
            if f.name == "title_pct" and value not in TITLE_PCT_CHOICES:
                continue
            if f.name == "menu_bar_provider" and value not in MENU_BAR_PROVIDER_CHOICES:
                continue
            if f.name == "hidden_organization_suggestions":
                value = [key for key in value if isinstance(key, str)]
            kwargs[f.name] = value
        settings = cls(**kwargs)
        # Legacy files that already suggested ChatGPT switches implied the
        # parent was on. A present false always wins over that inference.
        if "chatgpt_switching_enabled" not in raw and kwargs.get("chatgpt_auto_enabled") is True:
            settings.chatgpt_switching_enabled = True
        # Preserve existing Desktop users on upgrade. Once stored, an explicit
        # false wins even if profiles or per-app preferences remain saved.
        if "desktop_features_enabled" not in raw:
            settings.desktop_features_enabled = bool(
                settings.chatgpt_switching_enabled or settings.chatgpt_auto_enabled
            )
            if not settings.desktop_features_enabled and has_desktop_profiles is not None:
                try:
                    settings.desktop_features_enabled = bool(has_desktop_profiles())
                except Exception:
                    pass
        return settings

    def save(self, path: Path) -> None:
        """Atomically write settings (0600 file, 0700 parent, through a symlink)."""
        atomic_write_json(path, asdict(self))


def remote_pairing_rows(paired: bool, worker_status: dict) -> list[dict]:
    """Connect to OpenTag… on an unpaired Mac (with Use another server…). On a
    paired Mac, what it is linked to with Unpair…, and Reconnect when its key
    has expired. The pasted command stays under Setup."""
    busy = worker_status.get("operation") is not None
    if not paired:
        return [
            {
                "kind": "button",
                "section": SETTINGS_SECTION_REMOTE,
                "id": "remote_tasks_connect",
                "label": "Connect to OpenTag…",
                "title": "Connect",
                "value": None,
                "disabled": busy,
            },
            {
                "kind": "button",
                "section": SETTINGS_SECTION_REMOTE,
                "id": "remote_tasks_connect_other",
                "label": "Use another server…",
                "title": "Enter URL",
                "value": None,
                "disabled": busy,
            },
        ]
    from openswap.worker.guided_setup import task_blocks_unpair

    linked = worker_status.get("linked")
    linked = linked if isinstance(linked, dict) else {}
    names = [linked.get(key) for key in ("workspace", "owner")]
    where = " · ".join(name for name in names if isinstance(name, str) and name) or linked.get("server") or "OpenTag"
    rows = [{
        "kind": "button",
        "section": SETTINGS_SECTION_REMOTE,
        "id": "remote_tasks_unpair",
        "label": "Linked to",
        "detail": where,
        "full_label": f"Linked to {where}",
        "title": "Unpair…",
        "value": None,
        "disabled": busy or task_blocks_unpair(worker_status),
    }]
    reconnect = remote_reconnect_label(worker_status)
    if reconnect is not None:
        rows.append({
            "kind": "button",
            "section": SETTINGS_SECTION_REMOTE,
            "id": "remote_tasks_reconnect",
            "label": reconnect,
            "title": "Reconnect",
            "value": None,
            "disabled": busy,
        })
    return rows


def live_tasks_rows(worker_status: dict) -> list[dict]:
    """Settings › Remote › Live tasks: whether tasks can run, and the button that checks them.

    ``worker_status["live_setup"]`` is ``live_setup.settings_view()``; no
    rows until it was read.
    """
    live = worker_status.get("live_setup")
    if not isinstance(live, dict):
        return []
    version = _bounded_text(live.get("claude_version"), 24)
    update = live.get("claude_update")
    ready = live.get("ready") is True
    disabled = worker_status.get("operation") is not None
    if live.get("supported") is not True:
        detail, title, disabled = "needs Apple silicon", "Turn On…", True
    elif live.get("checking") is True:
        detail, title = "checking…", "Show…"
    elif not live.get("accounts"):
        detail, title, disabled = "pick an account first", "Turn On…", True
    elif ready:
        detail, title = "on" + (f" · Claude Code {version}" if version else ""), "Check Again…"
    else:
        detail, title = "off", "Turn On…"
    rows = [{
        "kind": "button", "section": SETTINGS_SECTION_REMOTE, "id": "remote_tasks_live", "label": "Live tasks",
        "detail": detail, "full_label": f"Live tasks: {detail}", "title": title, "value": None, "disabled": disabled,
    }]
    if ready and isinstance(update, str) and live.get("checking") is not True:
        new = f"updated to {_bounded_text(update, 24)}" if update else "updated"
        rows.append(_remote_hint("remote_tasks_live_update", (
            f"Claude Code was {new}. Tasks keep using {version or 'the earlier version'} until you check again.")))
    return rows


def _task_limit_row(worker_status: dict) -> list[dict]:
    """The per-Mac limit on every task (``openswap worker permissions``); none until it was read."""
    value = worker_status.get("permission_override")
    if value not in TASK_LIMITS:
        return []
    return [{
        "kind": "popup", "section": SETTINGS_SECTION_REMOTE, "id": "remote_tasks_limit", "label": "Task limit",
        "options": list(TASK_LIMITS.items()), "value": value, "wide": True,
        "disabled": worker_status.get("operation") is not None,
    }]


# ``permissions.OVERRIDES`` in the popup's words.
TASK_LIMITS = {
    "follow": "Each account's own settings",
    "no-shell": "No shell commands",
    "read-only": "Read only",
}

REMOTE_NO_FOLDERS = "No folders yet"
REMOTE_FOLDERS_UNREADABLE = "The folder list can't be read right now."
REMOTE_SETUP_CHANGING_FOLDERS = "Setup is changing folders; finish or close that step first."
# What fits beside Remove on one line of the Settings panel: the name, then the path.
REMOTE_FOLDER_LABEL_CHARS = 44
REMOTE_FOLDER_NAME_CHARS = 20


def _folder_detail(paths: str, use: str, room: int) -> str:
    """A folder's ``~`` paths and short use, fit to ``room`` characters: the paths shortened in the middle."""
    suffix = f" · {use}" if use else ""
    if len(paths) + len(suffix) <= room:
        return paths + suffix
    room = max(room - len(suffix) - 1, 8)
    return f"{paths[:room - room // 2]}…{paths[-(room // 2):]}{suffix}"


def _section_row(row_id: str, label: str) -> dict:
    return {"kind": "group", "style": "section", "section": SETTINGS_SECTION_REMOTE, "id": row_id, "label": label}


def _remote_hint(row_id: str, text: str) -> dict:
    row = {"kind": "group", "style": "hint", "section": SETTINGS_SECTION_REMOTE,
           "id": row_id, "label": text, "lines": _hint_lines(text)}
    if text.startswith(printer.MARK_WARN):
        row["tone"] = "warning"
    return row


def remote_folder_rows(worker_status: dict) -> list[dict]:
    """Settings › Remote › Folders on a paired Mac: each saved folder with Remove, then Add Folder….

    ``worker_status["folders"]`` is ``(ID, name, ~ paths, short use)``
    entries read off the UI thread (no rows until the first read; None when
    a folder change's reread failed); ``folder_notice`` is the last folder
    change's message and ``setup_changing_folders`` holds the buttons while
    the setup window's folder step may write.
    """
    if "folders" not in worker_status:
        return []
    folders = worker_status["folders"]
    unreadable = not isinstance(folders, list)
    locked = worker_status.get("setup_changing_folders") is True
    busy = worker_status.get("operation") is not None or locked
    rows = [_section_row("remote_tasks_folders", "Folders")]
    for workspace_id, name, paths, use in [] if unreadable else folders:
        name, paths, use = _bounded_text(name, 100), _bounded_text(paths, 400), _bounded_text(use, 40)
        short = name if len(name) <= REMOTE_FOLDER_NAME_CHARS else f"{name[:REMOTE_FOLDER_NAME_CHARS - 1]}…"
        rows.append({
            "kind": "button",
            "section": SETTINGS_SECTION_REMOTE,
            "id": "remote_tasks_folder_remove",
            "label": short,
            "detail": _folder_detail(paths, use, REMOTE_FOLDER_LABEL_CHARS - len(short)),
            "full_label": f"{name} · {paths}" + (f" · {use}" if use else ""),
            "title": "Remove",
            "value": _bounded_text(workspace_id, 64),
            "disabled": busy,
        })
    if unreadable:
        rows.append({**_remote_hint("remote_tasks_folders_note", REMOTE_FOLDERS_UNREADABLE), "tone": "warning"})
    rows.append({
        "kind": "button",
        "section": SETTINGS_SECTION_REMOTE,
        "id": "remote_tasks_folder_add",
        "label": REMOTE_NO_FOLDERS if folders == [] else "",
        "title": "Add Folder…",
        "value": None,
        "disabled": busy,
    })
    if locked:
        rows.append(_remote_hint("remote_tasks_folders_note", REMOTE_SETUP_CHANGING_FOLDERS))
    notice = _bounded_text(worker_status.get("folder_notice"), 1500)
    if notice:
        rows.append(_remote_hint("remote_tasks_folders_note", notice))
    return rows


REMOTE_ATTENTION_NEEDS_WORKER = "Notices are sent while the local worker is on."
REMOTE_ATTENTION_AWAY = "Away means a minute without using the keyboard or mouse."
REMOTE_ATTENTION_UNREADABLE = ("OpenSwap can't read its settings file, so these switches show as off and sessions "
                               "send nothing new until it can.")
REMOTE_ATTENTION_MISSING = ("Some session hooks run {program}, which is gone{more}; sessions skip them quietly. "
                            "Turn notices off and on to point them at this copy of OpenSwap.")
REMOTE_ATTENTION_OTHERS = ("A file holding OpenSwap's session hooks also runs {program}, the session hooks of "
                           "another copy of OpenSwap{more}. Turn notices off in that copy to take them out.")
CODEX_REVIEW = "When Codex next shows “Hooks need review”, choose “Trust all and continue” so it can alert you."
# Codex's state for OpenSwap's hooks (``attention.codex_hooks_status``), in words; none once trusted.
CODEX_HOOKS_STATUS = {
    "review": "Codex: " + CODEX_REVIEW,
    "review_others": ("Codex: When Codex next shows “Hooks need review”, trust OpenSwap's codex-hook and only "
                      "hooks you recognize; don't choose “Trust all and continue” unless you know them all."),
    "disabled": "Codex: OpenSwap's hooks are off in Codex's /hooks, so Codex can't alert you.",
    "off": "Codex: hooks are off in Codex's settings, so Codex can't alert you.",
    "blocked": "Codex: your organization doesn't allow OpenSwap's hooks.",
    "missing": "Codex: OpenSwap's hooks are missing; the worker adds them back.",
    "unknown": "Codex: OpenSwap can't tell whether Codex trusts its hooks.",
}
REMOTE_ASSISTANT_REPLIES = "Assistants you connected in OpenTag, such as ChatGPT, can answer this Mac's sessions."
REMOTE_SLACK_REPLIES = ("Send messages, answer prompts and allow commands from Slack, in Claude Code sessions you "
                        "start there.")
REMOTE_REPLIES_WHERE = "Works in Claude Desktop and terminal sessions started after you turn this on, not VS Code yet."
REMOTE_REPLIES_HOW = "Start Claude with {launcher} so typed replies arrive as your own message."
REMOTE_ASSISTANT_REPLIES_HOW = "Start Claude with {launcher} so an assistant's messages reach it."
REMOTE_CODEX_REPLIES = "Codex: run codex app-server daemon start, then start sessions with codex --remote unix://."
REMOTE_WAKE_CHATS = ("When another assistant writes to one of your Claude chats in OpenTag, this Mac tells that chat to "
                     "read it. Uses your Claude plan. Works for the account Claude Code is signed in to, and for "
                     "accounts signed in for tasks.")
# The switches with an ⓘ beside them, and the row each one opens.
REMOTE_ATTENTION_HELP = {
    "remote_attention_away": "remote_attention_away_help",
    "remote_attention_replies": "remote_attention_replies_help",
    "remote_attention_assistant_replies": "remote_attention_assistant_replies_help",
    "remote_attention_slack_replies": "remote_attention_slack_replies_help",
    "remote_wake_chats": "remote_wake_chats_help",
}


def _attention_help(row_id: str, switches: dict) -> str:
    """What a Sessions switch's ⓘ says: one short sentence per line."""
    if row_id == "remote_attention_away":
        return REMOTE_ATTENTION_AWAY
    if row_id == "remote_attention_slack_replies":
        return REMOTE_SLACK_REPLIES
    if row_id == "remote_wake_chats":
        return REMOTE_WAKE_CHATS
    assistants = row_id == "remote_attention_assistant_replies"
    lines = [REMOTE_ASSISTANT_REPLIES] if assistants else []
    lines.append(REMOTE_REPLIES_WHERE)
    launcher = switches.get("launcher")
    if isinstance(launcher, str):
        how = REMOTE_ASSISTANT_REPLIES_HOW if assistants else REMOTE_REPLIES_HOW
        lines.append(how.format(launcher=launcher))
    if switches.get("codex"):
        lines.append(REMOTE_CODEX_REPLIES)
    return "\n".join(lines)


def remote_attention_rows(worker_status: dict, *, enabled: bool, expanded=()) -> list[dict]:
    """Settings › Remote › Sessions: the session attention switches (shown on a
    paired Mac, and on an unpaired one while notices are on so they can be turned off).

    ``worker_status["attention"]`` holds ``notices``, ``away``, ``details``,
    ``replies``, ``assistant_replies`` and ``slack_replies`` as read from settings, and ``readable``, False when they could
    not be read; plus ``codex``, Codex's state for OpenSwap's hooks (None
    without Codex), ``launcher``, the ``openswap claude`` command line,
    ``missing``, programs the session hooks run that are gone, ``others``,
    another OpenSwap copy's hook launchers in the same files, and
    ``problems``, what keeps notices or replies from working. ``wake_chats``,
    on a paired Mac, is whether it wakes the owner's Claude chats. No rows until
    it is known. ``expanded`` holds the help rows opened with a switch's ⓘ;
    only what needs attention shows without one.
    """
    switches = worker_status.get("attention")
    if not isinstance(switches, dict):
        return []
    notices = switches.get("notices") is True
    wake_chats = switches.get("wake_chats")
    rows = [_section_row("group_remote_attention", "Sessions")]
    for row_id, label, value in (
        ("remote_attention_notices", "Tell me when a session needs me", notices),
        ("remote_attention_away", "Only when I'm away from this Mac", switches.get("away", True) is True),
        ("remote_attention_details", "Send details", switches.get("details") is True),
        ("remote_attention_replies", "Allow replies from my phone and watch", switches.get("replies") is True),
        ("remote_attention_assistant_replies", "Replies from assistants", switches.get("assistant_replies") is True),
        ("remote_attention_slack_replies", "Replies from Slack", switches.get("slack_replies") is True),
        # Apart from notices: it is about Claude chats, not this Mac's sessions.
        *([("remote_wake_chats", "Wake my Claude chats", wake_chats)] if type(wake_chats) is bool else []),
    ):
        row = {"kind": "toggle", "section": SETTINGS_SECTION_REMOTE, "id": row_id, "label": label, "value": value}
        if row_id == "remote_wake_chats":
            row["disabled"] = not enabled
        elif row_id != "remote_attention_notices":
            row["disabled"] = not notices
        rows.append(row)
        help_id = REMOTE_ATTENTION_HELP.get(row_id)
        if help_id:
            text = _attention_help(row_id, switches)
            row["help"] = {"id": help_id, "text": text, "expanded": help_id in expanded}
            if help_id in expanded:
                rows.append(_remote_hint(help_id, text))
    if notices and not enabled:
        rows.append(_remote_hint("remote_attention_note", REMOTE_ATTENTION_NEEDS_WORKER))
    if switches.get("readable") is False:
        rows.append(_remote_hint("remote_attention_unreadable", REMOTE_ATTENTION_UNREADABLE))
    missing = switches.get("missing") or []
    if notices and missing:
        rows.append(_remote_hint("remote_attention_missing", REMOTE_ATTENTION_MISSING.format(
            program=missing[0], more=f" (and {len(missing) - 1} more)" if len(missing) > 1 else "")))
    others = switches.get("others") or []
    if notices and others:
        rows.append(_remote_hint("remote_attention_others", REMOTE_ATTENTION_OTHERS.format(
            program=others[0], more=f" (and {len(others) - 1} more)" if len(others) > 1 else "")))
    for n, problem in enumerate(switches.get("problems") or []):
        rows.append(_remote_hint(f"remote_attention_problem_{n}", problem))
    codex = CODEX_HOOKS_STATUS.get(switches.get("codex"))
    if notices and codex:
        rows.append(_remote_hint("remote_attention_codex", codex))
    return rows


def remote_status_rows(worker_status: dict, *, enabled: bool, paused: bool, paired: bool,
                       expanded: bool) -> list[dict]:
    """Settings › Remote › Status: the one-line status, a key warning, Active job, then Details."""
    tone, line = remote_status_line(worker_status, enabled=enabled, paused=paused)
    job_id = _worker_active_job_id(worker_status)
    rows = [
        _section_row("group_remote_status", "Status"),
        {"kind": "status", "section": SETTINGS_SECTION_REMOTE, "id": "remote_tasks_status",
         "label": "Status", "value": line, "tone": tone},
    ]
    notice = worker_status.get("diagnostic_notice")
    if isinstance(notice, str) and notice:
        from openswap.worker.guided_setup import control_message

        words = control_message(notice, worker_status.get("notice_action"))
        rows.append(_remote_hint("remote_tasks_notice", f"{printer.MARK_WARN} {words}"))
    key_note = remote_key_copy(worker_status) if paired else ""
    if key_note and key_note != REMOTE_KEY_RENEWS_NOTE:
        key = _remote_hint("remote_tasks_key", key_note)
        if remote_reconnect_label(worker_status) is not None:
            key["tone"] = "warning"
        rows.append(key)
    rows += [
        {"kind": "button", "section": SETTINGS_SECTION_REMOTE, "id": "remote_tasks_stop",
         "label": "Active job", "detail": remote_job_words(worker_status), "title": "Stop",
         "value": job_id, "disabled": job_id is None},
        {"kind": "disclosure", "section": SETTINGS_SECTION_REMOTE, "id": "remote_tasks_details",
         "label": "Details", "value": expanded},
    ]
    if expanded:
        rows.append(_remote_hint("remote_tasks_status_details",
                                 _remote_tasks_status_copy(worker_status, enabled=enabled, paused=paused)))
        if key_note == REMOTE_KEY_RENEWS_NOTE:
            rows.append(_remote_hint("remote_tasks_key", key_note))
    return rows


def settings_page_rows(
    settings: MenuBarSettings,
    *,
    strategy: str,
    threshold: float,
    has_codex: bool = False,
    codex_enabled: bool = True,
    worker_enabled: bool = False,
    worker_paused: bool = False,
    worker_status: dict | None = None,
    worker_paired: bool = False,
    login_item: dict | None = None,
    status_line: bool = False,
    status_line_other: bool = False,
    bundled_widget: bool = False,
    claude_desktop: dict | None = None,
    desktop_app: str = "claude",
    expanded_sections: set[str] | None = None,
    section: str | None = None,
    reset_events: dict | None = None,
) -> list[dict]:
    """Rows for the in-popover settings page. No AppKit.

    ``login_item`` feeds General › This Mac (see :func:`this_mac_rows`); it
    is read when the page is built, not stored in ``MenuBarSettings``. So is
    ``reset_events``, the keyword arguments for :func:`reset_events_settings_rows`.

    Each dict: ``{"kind": "toggle"|"choice"|"group"|"popup", "id": str, "label": str, ...}``.
    Choice and popup rows include ``options`` ``(value, label)`` and the current
    ``value``. Toggles include a bool ``value``. Child rows are omitted while
    their parent is off (shared automation policy, kickoff time). Every row is
    tagged with a settings section so AppKit can keep the page compact; callers
    that omit ``section`` receive the complete model for compatibility.

    Claude, ChatGPT desktop selection, and Codex auto-switching are named
    independently. The controller pauses ChatGPT suggestions while Codex
    auto-switching is on; the model makes that relationship visible.

    General ends with **This Mac**: what ``openswap setup`` and its
    neighbours set up from a terminal. After Open at login,
    ``status_line`` is whether Claude Code's status line runs this OpenSwap
    and ``status_line_other`` whether it runs another one (both read from
    disk when the page is built); ``bundled_widget`` is true in the app at a
    stable location, which registers its widget at start-up, so only adding
    it is left.
    """
    general = [
        {
            "kind": "group",
            "style": "section",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "group_menu_bar",
            "label": "Menu bar",
        },
        {
            "kind": "popup",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "menu_bar_provider",
            "label": "Show",
            "options": [
                ("claude", "Claude Code"), ("chatgpt", "ChatGPT" if chatgpt_tab_desktop(settings) else "Codex"),
                ("both", "Both"), ("logo", "Logo only"),
            ],
            "value": settings.menu_bar_provider,
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "show_account_name",
            "label": "Account name",
            "value": bool(settings.show_account_name),
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "title_pct_5h",
            "label": "5-hour usage",
            "value": title_shows_5h(settings.title_pct),
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "title_pct_7d",
            "label": "7-day usage",
            "value": title_shows_7d(settings.title_pct),
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "title_scoped",
            "label": "Claude Code model limits",
            "value": bool(settings.title_scoped),
        },
        {
            "kind": "group",
            "style": "section",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "group_behavior",
            "label": "Behavior",
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "confirm_switch",
            "label": "Confirm before switching",
            "value": bool(settings.confirm_switch),
        },
        {
            "kind": "choice",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "refresh_interval",
            "label": "Refresh interval",
            "options": [(secs, REFRESH_LABELS[secs]) for secs in REFRESH_CHOICES],
            "value": settings.refresh_interval,
        },
    ]
    title_controls = {"show_account_name", "title_pct_5h", "title_pct_7d", "title_scoped"}
    if settings.menu_bar_provider == "logo":
        general = [row for row in general if row["id"] not in title_controls]
    elif settings.menu_bar_provider == "chatgpt":
        general = [row for row in general if row["id"] != "title_scoped"]
    if settings.menu_bar_provider in ("chatgpt", "both") and chatgpt_tab_desktop(settings):
        hint_at = next(i for i, row in enumerate(general) if row["id"] == "group_behavior")
        general.insert(hint_at, {
            "kind": "group",
            "style": "hint",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "menu_bar_chatgpt_hint",
            "label": (
                "ChatGPT: shared Codex login and usage. App sign-in is unverified; "
                "these aren’t ChatGPT message limits."
            ),
        })
    general.extend([
        {"kind": "group", "section": SETTINGS_SECTION_GENERAL,
         "id": "group_optional_features", "label": "Optional features"},
        {"kind": "toggle", "section": SETTINGS_SECTION_GENERAL,
         "id": "desktop_features_enabled", "label": "Enable desktop app features", "value": settings.desktop_features_enabled},
        {"kind": "group", "style": "hint", "section": SETTINGS_SECTION_GENERAL,
         "id": "desktop_features_hint", "label": "Claude Desktop profiles and ChatGPT switching. Turning this off keeps profiles, sign-ins and shortcuts.", "lines": 2},
    ])
    if settings.desktop_features_enabled and settings.hidden_organization_suggestions:
        general.append({"kind": "button", "section": SETTINGS_SECTION_GENERAL,
                        "id": "organization_suggestions_reset", "label": "Hidden organization suggestions",
                        "title": "Show again", "value": None})
    general.extend(this_mac_rows(login_item))
    general.extend(_this_mac_setup_rows(
        status_line=status_line,
        status_line_other=status_line_other,
        bundled_widget=bundled_widget,
        temporary=bool(isinstance(login_item, dict) and login_item.get("temporary")),
    ))

    status = worker_status or {}
    remote = [
        _section_row("group_remote_tasks", "Remote tasks"),
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_REMOTE,
            "id": "remote_tasks_enabled",
            "label": "Local worker",
            "value": bool(worker_enabled),
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_REMOTE,
            "id": "remote_tasks_paused",
            "label": "Pause new tasks",
            "value": bool(worker_paused),
            # The live check pauses the worker and resumes it itself.
            "disabled": not worker_enabled or _checking_live(status),
        },
        *(live_tasks_rows(status) if worker_paired else []),
        {
            # The guided steps of `openswap worker pair`/`setup`, in the setup window.
            "kind": "button",
            "section": SETTINGS_SECTION_REMOTE,
            "id": "remote_tasks_setup",
            "label": "Setup",
            "title": "Set Up…",
            "value": None,
            "disabled": status.get("operation") is not None,
        },
        _section_row("group_remote_account", "Account"),
        _remote_tasks_account_row(status.get("account_picker")),
        _remote_tasks_web_choice_row(status.get("account_picker")),
        *(_assistant_accounts_row(status) if worker_paired else []),
        *(_task_limit_row(status) if worker_paired else []),
        *(remote_folder_rows(status) if worker_paired else []),
        # Also while unpaired with notices on, so they can still be turned off.
        *(remote_attention_rows(status, enabled=worker_enabled, expanded=expanded_sections or ())
          if worker_paired or (status.get("attention") or {}).get("notices") else []),
        *remote_status_rows(status, enabled=worker_enabled, paused=worker_paused, paired=worker_paired,
                            expanded="remote_tasks_details" in (expanded_sections or ())),
    ]
    remote[1:1] = remote_pairing_rows(worker_paired, status)
    setup_note = _bounded_text(status.get("setup_note"), 120)
    if setup_note:
        # Why Set up or Connect did nothing just now.
        remote.insert(1, _remote_hint("remote_tasks_setup_note", setup_note))
    if worker_paired and not worker_enabled and status.get("operation") != "worker_enable_or_disable":
        # Pairing never starts the worker; say so right under its switch.
        hint_at = next(i for i, row in enumerate(remote) if row["id"] == "remote_tasks_enabled") + 1
        remote.insert(hint_at, _remote_hint("remote_tasks_paired_off", REMOTE_TASKS_PAIRED_OFF_NOTE))

    automation = [
        {
            "kind": "group",
            "style": "section",
            "section": SETTINGS_SECTION_AUTOMATION,
            "id": "group_claude",
            "label": "Claude Code accounts",
        },
        {
            "kind": "group",
            "style": "hint",
            "section": SETTINGS_SECTION_AUTOMATION,
            "id": "claude_code_accounts_hint",
            "label": "Switch and rotate Claude Code accounts. Desktop profiles stay separate.",
            "lines": 2,
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_AUTOMATION,
            "id": "auto_switch_enabled",
            "label": "Auto-switch Claude Code accounts",
            "value": bool(settings.auto_switch_enabled),
        },
    ]
    desktop_chatgpt = []
    if has_codex or settings.chatgpt_auto_enabled or settings.chatgpt_switching_enabled:
        desktop_chatgpt.extend(
            [
                {
                    "kind": "group",
                    "style": "section",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "group_chatgpt",
                    "label": "ChatGPT switching",
                },
                {
                    "kind": "toggle",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "chatgpt_switching_enabled",
                    "label": "Enable ChatGPT switching",
                    "value": bool(settings.chatgpt_switching_enabled),
                },
                {
                    "kind": "group",
                    "style": "hint",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "chatgpt_switching_hint",
                    "label": CHATGPT_SWITCHING_HINT,
                },
                {
                    "kind": "toggle",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "chatgpt_auto_enabled",
                    "label": "Suggest account switches",
                    "value": bool(settings.chatgpt_auto_enabled),
                    "disabled": not bool(settings.chatgpt_switching_enabled),
                },
                {
                    "kind": "group",
                    "style": "hint",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "chatgpt_auto_hint",
                    "label": "Based on Codex usage. You approve each restart.",
                },
            ]
        )
    if settings.auto_switch_enabled or chatgpt_suggestions_effective(settings):
        automation.extend(
            [
                {
                    "kind": "group",
                    "style": "section",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "group_policy",
                    "label": "Shared rotation policy",
                },
                {
                    "kind": "choice",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "threshold",
                    "label": "Switch at",
                    "options": [(pct, f"{pct}%") for pct in AUTO_THRESHOLD_CHOICES],
                    "value": int(threshold),
                },
                {
                    "kind": "choice",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "strategy",
                    "label": "Choose the next account by",
                    "options": list(AUTO_STRATEGY_CHOICES),
                    "value": strategy,
                },
                {
                    "kind": "group",
                    "style": "hint",
                    "section": SETTINGS_SECTION_AUTOMATION,
                    "id": "strategy_hint",
                    "label": AUTO_STRATEGY_HINTS.get(
                        strategy, AUTO_STRATEGY_HINTS["best"]
                    ),
                },
            ]
        )
        if has_codex and settings.auto_switch_enabled:
            automation.extend(
                [
                    {
                        "kind": "group",
                        "style": "section",
                        "section": SETTINGS_SECTION_AUTOMATION,
                        "id": "group_codex",
                        "label": "Codex accounts",
                    },
                    {
                        "kind": "toggle",
                        "section": SETTINGS_SECTION_AUTOMATION,
                        "id": "codex_enabled",
                        "label": "Auto-switch Codex accounts",
                        "value": bool(codex_enabled),
                        "disabled": chatgpt_suggestions_effective(settings) and not codex_enabled,
                    },
                    {
                        "kind": "group",
                        "style": "hint",
                        "section": SETTINGS_SECTION_AUTOMATION,
                        "id": "codex_auto_hint",
                        "label": codex_auto_hint(settings, codex_enabled=bool(codex_enabled)),
                    },
                ]
            )

    automation.extend(
        [
            {
                "kind": "group",
                "style": "section",
                "section": SETTINGS_SECTION_AUTOMATION,
                "id": "group_schedule",
                "label": "Window kickoff",
            },
            {
                "kind": "toggle",
                "section": SETTINGS_SECTION_AUTOMATION,
                "id": "kickoff_enabled",
                "label": "Start available 5-hour windows",
                "value": bool(settings.kickoff_enabled),
            },
            {
                "kind": "group",
                "style": "hint",
                "section": SETTINGS_SECTION_AUTOMATION,
                "id": "kickoff_hint",
                "label": "Only accounts that report a 5-hour limit are included.",
            },
        ]
    )
    if settings.kickoff_enabled:
        automation.append(
            {
                "kind": "popup",
                "section": SETTINGS_SECTION_AUTOMATION,
                "id": "kickoff_time",
                "label": "Time",
                "options": kickoff_time_options(
                    settings.kickoff_hour, settings.kickoff_minute
                ),
                "value": kickoff_time_value(
                    settings.kickoff_hour, settings.kickoff_minute
                ),
            }
        )
    automation.extend(reset_events_settings_rows(paired=worker_paired, **(reset_events or {})))
    desktop = []
    if settings.desktop_features_enabled:
        desktop.append({"kind": "popup", "section": SETTINGS_SECTION_DESKTOP,
                        "id": "desktop_app", "label": "App", "wide": True,
                        "options": [("claude", "Claude Desktop"), ("chatgpt", "ChatGPT Desktop")],
                        "value": desktop_app})
        if desktop_app == "chatgpt" or section is None:
            desktop.extend({**row, "section": SETTINGS_SECTION_DESKTOP} for row in desktop_chatgpt)
            if not desktop_chatgpt:
                desktop.append({"kind": "group", "style": "hint", "section": SETTINGS_SECTION_DESKTOP,
                                "id": "chatgpt_unavailable", "label": "Sign in with ChatGPT from the Codex tab to get started.", "lines": 2})
            desktop.append({"kind": "disclosure", "section": SETTINGS_SECTION_DESKTOP,
                            "id": "chatgpt_help", "label": "About switching",
                            "value": "chatgpt_help" in (expanded_sections or ())})
            if "chatgpt_help" in (expanded_sections or ()):
                desktop.append({"kind": "group", "style": "hint", "section": SETTINGS_SECTION_DESKTOP,
                                "id": "chatgpt_policy_location", "label": "Save work before restarting. Turn switching off to switch Codex only. Rotation settings are in Automation.", "lines": 3})
        if desktop_app != "chatgpt" or section is None:
            desktop.extend(claude_desktop_settings_rows(claude_desktop, expanded=expanded_sections))
    rows = general + automation + desktop + remote
    if section is not None:
        valid_sections = {value for value, _label in settings_sections(settings)}
        if section not in valid_sections:
            section = SETTINGS_SECTION_GENERAL
        rows = [row for row in rows if row["section"] == section]
    return rows


def reset_events_settings_rows(
    destinations: list = (), unreadable_config=None, save_error: str = "",
    pass_error: str = "", state_reset: bool = False, unavailable: str = "", paired: bool = False,
) -> list[dict]:
    """Automation › Reset events, from the destinations in ``reset_events.json``.

    ``unreadable_config`` is that file's path when part of it could not be
    read; ``save_error`` is set while the fired state can't be saved;
    ``pass_error`` while the event pass itself fails; ``state_reset`` after an
    unreadable fired state was moved aside; ``unavailable`` when these
    settings could not be gathered at all, which replaces the toggles.
    ``paired``: this Mac is connected to OpenTag, so it can send events there."""
    rows = [
        {"kind": "group", "style": "section", "section": SETTINGS_SECTION_AUTOMATION,
         "id": "group_reset_events", "label": "Reset events"},
    ]
    if unavailable:
        hint = f"Reset events settings unavailable: {unavailable}"
    else:
        rows.append(
            {"kind": "toggle", "section": SETTINGS_SECTION_AUTOMATION, "id": "reset_events_mac",
             "label": "Notify on this Mac",
             "value": any(d.kind == "mac" and d.enabled for d in destinations)},
        )
        opentag = next((d for d in destinations if d.kind == "opentag"), None)
        opentag_on = opentag is not None and opentag.enabled
        if paired or opentag_on:
            rows.append(
                {"kind": "toggle", "section": SETTINGS_SECTION_AUTOMATION, "id": "reset_events_opentag",
                 "label": "Send to OpenTag", "value": opentag_on},
            )
            hint = "Lets OpenTag start the tasks you saved there before unused quota is lost."
            if opentag_on and not paired:
                hint = "This Mac isn't connected to OpenTag. Connect it in Remote."
            elif opentag_on and opentag.last_error:
                hint = f"The last event didn't reach OpenTag: {opentag.last_error}"
            rows.append(
                {"kind": "group", "style": "hint", "section": SETTINGS_SECTION_AUTOMATION,
                 "id": "reset_events_opentag_hint", "label": hint, "lines": _hint_lines(hint)},
            )
        webhooks = [d for d in destinations if d.kind == "webhook"]
        notices = []
        if pass_error:
            notices.append(f"Reset events paused: {pass_error}")
        if save_error:
            notices.append(f"Reset events are paused: can't save their state ({save_error})")
        if state_reset:
            notices.append("Reset events state was unreadable and was reset")
        if unreadable_config:
            notices.append(f"Reset events config can't be read: fix or remove {unreadable_config}")
        if not notices:
            notices.append(
                f"{len(webhooks)} webhook(s) · manage with openswap events" if webhooks
                else "Send events to your own automations with openswap events add-webhook"
            )
        if any(d.last_error for d in webhooks):
            notices.append("last delivery failed")
        hint = " · ".join(notices)
    rows.append(
        {"kind": "group", "style": "hint", "section": SETTINGS_SECTION_AUTOMATION,
         "id": "reset_events_webhooks", "label": hint, "lines": _hint_lines(hint)},
    )
    return rows


OPEN_AT_LOGIN_MOVE_HINT = "Move OpenSwap to Applications to open it at login."
STATUS_LINE_MOVE_HINT = "Move OpenSwap to Applications to turn on the status line."
STATUS_LINE_OTHER_HINT = "The status line uses another OpenSwap. Turn this on to use this one."
OPEN_AT_LOGIN_AFTER_QUIT_HINT = (
    "OpenSwap stays open until you quit it, and won’t open at the next login."
)
OPEN_AT_LOGIN_FAILED = "macOS isn’t starting OpenSwap at login"
LOGIN_ITEMS_SETTINGS_URL = "x-apple.systempreferences:com.apple.LoginItems-Settings.extension"
# Roughly what one line of an 11 pt hint holds across the popover.
_HINT_LINE_CHARS = 60


def _hint_lines(text: str) -> int:
    return max(2, -(-len(text) // _HINT_LINE_CHARS))


def _update_label(state: dict, fallback: str) -> str:
    return fallback if state.get("update_pending") else state.get("update_label") or fallback


def _cancel_update_row(state: dict) -> dict:
    return {"kind": "button", "id": "claude_desktop_cancel_update", "label": "Unfinished update",
            "title": "Cancel update…", "disabled": bool(state.get("busy") or state.get("storage_error"))}


def claude_desktop_profile_rows(state: dict | None = None, *, expanded: set[str] | None = None) -> list[dict]:
    """Everyday profile actions for the main Claude Desktop tab."""
    state = state or {}
    expanded = expanded or set()
    rows = []

    def hint(id, text):
        rows.append({"kind": "group", "style": "hint", "id": id,
                     "label": text, "lines": _hint_lines(text)})

    items = [] if state.get("storage_error") else state.get("items") or []
    active = [p for p in items if not p.get("archived")]
    archived = [p for p in items if p.get("archived")]
    disabled = bool(state.get("busy") or state.get("update_pending"))
    rows.append({"kind": "profiles_header", "id": "claude_desktop_add", "label": "Profiles",
                 "title": "Add profile" if active else "", "disabled": disabled or bool(state.get("storage_error"))})
    hint("claude_desktop_separation", "Default is your existing Claude profile. Signed-in profiles are added to Claude Code automatically.")
    if state.get("storage_error"):
        hint("claude_desktop_storage_error_hint", state["storage_error"])
        rows.append({"kind": "button", "id": "claude_desktop_storage_error", "label": "Profile storage",
                     "title": "View details", "disabled": disabled})
    else:
        if state.get("default_error"):
            hint("claude_desktop_default_error", state["default_error"])
        if any(p.get("account_action") == "retry_detection" for p in active):
            hint("claude_desktop_detection_hint", "Retry detection to allow Keychain access and show account details. You stay signed in to Claude.")
        rows.append({"kind": "profiles", "id": "claude_desktop_profiles", "items": active, "disabled": disabled})
    rows.append({"kind": "button", "id": "claude_desktop_update", "label": _update_label(state, "Claude Desktop update"),
                 "title": "Resume update…" if state.get("update_pending") else "Update Claude…",
                 "disabled": bool(state.get("busy")) or bool(state.get("storage_error"))})
    if state.get("update_pending"):
        rows.append(_cancel_update_row(state))
    if state.get("update_pending") and not state.get("busy"):
        hint("claude_desktop_update_pending", "An update is unfinished. Resume it to restore your profiles and Dock indicators, or cancel it.")
    elif disabled:
        hint("claude_desktop_operation", state.get("operation") or "Working on profile…")
    if archived:
        rows.append({"kind": "disclosure", "id": "claude_desktop_archived", "label": f"Archived profiles ({len(archived)})",
                     "value": "claude_desktop_archived" in expanded})
        if "claude_desktop_archived" in expanded:
            rows.append({"kind": "profiles", "id": "claude_desktop_archived_profiles", "items": archived, "disabled": disabled})
    return rows


def desktop_profile_usage(profile: dict, cards: list[dict]) -> str:
    """Reuse the Code snapshot only when both its slot and org still match."""
    if profile.get("archived") or not profile.get("account_uuid") or not profile.get("organization_uuid"):
        return ""
    for card in cards:
        known = card.get("identity")
        if (str(card["num"]) != str(profile.get("code_slot")) or card.get("provider") != "claude"
                or not known or (known[0].casefold(), known[1].lower()) !=
                (profile.get("email", "").casefold(), profile["organization_uuid"].lower())):
            continue
        if card.get("windows"):
            usage = " · ".join(f"{w['label']} {w['pct']:.0f}%" for w in card["windows"])
            return ("Last known: " if card.get("stale") else "Usage: ") + usage
        return "Usage unavailable"
    return ""


def desktop_profile_actions(profile: dict) -> list[tuple[str, str]]:
    """``(title, action)`` rows for a profile's ••• menu in the popover; empty when it has none."""
    if profile.get("archived"):
        return [] if profile.get("kind") == "default" else [("Remove…", "remove")]
    return [("Reconnect sign-in…", "reconnect_signin"), ("Account details…", "details"), ("Set up Dock shortcuts", "setup_dock"),
            ("Create shortcut…", "shortcut"), ("Rename…", "rename"), ("Archive…", "archive")]


def desktop_profile_height(profile: dict) -> float:
    height = 76.0 if profile.get("email") or profile.get("organization") else 58.0
    if not profile.get("archived"):
        height += 28 if profile.get("account_action") else 0
        height += 22 if profile.get("code_status") else 0
        height += 18 if profile.get("code_usage") else 0
    return height


def claude_desktop_settings_rows(state: dict | None = None, *, expanded: set[str] | None = None) -> list[dict]:
    """App checks and optional guidance, separate from the main profile list."""
    state = state or {}
    expanded = expanded or set()
    rows = [{"kind": "group", "id": "claude_desktop_app_heading", "label": "Claude Desktop app"}]

    def hint(id, text):
        rows.append({"kind": "group", "style": "hint", "id": id,
                     "label": text, "lines": _hint_lines(text)})

    message = state.get("app_message") or "Not checked yet. Install Claude.app in Applications."
    rows.append({"kind": "app_check", "id": "claude_desktop_check", "label": message,
                 "title": "Checking…" if state.get("checking") else "Check", "disabled": bool(state.get("checking") or state.get("update_pending")),
                 "lines": _hint_lines(message)})
    rows.append({"kind": "button", "id": "claude_desktop_update", "label": _update_label(state, "Update and restore profiles"),
                 "title": "Resume update…" if state.get("update_pending") else "Update Claude…",
                 "disabled": bool(state.get("busy") or state.get("storage_error"))})
    if state.get("update_pending"):
        rows.append(_cancel_update_row(state))
    if state.get("update_pending") or state.get("busy"):
        hint("claude_desktop_update_status", state.get("operation") if state.get("busy") else "Resume the unfinished update to restore profiles and Dock indicators, or cancel it.")
    rows.append({"kind": "button", "id": "claude_desktop_guide", "label": "Profiles and Dock icons",
                 "title": "Show guide", "disabled": bool(state.get("busy"))})
    rows.append({"kind": "disclosure", "id": "claude_desktop_help", "label": "About profiles",
                 "value": "claude_desktop_help" in expanded})
    if "claude_desktop_help" not in expanded:
        return [{"section": SETTINGS_SECTION_DESKTOP, **row} for row in rows]
    for key, title, body in (
        ("open", "Opening profiles", "Open profile brings it forward. Other profiles keep running."),
        ("shortcut", "Dock icons", "A numbered icon opens its own profile. Its dot means it’s running. Quit closes only that profile. Claude’s original icon may open any running profile. Use Default → Open in OpenSwap for your original session."),
        ("signin", "Sign-in", "Sign in inside each profile. OpenSwap adds its account to Claude Code automatically. Complete browser authorization if asked; Continue setup resumes a canceled sign-in. Your current CLI account stays selected."),
        ("signin_window", "Browser returns", "The browser may say Open OpenSwap. Choose your Claude profile to finish sign-in or connect an app. Keep OpenSwap running. If the wrong window opens, choose Reconnect sign-in and start again."),
        ("details", "Account details", "Your existing Claude profile appears as Default automatically. Add profile creates an additional sign-in. Email and organization update automatically; macOS may request Keychain access. Manage updates in Account details."),
        ("archive", "Archiving", "Keeps sign-ins, data and open windows. Shortcuts are disabled until restored. Saved Claude Code accounts stay available. Restore does not open the profile. Remove, under Archived profiles, moves a profile's files to the Trash."),
        ("limits", "Limitations", "Usage comes from the matching Claude Code account. Check the account inside Code and Cowork. Chrome pairing is unavailable."),
    ):
        hint(f"claude_desktop_{key}_hint", f"{title}: {body}" if key != "limits" else body)
    return [{"section": SETTINGS_SECTION_DESKTOP, **row} for row in rows]


def this_mac_rows(login_item: dict | None) -> list[dict]:
    """General › This Mac: the Open at login toggle and what it last did.

    ``login_item`` keys, all optional: ``enabled`` (the login item's plist
    exists), ``temporary`` (a translocated or mounted copy: the toggle is
    off-limits), ``busy`` (a change is running), ``outcome`` (the last
    ``launch_agent.set_login_item`` result), ``error`` (its message when it
    raised), ``start_failed`` (``login_item_status.json`` records a failed
    start) and ``as_login_item`` (this copy is the launchd job).

    While the toggle is on and the last start failed, a copy launchd did not
    start shows a warning with a button to Login Items: the toggle alone
    would claim it works when macOS refused it.
    """
    state = login_item if isinstance(login_item, dict) else {}
    temporary = bool(state.get("temporary"))
    enabled = bool(state.get("enabled"))
    rows = [
        {
            "kind": "group",
            "style": "section",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "group_this_mac",
            "label": "This Mac",
        },
        {
            "kind": "toggle",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "open_at_login",
            "label": "Open at login",
            "value": enabled,
            "disabled": temporary or bool(state.get("busy")),
        },
    ]
    if enabled and state.get("start_failed") and not state.get("as_login_item"):
        rows.append({
            "kind": "button",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "open_at_login_failed",
            "label": OPEN_AT_LOGIN_FAILED,
            "title": "Open Login Items",
            "value": LOGIN_ITEMS_SETTINGS_URL,
        })
    if temporary:
        note = OPEN_AT_LOGIN_MOVE_HINT
    elif state.get("error"):
        note = _bounded_text(state.get("error"), 240)
    elif state.get("outcome") == "disabled_after_quit":
        note = OPEN_AT_LOGIN_AFTER_QUIT_HINT
    else:
        note = ""
    if note:
        rows.append({
            "kind": "group",
            "style": "hint",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "open_at_login_hint",
            "label": note,
            "lines": _hint_lines(note),
        })
    return rows


def _this_mac_setup_rows(
    *,
    status_line: bool,
    bundled_widget: bool,
    status_line_other: bool = False,
    temporary: bool = False,
) -> list[dict]:
    """General › This Mac after Open at login: the rest of the terminal's setup.

    The status line toggle is on only when the hook runs this OpenSwap. One
    for another OpenSwap (a bare ``openswap statusline`` PATH may send to an
    older uv install, or another copy) shows as off with a hint; turning it
    on repoints it. From a translocated or mounted copy (``temporary``, the
    same fact Open at login reads) the status line cannot be turned on: the
    hook would pin a path that disappears. Turning it off stays possible.
    """
    # Lazy: widget_install pulls in widget_snapshot, which imports menubar.
    from openswap.widget_install import ADD_WIDGET_HINT

    blocked = bool(temporary) and not status_line
    rows = [
        {
            # `openswap statusline --install/--uninstall`, through the same
            # statusline.set_installed.
            "kind": "toggle",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "claude_status_line",
            "label": "Claude Code status line",
            "value": bool(status_line),
            "disabled": blocked,
        },
    ]
    note = ""
    if blocked:
        note = STATUS_LINE_MOVE_HINT
    elif status_line_other and not status_line:
        note = STATUS_LINE_OTHER_HINT
    if note:
        rows.append({
            "kind": "group",
            "style": "hint",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "claude_status_line_hint",
            "label": note,
            "lines": _hint_lines(note),
        })
    if bundled_widget:
        rows.append({
            "kind": "group",
            "style": "hint",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "widget_hint",
            "label": ADD_WIDGET_HINT,
            "lines": _hint_lines(ADD_WIDGET_HINT),
        })
        # The app at a stable location (the same fact as the widget hint):
        # the setup wizard again, from Welcome (plan 021).
        rows.append({
            "kind": "button",
            "section": SETTINGS_SECTION_GENERAL,
            "id": "setup_assistant",
            "label": "Setup assistant",
            "title": "Open",
            "value": None,
        })
    return rows


def _bounded_text(value, limit: int = 120) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if c.isprintable())[:limit]


def _remote_tasks_account_row(picker) -> dict:
    """Popup row for the Remote tasks account pin; no AppKit.

    Options are ``(value, label)`` or ``(value, label, {"disabled": True})``.
    Eligible Codex roster slots carry their opaque ``codex:`` reference (the
    pinned one is the selected, checkmarked item), ``""`` is "None", and
    Claude accounts are listed disabled: they wait on a separate Claude
    authentication gate. Built from roster metadata the controller read off
    the UI thread; until it arrives the row is a disabled placeholder.
    """
    row = {
        "kind": "popup",
        "section": SETTINGS_SECTION_REMOTE,
        "id": "remote_tasks_account",
        "label": "Tasks use",
        "wide": True,
    }
    if not isinstance(picker, dict):
        return {**row, "options": [("", "Loading accounts…")], "value": "", "disabled": True}
    pinned = picker.get("pinned_account_ref")
    pinned = pinned if isinstance(pinned, str) and pinned.startswith(("codex:", "claude:")) else None
    options: list[tuple] = [("", "None")]
    listed = set()
    for entry in picker.get("codex") or []:
        if not isinstance(entry, dict):
            continue
        number = _bounded_text(entry.get("number"), 8)
        name = _bounded_text(entry.get("email")) or "(no email)"
        alias = _bounded_text(entry.get("alias"), 40)
        label = f"Codex {number} · {name}" + (f" ({alias})" if alias else "")
        ref = entry.get("account_ref")
        if entry.get("eligible") is True and isinstance(ref, str) and ref.startswith("codex:"):
            options.append((ref, label))
            listed.add(ref)
        else:
            options.append((f"ineligible:{number}", f"{label} — API key, not eligible", {"disabled": True}))
    for entry in picker.get("claude") or []:
        if not isinstance(entry, dict):
            continue
        number = _bounded_text(entry.get("number"), 8)
        name = _bounded_text(entry.get("email")) or "(no email)"
        alias = _bounded_text(entry.get("alias"), 40)
        label = f"Claude Code {number} · {name}" + (f" ({alias})" if alias else "")
        ref = entry.get("account_ref")
        if entry.get("eligible") is True and isinstance(ref, str) and ref.startswith("claude:"):
            options.append((ref, label))
            listed.add(ref)
        else:
            options.append((f"ineligible-claude:{number}", f"{label} — not eligible", {"disabled": True}))
    if pinned is not None and pinned not in listed:
        options.append((pinned, "Pinned account was removed", {"disabled": True}))
    return {**row, "options": options, "value": pinned or ""}


def _remote_tasks_web_choice_row(picker) -> dict:
    """Popup of allow/disallow toggles for the accounts a control service may
    choose per job; no AppKit.

    The selected item is a summary (``""``, a no-op); every other item names
    its action, ``allow:<codex ref>`` or ``disallow:<codex ref>``, so a stale
    menu can never flip an account the wrong way. Allowed accounts carry a
    check mark; the pinned default is shown checked but disabled (pin another
    account, or use ``openswap worker account disallow --clear-default``).
    Claude and API-key slots are not offered.
    """
    row = {
        "kind": "popup",
        "section": SETTINGS_SECTION_REMOTE,
        "id": "remote_tasks_web_choice",
        "label": "Also allow",
        "wide": True,
    }
    if not isinstance(picker, dict):
        return {**row, "options": [("", "Loading accounts…")], "value": "", "disabled": True}
    pinned = picker.get("pinned_account_ref")
    allowlist = [entry for entry in picker.get("allowlist") or [] if isinstance(entry, dict)]
    allowed = {
        entry.get("identity") for entry in allowlist
        if isinstance(entry.get("identity"), str) and entry["identity"].startswith(("codex:", "claude:"))
    }
    count = len(allowed)
    summary = "No accounts allowed" if count == 0 else f"{count} account{'s' if count != 1 else ''} allowed"
    options: list[tuple] = [("", summary)]
    listed = set()
    entries = [("Codex", "codex:", e) for e in picker.get("codex") or []] + [
        ("Claude Code", "claude:", e) for e in picker.get("claude") or []]
    for provider_name, prefix, entry in entries:
        if not isinstance(entry, dict) or entry.get("eligible") is not True:
            continue
        ref = entry.get("account_ref")
        if not isinstance(ref, str) or not ref.startswith(prefix):
            continue
        number = _bounded_text(entry.get("number"), 8)
        name = _bounded_text(entry.get("email")) or "(no email)"
        alias = _bounded_text(entry.get("alias"), 40)
        label = f"{provider_name} {number} · {name}" + (f" ({alias})" if alias else "")
        listed.add(ref)
        if ref == pinned:
            options.append((f"default:{ref}", f"✓ {label} — default", {"disabled": True}))
        elif ref in allowed:
            options.append((f"disallow:{ref}", f"✓ {label}"))
        else:
            options.append((f"allow:{ref}", f"   {label}"))
    for entry in allowlist:
        identity = entry.get("identity")
        if identity in listed or not isinstance(identity, str) or not identity.startswith(("codex:", "claude:")):
            continue
        name = _bounded_text(entry.get("label"), 60) or "account"
        if identity == pinned:
            options.append((f"default:{identity}", f"✓ {name} — removed, default", {"disabled": True}))
        else:
            options.append((f"disallow:{identity}", f"✓ {name} — removed from roster"))
    return {**row, "options": options, "value": ""}


def _assistant_accounts_row(status: dict) -> list[dict]:
    """OpenTag's switch for this Mac; nothing until it is known, and with one account nothing to choose."""
    value = status.get("assistant_accounts")
    picker = status.get("account_picker")
    allowed = picker.get("allowlist") if isinstance(picker, dict) else None
    if type(value) is not bool or not (value or len(allowed or []) > 1):
        return []
    return [{"kind": "toggle", "section": SETTINGS_SECTION_REMOTE, "id": "remote_tasks_assistant_accounts",
             "label": "Assistants can choose the account", "value": value,
             "disabled": status.get("operation") is not None}]


def _worker_active_job_id(snapshot: dict) -> str | None:
    active = snapshot.get("active_job")
    job_id = active.get("job_id") if isinstance(active, dict) else None
    if isinstance(job_id, str) and job_id and len(job_id) <= 128 and job_id.isascii():
        return job_id
    return None


# After the pointer leaves the popover (not on open). Click-outside still
# dismisses immediately.
POPOVER_AUTO_CLOSE_S = 12.0
HEADER_TITLE_H = 20.0
HEADER_CONTROL_GAP = 6.0
# A 13pt NSTextField draws its capitals centered this far below the frame's
# top, so a header label sits at ``row_mid - HEADER_LABEL_CAP_MID``.
HEADER_LABEL_CAP_MID = 8.5
SETTINGS_HEADER_GAP = 8.0
SETTINGS_POPUP_W = 118.0
# Was 312. The extra's popover is the "dropdown"; 390 is +25%.
PANEL_WIDTH = 390.0
# Room the popover's arrow and a gap above the Dock take from the screen.
PANEL_SCREEN_MARGIN = 24.0
MIN_CARD_LIST_H = 120.0


@dataclass(frozen=True)
class NotificationCopy:
    """Title / subtitle / body for ``rumps.notification``, in that order."""

    title: str
    subtitle: str = ""
    body: str = ""
    sound: bool | None = None

    def rumps_args(self) -> tuple[str, str, str]:
        return (self.title, self.subtitle, self.body)


_RESET_WINDOW_NAMES = {"five_hour": "5-hour", "seven_day": "weekly"}


def notification_copy_for_reset_event(event, now: float) -> NotificationCopy:
    """Mac banner for a reset event (``openswap.reset_events.ResetEvent``)."""
    label = event.reading.label
    window_name = _RESET_WINDOW_NAMES[event.window]
    remaining = 100 - event.used_pct
    if event.type == "window.started":
        clock = oauth.reset_clock_string(
            datetime.fromtimestamp(event.resets_at, timezone.utc),
            datetime.fromtimestamp(now, timezone.utc),
        )
        return NotificationCopy(
            title=f"{label}: 5-hour window started",
            body=f"{remaining:.0f}% left · resets {clock}",
        )
    if event.type == "window.ending_soon":
        countdown = (
            _live_countdown({"resets_at": event.resets_at_iso}, now)
            if event.resets_at - now >= 60
            else "under a minute"
        )
        return NotificationCopy(
            title=f"{label}: {window_name} ends in {countdown}",
            body=f"{remaining:.0f}% left",
        )
    return NotificationCopy(title=f"{label}: {window_name} reset", body="Full quota available")


def account_short_name(
    email: str | None = None,
    alias: str | None = None,
    number=None,
) -> str:
    """Glanceable account identity: alias, else email local-part, never ``Account-N (email)``."""
    if alias:
        return str(alias)
    if email:
        return _local_part(str(email))
    if number is not None and str(number) != "":
        return f"account {number}"
    return "unknown"


def account_card_names(email, alias, org_name) -> tuple[str, str]:
    """(title, subtitle) for extra/widget cards.

    Alias wins as title. Otherwise the display tag (org name or
    'personal'). Email is always the subtitle when it differs from title.
    """
    title = alias or (org_name.strip() if org_name else "personal")
    email = email or ""
    subtitle = email if email != title else ""
    return title, subtitle


def _alias_key(number, provider: str = "claude") -> str:
    key = str(number)
    if provider == "codex" and not key.startswith("codex:"):
        return f"codex:{key}"
    return key


def _alias_lookup(
    number,
    email: str | None,
    aliases: dict[str, str] | None,
    *,
    provider: str = "claude",
) -> str | None:
    if not aliases:
        return None
    if number is not None:
        found = aliases.get(_alias_key(number, provider))
        if found:
            return found
    if email:
        return aliases.get(email) or None
    return None


def _name_from_ref(
    ref: dict | None,
    aliases: dict[str, str] | None,
    *,
    provider: str = "claude",
) -> str:
    if not isinstance(ref, dict):
        return "unknown"
    email = ref.get("email")
    number = ref.get("number")
    alias = ref.get("alias") or _alias_lookup(
        number, email, aliases, provider=provider
    )
    return account_short_name(email, alias, number)


def format_local_reset(value: str | None, *, now: datetime | None = None) -> str | None:
    """Turn an ISO-Z / ISO-offset timestamp into a local clock like ``3:42 PM``.

    Adds a weekday when the reset is not today. Returns None when unparseable.
    """
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone()
    clock = f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"
    now_local = (now or datetime.now().astimezone()).astimezone()
    if local.date() != now_local.date():
        return f"{local.strftime('%a')} {clock}"
    return clock


def _abbrev_cwd(cwd: str) -> str:
    """Last two path parts, e.g. ``/Users/x/proj`` → ``x/proj``."""
    p = Path(str(cwd).rstrip("/\\"))
    if p.parent.name:
        return f"{p.parent.name}/{p.name}"
    return p.name or str(cwd)


def format_running_line(sessions, ides) -> str | None:
    """None when both lists empty.

    One session: ``Claude Code is running in {cwd}.``
    Multiple: ``Claude Code is running ({n} sessions).``
    IDE only: ``Claude Code is running in {ide_name}.``
    Prefer session cwd (abbreviate to last two path parts) over listing PIDs.
    Never include pid numbers in the string.
    """
    n = len(sessions or ())
    if n == 1:
        cwd = str(getattr(sessions[0], "cwd", "") or "")
        place = _abbrev_cwd(cwd)
        if place:
            return f"Claude Code is running in {place}."
        return "Claude Code is running."
    if n > 1:
        return f"Claude Code is running ({n} sessions)."
    if ides:
        name = str(getattr(ides[0], "ide_name", "") or "").strip() or "an IDE"
        return f"Claude Code is running in {name}."
    return None


def organization_suggestion_key(email: str, organization_uuid: str) -> str:
    return "/".join(normalized_identity(email, organization_uuid))


def missing_organizations(detected, saved_organizations, hidden=(), adding=None) -> list[dict]:
    """Organizations a signed-in Desktop email can use that Claude Code has no login for.

    ``detected`` is ``(profile id, (email, ((uuid, name), ...)))`` per Desktop
    profile, ``saved_organizations(email)`` the ``{uuid: name}`` already saved
    and ``adding`` the ``(email, uuid, name)`` of a sign-in in progress. One
    row per email and organization, in detection order, without the dismissed
    ones. The sign-in in progress always has a row, so it can be canceled
    after its suggestion is dismissed or its Desktop profile signs out.
    """
    hidden = set(hidden)
    found: dict[str, dict] = {}
    for profile, (email, organizations) in detected:
        saved = saved_organizations(email)
        for uuid, name in organizations:
            key = organization_suggestion_key(email, uuid)
            if uuid.lower() not in saved and key not in hidden:
                found.setdefault(key, {"key": key, "profile": profile, "email": email, "uuid": uuid,
                                       "name": name, "adding": False})
    if adding:
        email, uuid, name = adding
        key = organization_suggestion_key(email, uuid)
        row = found.get(key) or {"key": key, "profile": None, "email": email, "uuid": uuid, "name": name}
        found[key] = {**row, "adding": True}
    return list(found.values())


def shows_organization_suggestions(provider: str, account_state: str, has_cards: bool) -> bool:
    """Not while the roster is loading or unreadable: every organization would read as not added."""
    return provider == "claude" and (has_cards or account_state == "ready")


def missing_organizations_line(missing) -> str:
    if not missing:
        return ""
    adding = next((m for m in missing if m["adding"]), None)
    if adding:
        return f"Finish the {adding['name']} sign-in in your browser"
    if len(missing) == 1:
        return f"1 organization not added: {missing[0]['name']}"
    return f"{len(missing)} organizations not added"


def missing_organizations_menu(missing) -> list[tuple[str, str, str] | None]:
    """``(title, action, key)`` rows for the hint's menu; ``None`` is a separator."""
    rows: list[tuple[str, str, str] | None] = [
        (f"Cancel sign-in to {m['name']} ({m['email']})", "cancel", m["key"]) if m["adding"]
        else (f"Add {m['name']} ({m['email']})", "add", m["key"])
        for m in missing
    ]
    rows.append(None)
    rows.extend((f"Don’t suggest {m['name']} ({m['email']})", "hide", m["key"]) for m in missing)
    return rows


def claude_add_organization_opened_message(name: str) -> str:
    return (
        f"Sign in with the browser window that opened and choose {name} when "
        "Claude asks which organization to use. OpenSwap adds it to your list; "
        "Claude Code stays on the account it is using now."
    )


def format_codex_running_line(procs) -> str | None:
    """None when empty.

    One without cwd: ``Codex is running.``
    One with cwd: ``Codex is running in {last two path parts}.``
    Multiple: ``Codex is running ({n} sessions).``
    Never include pid numbers in the string.
    """
    n = len(procs or ())
    if n == 1:
        cwd = str(getattr(procs[0], "cwd", "") or "")
        place = _abbrev_cwd(cwd) if cwd else ""
        if place:
            return f"Codex is running in {place}."
        return "Codex is running."
    if n > 1:
        return f"Codex is running ({n} sessions)."
    return None


# A switch and a login each write the config and the credential as two steps;
# a drift has to outlive this before it is one and not the middle of either.
IDENTITY_SETTLE_S = 10.0
# Half the hourly budget at most: a state that retries for hours (offline, no
# credential) must leave room for a real incident's two passes.
IDENTITY_RETRY_S = 600.0
# Every pass is charged, clean ones included: each costs a Keychain read per
# slot, and an external writer flipping the identity is what would drive them.
IDENTITY_ATTEMPTS_PER_HOUR = 12


class IdentityDriftWatch:
    """When the extra runs ``Engine.identity_drift``, and what it reports (#46).

    Armed at startup and whenever the live identity differs from the one the
    last pass saw (the identity, not its slot: every unmanaged login is slot
    None). A drift is reported once, on a second sighting a settle window
    after the first, with the evidence gathered at the FIRST: that is the
    moment closest to the write, and a short-lived writer may be gone by the
    second. Passes that could not tell retry on a backoff, and every pass
    draws on an hourly budget. A spent budget only postpones: the states that
    spend it (Keychain locked, offline, a flapping writer) end on their own.

    Not locked. ``slot_seen``/``ready`` run on the main-thread tick, the rest
    on the refresh worker, and the tick skips both while ``_refreshing`` is
    set, which spans the worker's whole life. A caller that breaks that (a
    pass started from another thread, or outside ``_worker``) needs a lock.
    """

    def __init__(self) -> None:
        self._due = True
        self._retry_at = 0.0
        self._seen: tuple | None = None
        self._checked: tuple | None = None
        self._pending: tuple | None = None
        self._pending_since = 0.0
        self._pending_line: str | None = None
        self._attempts: list[float] = []
        self._warned_exhausted = False
        self._indeterminate_logged = False

    def _budget_floor(self, now: float) -> float:
        """Earliest time another attempt fits the hourly budget (0: now)."""
        self._attempts = [t for t in self._attempts if now - t < 3600]
        if len(self._attempts) < IDENTITY_ATTEMPTS_PER_HOUR:
            return 0.0
        return min(self._attempts) + 3600

    def slot_seen(self, live: tuple | None, now: float) -> bool:
        """Arm when the live identity is not the one the last pass saw."""
        self._seen = live
        if live == self._checked:
            return False
        # A move is news: the backoff it would wait out belongs to the state
        # it just replaced, and the evidence is freshest now. The budget, which
        # every pass draws on, is what bounds a writer that keeps moving it.
        self._due = True
        self._retry_at = self._budget_floor(now)
        return True

    def ready(self, now: float) -> bool:
        """Side-effect-free ``begin``, for the tick that only kicks a pass."""
        return self._due and now >= self._retry_at

    def begin(self, now: float) -> str:
        """``"run"``, ``"wait"``, or (once per spent budget) ``"exhausted"``."""
        if not self._due:
            return "wait"
        floor = self._budget_floor(now)
        if floor > now:
            self._retry_at = max(self._retry_at, floor)
            if self._warned_exhausted:
                return "wait"
            self._warned_exhausted = True
            return "exhausted"
        if now < self._retry_at:
            return "wait"
        self._warned_exhausted = False
        self._attempts.append(now)
        return "run"

    def record(
        self, now: float, live: tuple | None, drift, line: str | None
    ) -> str | None:
        """Take a pass's result and its log line; returns the line to log."""
        self._checked = live
        if drift is None:
            self._due = False
            self._pending = None
            self._indeterminate_logged = False
            return None
        if drift.outcome != "observed":
            # Not evidence either way, so a pending drift survives it.
            self._due = True
            self._retry_at = now + IDENTITY_RETRY_S
            if drift.outcome != "indeterminate" or self._indeterminate_logged:
                return None
            self._indeterminate_logged = True
            return line
        key = (drift.config_identity, drift.owner_slot)
        if self._pending != key:
            self._pending, self._pending_since, self._pending_line = key, now, line
        if now - self._pending_since < IDENTITY_SETTLE_S:
            self._due = True
            self._retry_at = self._pending_since + IDENTITY_SETTLE_S
            return None
        # Reported, and the incident is over as far as the watch goes: nothing
        # re-arms it while the identity stays put, and if the same drift comes
        # back after the identity moved, that is a new incident with new
        # evidence.
        self._due = False
        self._indeterminate_logged = False
        reported, self._pending, self._pending_line = self._pending_line, None, None
        return reported

    def failed(self, now: float) -> None:
        """A pass raised. Backed off, and pinned to the identity the tick last
        saw, so the config writes Claude Code makes all day cannot re-arm a
        pass that will only raise again."""
        self._checked = self._seen
        self._due = True
        self._retry_at = now + IDENTITY_RETRY_S


def _local_iso_or_unknown(epoch_s) -> str:
    try:
        return datetime.fromtimestamp(epoch_s).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return "unknown"


def format_identity_drift_log(
    drift,
    sessions,
    unreadable: int,
    config_mtime: float | None,
    config_mtime_after: float | None = None,
) -> str:
    """Log line for an identity rewritten outside a switch (#46).

    Carries what it takes to name the writer: when the config was last
    written and every Claude Code session alive at that moment, with its
    entrypoint (``claude-desktop`` vs ``cli``) and start time. ``sessions`` is
    None when they could not be enumerated, which must never read as "none
    were running". ``config_mtime`` is sampled just before the check read the
    identity and ``config_mtime_after`` once it finished: when they differ
    the config was written again meanwhile, and the line says so rather than
    pairing the identity with a write that may not be the one that set it.
    """
    if drift.outcome == "indeterminate":
        what = (
            "could not be checked for a change made outside openswap (the "
            "Keychain, a stored backup or the config is unreadable)"
        )
    else:
        named = (
            f"Account-{drift.config_slot}"
            if drift.config_slot is not None
            else "an unmanaged account"
        )
        what = (
            f"changed outside openswap: config names {named} but the live "
            f"credential is Account-{drift.owner_slot}'s"
        )
    if sessions is None:
        running = "could not enumerate"
    else:
        running = ", ".join(
            f"pid {s.pid} {s.entrypoint} {s.kind} since "
            + (
                _local_iso_or_unknown(s.started_at / 1000)
                if isinstance(s.started_at, (int, float)) and s.started_at
                else "unknown"
            )
            for s in sessions
        ) or "none"
        if unreadable:
            running += f" (+{unreadable} unreadable)"
    written = _local_iso_or_unknown(config_mtime) if config_mtime else "unknown"
    if config_mtime_after and config_mtime_after != config_mtime:
        written += (
            f" (and again at {_local_iso_or_unknown(config_mtime_after)}, "
            "during the check)"
        )
    return f"Active account {what}. Config written {written}; running: {running}"


def switch_restart_hint(running: bool) -> str:
    """Restart sentence when Claude Code is live; otherwise empty."""
    if running:
        return "Restart Claude Code to apply now, or wait about 30 seconds."
    return ""


def switch_codex_restart_hint(running: bool) -> str:
    """Restart sentence when a Codex TUI is live; otherwise empty."""
    if running:
        return "Restart Codex to apply."
    return ""


def notification_copy_for_event(
    event, aliases: dict[str, str] | None = None, *, running: bool = True
) -> NotificationCopy | None:
    """Glanceable copy for menu-bar notifications, or None when the event is silent.

    Poll / no-switch / sleep / dry-run ticks do not notify. Account identity is
    alias-or-short-name, never ``Account-N (email)``. Trigger jargon is not the
    headline. Exhausted reset times are local-clock, not ISO-Z. Recovery is not
    a CLI command. Switch toasts include the restart sentence only when
    ``running`` is true (a live Claude Code session/IDE lock, or a Codex TUI).
    """
    kind = getattr(event, "kind", None)
    provider = getattr(event, "provider", "claude")
    if kind == "switch":
        if getattr(event, "dry_run", False):
            return None
        dest = _name_from_ref(
            getattr(event, "to_ref", None), aliases, provider=provider
        )
        src_ref = getattr(event, "from_ref", None)
        src = (
            _name_from_ref(src_ref, aliases, provider=provider) if src_ref else None
        )
        parts = []
        if src:
            parts.append(f"Was {src}.")
        if provider == "codex":
            hint = switch_codex_restart_hint(running)
        else:
            hint = switch_restart_hint(running)
        if hint:
            parts.append(hint)
        return NotificationCopy(title=f"Switched to {dest}", body=" ".join(parts))
    if kind == "account-quarantined":
        name = account_short_name(
            getattr(event, "email", None),
            _alias_lookup(
                getattr(event, "number", None),
                getattr(event, "email", None),
                aliases,
                provider=provider,
            ),
            getattr(event, "number", None),
        )
        if provider == "codex":
            body = "Sign in with this account in Codex, then select it in OpenSwap."
        else:
            body = "Sign in with this account in Claude Code, then select it in OpenSwap."
        return NotificationCopy(
            title=f"{name} was paused",
            body=body,
        )
    if kind == "all-exhausted":
        reset = format_local_reset(getattr(event, "earliest_reset_at", None))
        body = f"Earliest reset at {reset}." if reset else "No reset time is known yet."
        return NotificationCopy(title="All accounts are out of usage", body=body)
    if kind == "config-warning":
        message = str(getattr(event, "message", "") or "A setting is not doing anything.")
        return NotificationCopy(title="Settings need a look", body=message)
    return None


def notification_copy_for_manual_switch(
    dest_name: str, *, running: bool = True, provider: str = "claude"
) -> NotificationCopy:
    """Copy after a user-initiated switch; the title names the destination."""
    if provider == "codex":
        body = switch_codex_restart_hint(running)
    else:
        body = switch_restart_hint(running)
    return NotificationCopy(
        title=f"Switched to {dest_name}",
        body=body,
    )


def notification_copy_for_desktop_switch() -> NotificationCopy:
    """Quiet completion feedback; selected credentials are not UI verification."""
    return NotificationCopy(
        title="ChatGPT reopened",
        body="Check the selected account in ChatGPT.",
        sound=False,
    )


def notification_copy_for_engine_start_failure(message: str) -> NotificationCopy:
    return NotificationCopy(
        title="Auto-switch didn't start",
        body=str(message) or "The auto-switch engine failed to start.",
    )


def notification_copy_for_kickoff(
    results: list[KickoffResult],
) -> NotificationCopy | None:
    """Copy after a scheduled 5h kickoff pass. None when nothing was attempted."""
    if not results:
        return None

    def provider_name(result: KickoffResult) -> str:
        return {
            "claude": "Claude Code",
            "codex": "Codex",
            "openswap": "OpenSwap",
        }.get(result.provider, str(result.provider).title())

    def full_name(result: KickoffResult) -> str:
        return f"{provider_name(result)} · {result.name}"

    ok = [result for result in results if result.success]
    bad = [result for result in results if not result.success]
    if ok and not bad:
        if len(ok) == 1:
            title = f"Started {provider_name(ok[0])} 5-hour window"
        else:
            title = "Started 5-hour windows"
        body = "Pinged " + ", ".join(full_name(result) for result in ok) + "."
    elif ok and bad:
        title = "Some 5-hour windows didn't start"
        started = ", ".join(full_name(result) for result in ok)
        failed = ", ".join(full_name(result) for result in bad)
        body = f"Started: {started}. Couldn't start: {failed}."
    else:
        if len(bad) == 1:
            result = bad[0]
            title = f"Couldn't start {provider_name(result)} 5-hour window"
            if kickoff_failure_requires_relogin(result.error):
                app = "Codex" if result.provider == "codex" else "Claude Code"
                body = (
                    f"{result.name}: OAuth expired. Sign in again with {app}; "
                    "OpenSwap will retry later."
                )
            else:
                lines = [
                    line.strip()
                    for line in str(result.error).splitlines()
                    if line.strip()
                ]
                lines = [
                    line
                    for line in lines
                    if not line.lower().startswith(
                        "reading additional input from stdin"
                    )
                ]
                error = lines[-1] if lines else "The account could not be reached."
                body = f"{result.name}: {error}"[:200]
        else:
            title = "Couldn't start 5-hour windows"
            body = "Couldn't start: " + ", ".join(
                full_name(result) for result in bad
            ) + "."
    return NotificationCopy(title=title, body=body)


def kickoff_action_required_after_results(
    current: dict[str, float],
    results: list[KickoffResult],
    *,
    now: float,
) -> dict[str, float]:
    """Apply provider/account kickoff outcomes to the popover warning state."""
    updated = dict(current)
    for result in results:
        if not result.account_num:
            continue
        if result.success:
            updated.pop(result.account_num, None)
        elif kickoff_failure_requires_relogin(result.error):
            updated[result.account_num] = now
    return updated


def reconcile_kickoff_action_required(
    current: dict[str, float], accounts: list | tuple
) -> dict[str, float]:
    """Clear warnings only after a newer healthy usage read proves recovery."""
    updated = dict(current)
    for row in accounts:
        num, _email, _active, display, _last, _alias, _org, _dis, fetched_at = row
        failed_at = updated.get(str(num))
        if (
            failed_at is not None
            and isinstance(display, dict)
            and isinstance(fetched_at, (int, float))
            and fetched_at > failed_at
        ):
            updated.pop(str(num), None)
    return updated


def notification_copy_for_relogin(
    name: str, *, provider: str = "claude"
) -> NotificationCopy:
    provider_name = "Codex" if provider == "codex" else "Claude Code"
    if provider == "codex":
        body = "Your sign-in expired. Sign in again with Codex; OpenSwap will detect it."
    else:
        body = "Your sign-in expired. Sign in with Claude Code, then select that account."
    return NotificationCopy(
        title=f"{provider_name} · {name} signed out",
        body=body,
    )


def notification_copy_for_relogin_captured(name: str) -> NotificationCopy:
    return NotificationCopy(
        title=f"{name} is signed in again",
        body="Credentials updated.",
    )


@dataclass(frozen=True)
class ReloginClickPlan:
    """What a signed-out card click should do. Never captures the wrong org."""

    kind: str  # capture | open_login | confirm_open_login
    slot_name: str
    login_email: str
    live_name: str | None = None
    # Why a click can't just switch: expired (saved login is dead), missing
    # (no saved login at all), unverified (saved login couldn't be checked).
    reason: str = "expired"


def display_needs_relogin(display) -> bool:
    return display == SENTINEL_NOTES[USAGE_RELOGIN_REQUIRED]


def display_needs_restore(display) -> bool:
    return display == SENTINEL_NOTES[USAGE_LIVE_CREDENTIAL_MISSING]


def display_missing_credentials(display) -> bool:
    return display in (
        USAGE_NO_CREDENTIALS,
        SENTINEL_NOTES[USAGE_NO_CREDENTIALS],
    )


def display_needs_reconcile(display) -> bool:
    return display == SENTINEL_NOTES[USAGE_FOREIGN_CREDENTIAL]


def extra_note_for_display(display, *, provider: str = "claude") -> str | None:
    """Popover note: extra copy for signed-out, otherwise the sentinel string."""
    if display_needs_relogin(display):
        return CODEX_RELOGIN_CARD_NOTE if provider == "codex" else RELOGIN_CARD_NOTE
    if isinstance(display, str):
        return display
    return None


def _compact_measurement_age(fetched_at: object, now: float) -> str | None:
    if not isinstance(fetched_at, (int, float)):
        return None
    seconds = max(0, int(now - float(fetched_at)))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def relogin_slot_nums(snapshot: dict, *, provider: str | None = None) -> set[str]:
    result = set()
    for row in snapshot.get("accounts") or []:
        num = str(row[0])
        row_provider = "codex" if num.startswith("codex:") else "claude"
        if provider is not None and row_provider != provider:
            continue
        if display_needs_relogin(row[3]):
            result.add(num)
    return result


def newly_relogin_slots(prev: set[str], curr: set[str]) -> set[str]:
    return set(curr) - set(prev)


def slot_identity_from_sequence(sequence: dict | None, num) -> tuple[str, str] | None:
    """``(email, organizationUuid)`` for a managed slot, or None."""
    acc = ((sequence or {}).get("accounts") or {}).get(str(num)) or {}
    email = acc.get("email") or ""
    if not email:
        return None
    return email, acc.get("organizationUuid") or ""


def matching_relogin_slot(
    live: tuple[str, str] | None,
    identities: dict[str, tuple[str, str]],
    relogin_nums: set[str],
) -> str | None:
    """Slot whose identity equals the live login and is currently signed out.

    Email is not enough: two orgs can share an address.
    """
    if live is None:
        return None
    for num in relogin_nums:
        if identities.get(str(num)) == live:
            return str(num)
    return None


def plan_relogin_click(
    *,
    live: tuple[str, str] | None,
    slot: tuple[str, str] | None,
    slot_name: str,
    live_name: str | None,
    reason: str = "expired",
) -> ReloginClickPlan | None:
    """Decide capture vs open-login. Capture only when email and org both match."""
    if slot is None:
        return None
    email = slot[0]
    if live is not None and live == slot:
        return ReloginClickPlan("capture", slot_name, email, live_name, reason)
    if live is None:
        return ReloginClickPlan("open_login", slot_name, email, None, reason)
    return ReloginClickPlan(
        "confirm_open_login", slot_name, email, live_name, reason
    )


def relogin_wrong_account_title(plan: ReloginClickPlan) -> str:
    """Alert title: say why a click can't just switch."""
    if plan.reason == "expired":
        return f"{plan.slot_name} needs a new sign-in"
    return f"{plan.slot_name} needs a sign-in"


def _relogin_reason_sentence(plan: ReloginClickPlan) -> str:
    name = plan.slot_name
    if plan.reason == "missing":
        return f"OpenSwap has no saved login for {name}, so it can't switch to it."
    if plan.reason == "unverified":
        return (
            f"OpenSwap couldn't confirm {name}'s saved login, so it can't "
            "switch to it."
        )
    return f"{name}'s saved login has expired, so OpenSwap can't switch to it."


def relogin_wrong_account_message(plan: ReloginClickPlan) -> str:
    """Alert body: the problem, the fix, and what happens to the live login.

    Lead with the reason a click can't just switch (``plan.reason``), then
    the fix, then what happens to the account Claude Code is on now.
    """
    live_name = plan.live_name or "another account"
    return (
        f"{_relogin_reason_sentence(plan)} "
        f"Sign in as {plan.slot_name} in the browser window that opens.\n\n"
        f"Claude Code is on {live_name} right now and will sign out of it. "
        f"{live_name} stays saved in OpenSwap, so you can switch back later."
    )


def reconcile_dialog_copy(
    slot_name: str,
    slot_email: str,
    *,
    owner_email: str | None,
    owner_name: str | None,
) -> tuple[str, str, str]:
    """(title, body, ok button) for a login-mismatch card click.

    ``owner_email`` is who the live token really belongs to (None when it
    could not be checked); ``owner_name`` is set only when that account is
    saved in OpenSwap. The body says what each choice does before anything
    is touched, so the user can fix the source of the mismatch first.
    """
    expected = f"{slot_name} ({slot_email})" if slot_email else slot_name
    if owner_email is None:
        return (
            "Couldn't check Claude Code's login",
            (
                f"OpenSwap expects {expected}, but Claude Code's current login "
                f"doesn't match {slot_name}'s saved login, and OpenSwap couldn't "
                "confirm whose it is. Nothing has been changed.\n\n"
                "Check your connection and try again, or sign in again as "
                f"{slot_name}."
            ),
            f"Sign in as {slot_name}",
        )
    if owner_name:
        other = (
            f"To use {owner_name} instead: click Cancel, then click "
            f"{owner_name}'s card. That switches to {owner_name}'s saved "
            "login; if it's out of date, you'll need to sign in again."
        )
    else:
        other = (
            f"To keep using {owner_email}: click Cancel and add it as an "
            "account first."
        )
    owner = owner_name or owner_email
    return (
        "Claude Code is on a different account",
        (
            f"OpenSwap expects {expected}, but Claude Code's current login "
            f"belongs to {owner_email}.\n\n"
            f"To use {slot_name}: click Restore. OpenSwap puts {slot_name}'s "
            f"saved login back and keeps {owner}'s login.\n\n"
            f"{other}\n\n"
            "Another session using this Claude Code login can change it back. "
            f"Sign in there as {slot_name} too."
        ),
        f"Restore {slot_name}",
    )


def relogin_login_opened_message(slot_name: str) -> str:
    return (
        f"Sign in as {slot_name} in the browser window that opened. "
        "OpenSwap saves the new login when you're done."
    )


def claude_login_mismatch_message(slot_name: str, live_name: str | None) -> str:
    who = live_name or "a different account"
    return (
        f"You signed in as {who}, not {slot_name}. {slot_name} is still "
        f"signed out; click {slot_name} again to retry."
    )


def claude_login_no_login_message(slot_name: str) -> str:
    return (
        f"The sign-in finished, but Claude Code has no account signed in. "
        f"Click {slot_name} again to retry."
    )


def _last_line_detail(output_tail: str) -> str:
    detail = output_tail.strip().splitlines()[-1] if output_tail.strip() else ""
    return f"\n\n{detail}" if detail else ""


def claude_login_failed_message(slot_name: str, output_tail: str) -> str:
    return (
        f"Claude Code could not sign in as {slot_name}. Click {slot_name} "
        f"again to retry.{_last_line_detail(output_tail)}"
    )


def claude_login_timed_out_message(slot_name: str) -> str:
    return (
        f"The sign-in as {slot_name} was not finished in time. Click "
        f"{slot_name} again to retry."
    )


def claude_add_opened_message() -> str:
    return (
        "Your saved accounts stay in OpenSwap. Use the browser window that "
        "opened to sign in to another account and make it active in Claude Code."
    )


def notification_copy_for_claude_added(name: str, *, existed: bool) -> NotificationCopy:
    if existed:
        return NotificationCopy(
            title=f"{name} is already added",
            body="Its login was updated, and Claude Code is using it now.",
        )
    return NotificationCopy(title=f"{name} added", body="Claude Code is using it now.")


def claude_add_unsaved_live_message(
    email: str, org_uuid: str, saved_orgs: dict[str, str], *, incomplete: bool = False
) -> str:
    """``saved_orgs`` is ``saved_organizations(email)``: lowercased UUID to name."""
    org_uuid = (org_uuid or "").lower()
    others = sorted(
        name or ("an unnamed organization" if uuid else "a personal account")
        for uuid, name in saved_orgs.items()
        if uuid != org_uuid
    )
    if incomplete:
        current = (
            f"OpenSwap couldn't confirm that the current Claude Code login for "
            f"{email} is saved, because some saved logins couldn't be read."
        )
    elif org_uuid in saved_orgs:
        current = (
            f"OpenSwap has {email} saved, but its saved copy is older than "
            "Claude Code's current login."
        )
    elif others:
        current = (
            f"{email} is saved for {', '.join(others)}, but Claude Code "
            "currently names a different organization. OpenSwap couldn't "
            "match the current login to a saved copy."
        )
    else:
        current = f"The current Claude Code login for {email} isn't saved in OpenSwap."
    return (
        f"Your existing saved accounts stay in OpenSwap.\n\n{current}\n\n"
        "Adding another account changes Claude Code's active login. To keep "
        "the current login too, cancel and choose Save current login first. "
        "Otherwise, you may need to sign in again to return to it."
    )


def claude_add_backup_failed_message(error: str) -> str:
    return (
        "Your existing saved accounts stay in OpenSwap. OpenSwap couldn't "
        "save the latest version of Claude Code's current login. If you "
        "continue, you may need to sign in again when switching back.\n\n"
        f"Details: {error}"
    )


def claude_add_no_login_message() -> str:
    return (
        "The sign-in finished, but Claude Code has no account signed in. "
        "Click Add account to retry."
    )


def claude_add_failed_message(output_tail: str) -> str:
    return (
        "Claude Code could not sign in. Click Add account to retry."
        f"{_last_line_detail(output_tail)}"
    )


def claude_add_timed_out_message() -> str:
    return "The sign-in was not finished in time. Click Add account to retry."


def resolve_claude_bin(
    which=None,
    extra_dirs: tuple[str, ...] = _CLAUDE_PATH_DIRS,
) -> str | None:
    which_fn = shutil.which if which is None else which
    found = which_fn("claude")
    if found:
        return found
    for folder in extra_dirs:
        candidate = Path(os.path.expanduser(folder)) / "claude"
        if candidate.is_file():
            return str(candidate)
    return None


# ---- pure display helpers (operate on the usage-window dict shape produced by
# ---- oauth.build_usage_result / stored in UsageEntry.last_good) --------------

def tightest_pct(usage: dict | str | None) -> float | None:
    """Highest 5h/7d utilization percentage, or None if unknown.

    Surfaces the binding window's utilization for display. Spend is excluded —
    it isn't a rate-limit window.
    """
    if not isinstance(usage, dict):
        return None
    pcts = [
        window["pct"]
        for window in (usage.get("five_hour"), usage.get("seven_day"))
        if isinstance(window, dict) and isinstance(window.get("pct"), (int, float))
    ]
    return max(pcts) if pcts else None


def _window_pct(usage: dict | str | None, key: str) -> float | None:
    """Utilization pct for a usage window (``five_hour``/``seven_day``), or None."""
    if isinstance(usage, dict):
        window = usage.get(key)
        if isinstance(window, dict) and isinstance(window.get("pct"), (int, float)):
            return float(window["pct"])
    return None


def _resets_at_ts(window: dict | str | None) -> float:
    """POSIX timestamp of a usage window's ``resets_at``; inf if missing/bad."""
    if isinstance(window, dict):
        ra = window.get("resets_at")
        if isinstance(ra, str):
            try:
                return datetime.fromisoformat(ra).timestamp()
            except ValueError:
                pass
    return float("inf")


def _live_countdown(window: dict | str | None, now: float) -> str | None:
    """Time until a usage window resets, computed live from ``resets_at``.

    The cached usage dict's ``countdown`` string is frozen at fetch time, so a
    stale (e.g. last-known-good) entry would show a wrong remaining time. Deriving
    it from the absolute ``resets_at`` keeps it correct between/without refetches.
    Returns ``None`` when there's no ``resets_at`` or it has already passed.
    """
    ts = _resets_at_ts(window)
    if ts == float("inf"):
        return None
    remaining = int(ts - now)
    if remaining <= 0:
        return None
    days, rem = divmod(remaining, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


_WEEKLY_PERIOD_S = 7 * 86400  # weekly limits reset on a fixed 7-day cadence


def _rolled_weekly_window(window: dict | None, now: float) -> dict | None:
    """A weekly window with a passed reset advanced to its next 7-day boundary.

    Weekly limits reset on a fixed weekly cadence, so once the stored
    ``resets_at`` is in the past we know the window rolled over — the stored pct
    belongs to a window that no longer exists. Return a copy reflecting the reset
    state (``pct`` 0, ``resets_at`` advanced to the next future boundary) so the
    menu bar shows the reset from the static schedule alone, without waiting to
    spend tokens on a fresh fetch. Missing/future/unparseable windows are
    returned unchanged.
    """
    if not isinstance(window, dict):
        return window
    ts = _resets_at_ts(window)
    if ts == float("inf") or ts > now:
        return window
    missed = int((now - ts) // _WEEKLY_PERIOD_S) + 1
    new_ts = ts + missed * _WEEKLY_PERIOD_S
    rolled = dict(window)
    rolled["pct"] = 0.0
    rolled["resets_at"] = datetime.fromtimestamp(new_ts, tz=timezone.utc).isoformat()
    rolled.pop("countdown", None)  # recomputed live from the rolled resets_at
    rolled.pop("clock", None)
    return rolled


def usage_summary(
    usage: dict | str | None, now: float | None = None, fetched_at: float | None = None
) -> str:
    """One-line usage summary for an account row (reset countdown computed live).

    ``fetched_at`` is the underlying measurement's fetch time (may be older
    than ``now`` when serving last-good data) — used only to flag a weekly
    window that's meaningfully ahead of pace (issue #125), never the 5h one.
    """
    if isinstance(usage, str):
        return usage
    if usage is None:
        return "usage unavailable"
    if now is None:
        now = time.time()
    parts: list[str] = []
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        window = usage.get(key)
        pace_result = None
        if key == "seven_day":
            window = _rolled_weekly_window(window, now)  # reflect a passed weekly reset
            # Pace against the rolled window, not the raw one: a stale window
            # rolled to 0% has no current-cycle data to compare against, so
            # its (correctly zeroed) pct naturally never reads as "ahead" —
            # computing pace pre-roll would otherwise pair last cycle's high
            # pct with this cycle's freshly-reset 0% display.
            pace_result = pace.compute_pace(window, fetched_at=fetched_at)
        if isinstance(window, dict) and isinstance(window.get("pct"), (int, float)):
            seg = f"{label} {window['pct']:.0f}%"
            if key == "seven_day" and pace_result and pace_result.ahead:
                seg += " (ahead)"
            countdown = _live_countdown(window, now)
            if countdown:
                seg += f" ({countdown})"  # time until this window resets
            parts.append(seg)
    # Per-model weekly limits (e.g. Fable), from the usage API's ``limits`` array.
    for window in usage.get("scoped") or []:
        window = _rolled_weekly_window(window, now)  # weekly cadence, same roll-forward
        pace_result = pace.compute_pace(window, fetched_at=fetched_at)  # against the rolled window, see above
        if isinstance(window, dict) and isinstance(window.get("pct"), (int, float)) and window.get("name"):
            seg = f"{window['name']} {window['pct']:.0f}%"
            if window["pct"] >= 100:
                seg += " (!)"  # maxed model — the usual reason to switch
            elif pace_result and pace_result.ahead:
                seg += " (ahead)"
            countdown = _live_countdown(window, now)
            if countdown:
                seg += f" ({countdown})"
            parts.append(seg)
    spend = usage.get("spend")
    if isinstance(spend, dict) and isinstance(spend.get("pct"), (int, float)):
        parts.append(f"$ {spend['pct']:.0f}%")
    return " · ".join(parts) if parts else "usage unavailable"


def format_account_label(
    num,
    email: str,
    usage: dict | str | None,
    now: float | None = None,
    alias: str | None = None,
    disabled: bool = False,
    fetched_at: float | None = None,
) -> str:
    """Build one account row's menu label."""
    label = f"{alias}  ({email})" if alias else email
    marker = "  (disabled)" if disabled else ""
    return f"{num}  {label}{marker}  {usage_summary(usage, now, fetched_at)}"


def panel_windows(
    usage: dict | str | None,
    now: float | None = None,
    fetched_at: float | None = None,
) -> list[dict]:
    """Usage windows for the popover (drawn bars, not the status-item title).

    Each item is ``{label, pct, countdown, resets_at_ts, ahead, maxed}``.
    Sentinel strings and missing usage produce an empty list — the popover
    shows ``note`` instead. ``resets_at_ts`` is a POSIX timestamp so the
    macOS widget can recompute the countdown between extra refreshes.
    """
    if not isinstance(usage, dict):
        return []
    if now is None:
        now = time.time()
    rows: list[dict] = []
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        window = usage.get(key)
        ahead = False
        if key == "seven_day":
            window = _rolled_weekly_window(window, now)
            result = pace.compute_pace(window, fetched_at=fetched_at)
            ahead = bool(result and result.ahead)
        if isinstance(window, dict) and isinstance(window.get("pct"), (int, float)):
            rows.append(_window_row(label, window, ahead=ahead, maxed=False, now=now))
    for window in usage.get("scoped") or []:
        window = _rolled_weekly_window(window, now)
        if not (
            isinstance(window, dict)
            and isinstance(window.get("pct"), (int, float))
            and window.get("name")
        ):
            continue
        result = pace.compute_pace(window, fetched_at=fetched_at)
        pct = float(window["pct"])
        rows.append(
            _window_row(
                str(window["name"]),
                window,
                ahead=bool(result and result.ahead) and pct < 100,
                maxed=pct >= 100,
                now=now,
            )
        )
    return rows


def _window_row(
    label: str, window: dict, *, ahead: bool, maxed: bool, now: float
) -> dict:
    ts = _resets_at_ts(window)
    return {
        "label": label,
        "pct": float(window["pct"]),
        "countdown": _live_countdown(window, now),
        "resets_at_ts": None if ts == float("inf") else ts,
        "ahead": ahead,
        "maxed": maxed,
    }


def resolve_popover_theme(
    *,
    app_appearance_name: str | None,
    interface_style: str | None,
) -> str:
    """Dark vs light for the menu-bar popover.

    Status items follow the menu bar, which tints with the wallpaper and can
    stay Aqua while System Settings → Appearance is Dark. The popover should
    follow Dark Mode instead. ``AppleInterfaceStyle`` is the live system
    value (unset in Light, ``Dark`` in Dark, including while auto-switching).
    The app appearance is the fallback when that default is missing.
    """
    if (interface_style or "").lower() == "dark":
        return "dark"
    name = str(app_appearance_name or "")
    if "Dark" in name:
        return "dark"
    return "light"


def panel_accounts(snapshot: dict, now: float | None = None) -> list[dict]:
    """Account cards for the popover, from the menubar snapshot dict."""
    if now is None:
        now = time.time()
    cards = []
    kickoff_action_required = {
        str(num) for num in snapshot.get("kickoff_action_required") or []
    }
    for row in snapshot.get("accounts") or []:
        num, email, is_active, display, last_good, alias, org_name, disabled, fetched_at = row
        is_codex = str(num).startswith("codex:")
        provider = "codex" if is_codex else "claude"
        needs_relogin = (
            display_needs_relogin(display) or str(num) in kickoff_action_required
        )
        missing_credentials = display_missing_credentials(display)
        backup_usage_verified = display_needs_restore(display)
        needs_restore = provider == "claude" and (
            backup_usage_verified
            or (
                bool(is_active)
                and missing_credentials
                and isinstance(last_good, dict)
            )
        )
        missing_login = (
            provider == "claude"
            and missing_credentials
            and not needs_restore
            and not bool(disabled)
        )
        needs_reconcile = provider == "claude" and display_needs_reconcile(display)
        age = _compact_measurement_age(fetched_at, now)
        fallback_usage = isinstance(display, str) and isinstance(last_good, dict)
        fallback_is_current = (
            backup_usage_verified
            and isinstance(fetched_at, (int, float))
            and now - float(fetched_at) <= SERVE_TTL_S
        )
        stale = fallback_usage and not fallback_is_current
        if needs_relogin:
            note = (
                CODEX_RELOGIN_CARD_NOTE
                if provider == "codex"
                else RELOGIN_CARD_NOTE
            )
        elif needs_restore:
            if backup_usage_verified and not stale:
                freshness = f"Usage verified {age}" if age else "Usage verified"
                note = f"{freshness} · {RESTORE_CARD_NOTE}"
            else:
                freshness = f"Stale · last updated {age}" if age else "Stale"
                note = f"{freshness} · {RESTORE_CARD_NOTE}"
        elif missing_login:
            note = MISSING_LOGIN_CARD_NOTE
        elif needs_reconcile:
            note = RECONCILE_CARD_NOTE
        else:
            note = extra_note_for_display(display, provider=provider)
            if stale and age and note:
                note = f"Stale · last updated {age} · {note}"
        usage = display if isinstance(display, dict) else last_good
        title, subtitle = account_card_names(email, alias, org_name)
        credit_parent = str((snapshot.get("credit_for") or {}).get(str(num)) or "")
        if credit_parent:
            parent_email = next(
                (str(r[1]) for r in snapshot.get("accounts") or []
                 if str(r[0]) == credit_parent),
                "",
            )
            title = alias or "API credit"
            if parent_email:
                subtitle = f"for {parent_email}"
        if is_codex:
            title = f"Codex · {title}"
        as_of = now
        if stale and isinstance(fetched_at, (int, float)):
            as_of = float(fetched_at)
        windows = panel_windows(
            usage if isinstance(usage, dict) else None, as_of, fetched_at
        )
        if stale:
            # Last-good bars stay, but the reset clock is not live: ticking
            # countdown / wall-clock weekly roll would paint stale quota as
            # a fresh measurement (issue #4).
            windows = [
                {**win, "countdown": None, "resets_at_ts": None}
                for win in windows
            ]
        is_api_key = (
            (snapshot.get("kinds") or {}).get(str(num)) == "api_key"
            or display == USAGE_API_KEY
        )
        cards.append(
            {
                "num": num,
                "title": title,
                "subtitle": subtitle,
                "active": bool(is_active),
                "disabled": bool(disabled),
                "api_key": is_api_key,
                "credit_for": credit_parent,
                "note": note,
                "needs_relogin": needs_relogin,
                "needs_restore": needs_restore,
                "needs_reconcile": needs_reconcile,
                "stale": stale,
                "action_required": (
                    needs_relogin or needs_restore or missing_login or needs_reconcile
                ),
                "fetched_at": fetched_at,
                "windows": windows,
                "provider": provider,
                "email": email,
                "alias": alias or "",
                "identity": (snapshot.get("identities") or {}).get(str(num)),
            }
        )
    return cards


def provider_cards(cards: list[dict], provider: str, *, desktop: bool = True) -> list[dict]:
    """Filter popover cards by UI provider tab.

    The ChatGPT tab intentionally reuses the Codex roster: those credentials
    are shared, while the visible copy makes that relationship explicit.
    ``desktop`` is `chatgpt_tab_desktop`: only the desktop app refuses API
    keys, so the Codex-mode tab leaves them switchable.
    """
    if provider not in ("claude", "chatgpt"):
        return []
    if provider == "claude":
        return [card for card in cards if card.get("provider", "claude") == "claude"]
    result = []
    for card in cards:
        if card.get("provider") != "codex":
            continue
        shown = dict(card)
        if str(shown.get("title", "")).startswith("Codex · "):
            shown["title"] = str(shown["title"])[len("Codex · ") :]
        shown["provider"] = "chatgpt"
        # The account's real rotation flag, kept apart from the desktop-only
        # restriction below so the card menu toggles the right thing.
        shown["account_disabled"] = bool(shown.get("disabled"))
        # Desktop-only restrictions must not change widget/CLI behavior.
        if desktop and shown.get("api_key"):
            shown["disabled"] = True
            shown["note"] = "CLI-only · Switch API-key accounts with Codex CLI."
        result.append(shown)
    return result


def provider_tab_name(provider: str) -> str:
    """Navigation names stay stable when ChatGPT switching is enabled."""
    if provider == "chatgpt":
        return "Codex"
    if provider == "claude_desktop":
        return "Claude Desktop"
    return "Claude Code"


def provider_tabs(settings: MenuBarSettings) -> tuple[str, ...]:
    return ("claude", "claude_desktop", "chatgpt") if settings.desktop_features_enabled else ("claude", "chatgpt")


def provider_tab_title(cards: list[dict], provider: str, *, desktop: bool = True) -> str:
    """Provider tab copy that keeps hidden action-required accounts visible."""
    name = provider_tab_name(provider)
    if provider == "claude_desktop":
        return name
    shown = provider_cards(cards, provider, desktop=desktop)
    if any(
        card.get("needs_restore") or card.get("needs_reconcile")
        for card in shown
    ):
        return f"{name} · Fix login"
    if any(card.get("action_required") for card in shown):
        return f"{name} · Sign in"
    return name


def provider_empty_state(provider: str, state: str = "ready", *, desktop: bool = True) -> dict:
    """Actionable empty copy; never mistake a failed read for an empty roster."""
    name = provider_tab_name(provider)
    if state == "loading":
        return {"title": f"Loading {name} accounts…",
                "body": "Checking your saved logins. This may take a moment.",
                "action": None, "button": "", "hint": "Your current login stays unchanged."}
    if state == "error":
        return {"title": f"Couldn’t load {name} accounts",
                "body": "OpenSwap couldn’t read the account list. Try again; OpenSwap hasn’t changed your saved logins.",
                "action": "retry", "button": "Try again", "hint": "Retrying does not switch accounts."}
    if state == "unavailable":
        return {"title": f"{name} accounts unavailable",
                "body": "The shared Codex account store isn’t available in this session. Restart OpenSwap to reconnect it.",
                "action": None, "button": "", "hint": "Your current login stays unchanged."}
    if provider == "chatgpt":
        return {
            "title": f"Add a {name} account",
            "body": "Add an account without signing out.",
            "action": "start",
            "button": "Sign in with ChatGPT",
            "secondary_action": "capture",
            "secondary_button": "Save current login",
            "hint": "",
        }
    return {
        "title": f"Add your first {name} account",
        "body": "Sign in through your browser, or save the login Claude Code already has.",
        "action": "start",
        "button": "Sign in to Claude Code",
        "secondary_action": "add",
        "secondary_button": "Save current login",
        "hint": "",
    }


# Finish's alert for a login item launchd did not start (Settings shows a
# warning row with a Login Items button for the same thing).
OPEN_AT_LOGIN_FAILED_ALERT = (
    f"{OPEN_AT_LOGIN_FAILED}. If it is off in System Settings › General › "
    "Login Items, turn it on there."
)


def welcome_on_start(
    settings: MenuBarSettings,
    *,
    frozen: bool,
    temporary: bool,
    login_item_runs_this: bool,
) -> str:
    """What the app does about the setup wizard (plan 021) when it starts.

    ``"move"``: a copy at a temporary location (a disk image, or translocated
    from a download) opens the wizard on Move, set up or not, since opening
    a newer DMG is also how a Finder install updates. ``"show"``: open the
    wizard (an LSUIElement app shows no window, so a first launch would look
    like nothing happened). ``"done"``: ``openswap setup`` already pointed
    the login item at this app (``launch_agent.login_item_runs_this``), so
    save ``welcome_done`` and show nothing. ``"none"``: a uv install
    (``openswap setup`` is its path), or a finished setup.
    """
    if not frozen:
        return "none"
    if temporary:
        return "move"
    if settings.welcome_done:
        return "none"
    if login_item_runs_this:
        return "done"
    return "show"


def provider_shared_copy(provider: str, *, desktop: bool = True) -> str:
    """Explain the optional app restart beside the Codex account controls."""
    if provider == "chatgpt" and desktop:
        return "Also restarts ChatGPT"
    return ""


_SECRET_RE = re.compile(r"https?://\S+|\bsk-ant-[A-Za-z0-9_-]+|\b(?:sk|auth)_[A-Za-z0-9_-]+")


def sanitize_token_error(message: str) -> str:
    """Engine error copy for the token page: no URLs, no token-shaped text, one line."""
    text = str(message or "").replace("\n", " ")
    text = _SECRET_RE.sub("", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if len(text) > 180:
        text = text[:180] + "…"
    return text


STALE_PARENT = "stale-parent"

# Claude Code on a Console key spends that organization's purchased credit:
# the monthly API credit included with Max and Team plans does not cover
# Claude Code (Anthropic's "API credits for Max and Team plans" page).
# OpenSwap cannot see or stop a key's spend, so the cap belongs in the
# Console: a workspace spend limit, which the key probe then recognizes.
TOKEN_CREDIT_HINT = (
    "Uses purchased Claude Console credit. The monthly API credit included "
    "with Max and Team doesn't cover Claude Code. Set a Console workspace "
    "spend limit to cap costs."
)


def parent_link_choice(picked, identities: dict):
    """Turn the parent popup's represented ``(num, email, org)`` into the link to send.

    ``None`` when no parent is picked (the standalone item carries an empty slot),
    the ``(email, organizationUuid)`` identity when the snapshot row for that slot
    still matches, else ``STALE_PARENT``.
    """
    if not picked or not str(picked[0]):
        return None
    identity = (str(picked[1]), str(picked[2]))
    email, org = identities.get(str(picked[0])) or ("", "")
    if (str(email), str(org or "")) != identity:
        return STALE_PARENT
    return identity


def token_entry_state(text: str, accounts: list, kinds: dict | None = None) -> dict:
    """Pure model for the Add-from-token page.

    ``accounts`` are the snapshot rows; ``kinds`` the snapshot kinds map. The
    page is stricter than the engine: only ``sk-ant-api`` and ``sk-ant-oat``
    prefixes are accepted, so a stray paste cannot be stored as a login.
    This detects the format only; it does not verify the credential remotely.
    """
    value = (text or "").strip()
    if not value:
        kind, line = None, ""
    elif not re.fullmatch(r"sk-ant-(?:api|oat)[A-Za-z0-9_-]+", value):
        kind, line = None, "Paste a complete Claude API key or setup token."
    elif looks_like_api_key(value):
        kind, line = "api_key", "API key"
    elif value.startswith(SETUP_TOKEN_PREFIX):
        kind, line = "setup_token", "Setup token"
    else:
        kind, line = None, "Paste a complete Claude API key or setup token."
    choices: list[tuple[str, str]] = [("", "Standalone API key")]
    for row in accounts or []:
        num, email, _active, _display, _last_good, alias, org_name, _disabled, _fetched = row
        if str(num).startswith("codex:") or (kinds or {}).get(str(num)) == "api_key":
            continue
        title, _subtitle = account_card_names(email, alias, org_name)
        choices.append((str(num), f"{title} · {email}" if title != email else email))
    return {
        "kind": kind,
        "line": line,
        "show_parent": kind == "api_key",
        "credit_hint": TOKEN_CREDIT_HINT if kind == "api_key" else "",
        "choices": choices,
        "can_add": kind is not None,
        "button": {"api_key": "Save API key", "setup_token": "Save setup token"}.get(kind, "Save token"),
        "hint": {
            "api_key": "API key detected · Uses Claude Console billing.",
            "setup_token": "Setup token detected · Adds a Claude subscription login.",
        }.get(kind, line or "Starts with sk-ant-api… or sk-ant-oat…"),
    }


def login_panel_state(state: dict | None) -> dict:
    """Return safe, concise native-view data for the browser login lifecycle.

    This deliberately accepts backend-shaped dictionaries but only exposes
    display-safe fields. In particular, URLs are represented by ``has_url``;
    the URL itself never becomes public UI state.
    """
    raw = state if isinstance(state, dict) else {}
    stage = str(raw.get("stage") or "idle").lower()
    if stage not in {"idle", "starting", "waiting", "ready", "error", "canceled", "saving", "canceling", "saved"}:
        stage = "error"
    email = str(raw.get("email") or "").strip()
    plan = str(raw.get("plan") or "").strip()
    account_id = str(raw.get("account_id") or "").strip()
    workspace_id = str(raw.get("workspace_id") or "").strip()
    message = str(raw.get("message") or "").strip().replace("\n", " ")
    message = re.sub(r"https?://\S+|\b(?:sk|auth)_[A-Za-z0-9_-]+", "", message).strip()
    message = re.sub(r"\s{2,}", " ", message)[:180]
    code = str(raw.get("device_code") or "").strip()
    mode = str(raw.get("mode") or "browser").lower()
    result = {
        "stage": stage,
        "email": email,
        "plan": plan,
        "account_id": account_id,
        "workspace_id": workspace_id,
        "message": message,
        "has_url": bool(raw.get("has_url")),
        "device_code": code[:64],
        "mode": mode,
        "hint": "",
        "title": "",
        "body": "",
        "actions": [],
    }
    if stage == "starting":
        result.update(title="Preparing sign-in", body="", actions=["cancel"])
    elif stage == "waiting":
        if mode == "device":
            actions = (["open_browser"] if result["has_url"] else []) + ["cancel"]
            if code:
                actions.append("copy_code")
            if result["has_url"]:
                actions.append("copy_link")
            result.update(title="Waiting for sign-in…", body="Enter this code in your browser." if code else "Preparing your code…", actions=actions)
        else:
            actions = (["open_browser"] if result["has_url"] else []) + ["cancel"]
            if result["has_url"]:
                actions.append("copy_link")
            actions.append("device")
            result.update(title="Waiting for sign-in…", body="Finish in your browser.", actions=actions)
    elif stage == "ready":
        result.update(title="Save this account?", body="", actions=["save", "cancel"])
    elif stage == "error":
        result.update(title="Sign-in didn’t finish", body=message or "Try again.", actions=["retry", "cancel"] + ([] if mode == "device" else ["device"]))
    elif stage == "canceled":
        result.update(title="Sign-in canceled", body="", actions=["start", "dismiss"])
    elif stage == "saved":
        result.update(title="Account saved", body="Ready to use.", actions=["dismiss"])
    elif stage == "saving":
        result.update(title="Saving account…", body="", actions=[])
    elif stage == "canceling":
        result.update(title="Canceling sign-in…", body="", actions=[])
    return result


def hold_event_update(current, event):
    """Keep the last engine hold event; a real switch clears it."""
    kind = getattr(event, "kind", None)
    if kind in ("no-switch", "all-exhausted"):
        return event
    if kind == "switch":
        return None
    return current


def hold_event_for_snapshot(event, *, hold_slot, active_num):
    """Drop a cached hold that belongs to a different live slot.

    ``hold_slot=""`` is a real bind (no active account this tick). ``None``
    means the slot is unknown, so the event is kept.
    """
    if event is None:
        return None
    if hold_slot is None:
        return event
    if str(active_num or "") != str(hold_slot):
        return None
    return event


def poll_tick_slot(event) -> str | None:
    """Decision-time slot from a PollEvent; None if this event is not a poll."""
    if getattr(event, "kind", None) != "poll":
        return None
    active = getattr(event, "active", None) or {}
    num = active.get("number")
    return str(num) if num is not None else ""


def hold_cache_after_event(hold_event, hold_slot, tick_slot, event):
    """Advance the extra's hold cache for one engine callback.

    Poll events record the tick's decision-time slot and must not clear it
    when there is not yet a cached hold. Only a switch clears the cache.
    Codex events never update the Claude hold line.
    """
    if getattr(event, "provider", "claude") != "claude":
        return hold_event, hold_slot, tick_slot
    poll_slot = poll_tick_slot(event)
    if poll_slot is not None:
        tick_slot = poll_slot
    prev = hold_event
    new = hold_event_update(prev, event)
    if getattr(event, "kind", None) == "switch":
        return None, None, None
    if new is not None and new is not prev:
        hold_slot = tick_slot if tick_slot is not None else ""
    return new, hold_slot, tick_slot


def extra_hold_line(
    *,
    auto_enabled: bool,
    event,
    active_title: str | None,
    strategy: str,
) -> str | None:
    """Return popover hold copy only when auto-switch is running."""
    if not auto_enabled:
        return None
    return hold_line_from_event(
        event, active_title=active_title, strategy=strategy
    )


def hold_panel_reload_plan(
    *, copy_changed: bool, pending: bool, left_mouse_down: bool
) -> tuple[bool, bool]:
    """Whether to rebuild the open extra for a hold-copy change.

    Returns ``(reload_now, pending)``. A 1s tick must not rebuild under a
    card click: ``mouseUp_`` fires the switch, and replacing the view tree
    first swallows it. Defer until the left button is up.
    """
    pending = pending or copy_changed
    if not pending:
        return False, False
    if left_mouse_down:
        return False, True
    return True, False


def hold_line_from_event(
    event,
    *,
    active_title: str | None = None,
    strategy: str = "best",
) -> str | None:
    """One glanceable sentence from an engine event. Extra does not re-rank."""
    if event is None:
        return None
    kind = getattr(event, "kind", None)
    if kind == "all-exhausted":
        return "All accounts are out of usage."
    if kind != "no-switch":
        return None
    reason = getattr(event, "reason", "") or ""
    detail = str(getattr(event, "detail", "") or "").rstrip(".")
    title = (active_title or "").strip() or "this account"
    window = _HOLD_WINDOW.get(strategy)
    if reason == "already-consuming-soonest":
        # Engine uses this for both "active is soonest" and "sooner peers
        # have no room"; do not claim the active account resets first.
        if window:
            return f"Holding on {title}: no sooner {window} reset with room."
        return f"Holding on {title}: no sooner reset with room."
    if reason == "below-threshold":
        return f"Holding: {detail}." if detail else "Holding: below switch threshold."
    if reason == "cooldown":
        return "Holding: cooldown after last switch."
    if reason == "reset-unknown":
        if window:
            return f"Holding: {window} reset time is unknown."
        return "Holding: reset time is unknown."
    if reason == "no-comparison":
        return "Holding: no candidate has readable usage."
    if reason == "no-candidates":
        return "Holding: no other accounts to switch to."
    if reason == "no-qualifying-candidate":
        return "Holding: no better account yet."
    if reason == "on-api-credit":
        return f"Holding on API credit: {detail}." if detail else "Holding on API credit."
    if reason == "active-api-key":
        return "Holding: API-key accounts have no quota to watch."
    if reason == "api-key-dead":
        return f"Holding: {detail}." if detail else "Holding: this API key no longer works."
    if reason == "active-idle":
        return "Holding: Claude Code is idle."
    if reason == "active-usage-unknown":
        return (
            f"Holding: waiting for usage ({detail})."
            if detail
            else "Holding: waiting for usage."
        )
    if reason == "unmanaged-active-account":
        return "Holding: live login is not a managed account."
    if reason == "no-active-account":
        return "Holding: no active account."
    if reason == "no-viable-target":
        return "Holding: no viable target."
    if reason == "stale-usage":
        return "Holding: usage is stale."
    if reason:
        return f"Holding: {reason.replace('-', ' ')}."
    return None


def _local_part(email: str, limit: int = 12) -> str:
    """Email text before '@', truncated with a trailing '*' marker."""
    local = email.split("@", 1)[0]
    if len(local) > limit:
        return local[: limit - 1] + "*"
    return local


def format_title(
    active_email: str | None,
    active_usage: dict | str | None,
    settings: MenuBarSettings,
    now: float | None = None,
    alias: str | None = None,
    org_name: str | None = None,
    *,
    label_windows: bool = False,
) -> str:
    """Build the menu-bar title from the active account and settings.

    Text is optional: the native status item always displays the OpenSoft logo.
    """
    if active_email is None:
        return ""
    if now is None:
        now = time.time()
    segments: list[str] = []
    if settings.show_account_name:
        org = org_name.strip() if org_name else ""
        segments.append(alias or org or _local_part(active_email))
    if title_shows_5h(settings.title_pct):
        p = _window_pct(active_usage, "five_hour")
        if p is not None:
            segments.append(f"{'5h ' if label_windows else ''}{p:.0f}%")
    if title_shows_7d(settings.title_pct):
        seven = active_usage.get("seven_day") if isinstance(active_usage, dict) else None
        seven = _rolled_weekly_window(seven, now)  # reflect a passed weekly reset
        p = seven["pct"] if isinstance(seven, dict) and isinstance(seven.get("pct"), (int, float)) else None
        if p is not None:
            segments.append(f"{'7d ' if label_windows else ''}{p:.0f}%")
    if settings.title_scoped and isinstance(active_usage, dict):
        # Per-model weekly limits (e.g. Fable), same shape/roll-forward as the
        # dropdown rows; named so multiple scoped models stay distinguishable.
        for window in active_usage.get("scoped") or []:
            window = _rolled_weekly_window(window, now)
            if isinstance(window, dict) and isinstance(window.get("pct"), (int, float)) and window.get("name"):
                segments.append(f"{window['name']} {window['pct']:.0f}%")
    return " · ".join(segments)


def format_menu_bar_title(
    snapshot: dict, settings: MenuBarSettings, now: float | None = None
) -> str:
    """Provider-labeled status text, independent of the popover's selected tab.

    ChatGPT shares the selected Codex credential, but its desktop session is not
    verified by that file. Name that limitation instead of presenting the CLI's
    identity or quota as a verified ChatGPT session or message limit.
    """
    provider = settings.menu_bar_provider
    if provider == "logo":
        return ""
    if now is None:
        now = time.time()
    titles = []
    if provider in ("claude", "both"):
        if snapshot.get("active_email"):
            detail = format_title(
                snapshot["active_email"], title_usage(snapshot), settings,
                now=title_clock(snapshot, now), alias=snapshot.get("active_alias"),
                org_name=snapshot.get("active_org"), label_windows=True,
            )
            titles.append("Claude Code" + (f" · {detail}" if detail else ""))
        else:
            titles.append("Claude Code · No account")
    if provider in ("chatgpt", "both"):
        desktop = chatgpt_tab_desktop(settings)
        number = snapshot.get("codex_active_num")
        active = next(
            (row for row in snapshot.get("accounts") or []
             if number is not None and str(row[0]) == f"codex:{number}"
             and (not desktop or ((snapshot.get("kinds") or {}).get(str(row[0])) != "api_key"
                                  and row[3] != USAGE_API_KEY))),
            None,
        )
        if active is None:
            titles.append("ChatGPT · No shared account" if chatgpt_tab_desktop(settings) else "Codex · No account")
        else:
            _num, email, _active, usage, last_good, alias, org, _disabled, fetched_at = active
            api_key = (snapshot.get("kinds") or {}).get(str(_num)) == "api_key" or usage == USAGE_API_KEY
            shared = {
                "active_usage": usage, "active_last_good": last_good,
                "active_fetched_at": fetched_at,
            }
            name = format_title(
                email, None, replace(settings, title_pct="off", title_scoped=False),
                alias=alias, org_name=org,
            )
            quota = "" if api_key else format_title(
                email, title_usage(shared),
                replace(settings, show_account_name=False, title_scoped=False),
                now=title_clock(shared, now), label_windows=True,
            )
            parts = ["ChatGPT (unverified)" if desktop else "Codex"]
            if name:
                parts.append(name)
            if quota:
                parts.append(f"Codex {quota}" if desktop else quota)
            titles.append(" · ".join(parts))
    return "  |  ".join(titles)


def should_confirm_switch(enabled: bool, *, is_active: bool) -> bool:
    """A click on the already-active card is a no-op and needs no dialog."""
    return bool(enabled) and not is_active


def switch_confirm_copy(
    dest_name: str, *, live_name: str | None, app: str = "Claude Code"
) -> tuple[str, str]:
    """Title and body for the dialog shown before a card click switches."""
    title = f"Switch to {dest_name}?"
    if live_name:
        body = f"{app} is signed in as {live_name}. Switch it to {dest_name}?"
    else:
        body = f"Sign {app} in as {dest_name}?"
    return title, body


STRATEGY_CONFIRM_TITLES = {
    None: "Rotate to the next account?",
    "best": "Switch to the account with the most headroom?",
    "next-available": "Switch to the next available account?",
}


def strategy_confirm_copy(
    strategy: str | None, *, live_name: str | None, app: str = "Claude Code"
) -> tuple[str, str]:
    """Dialog for Rotate / Best / Next available, whose destination is only
    known after the switch runs."""
    title = STRATEGY_CONFIRM_TITLES.get(strategy, "Switch accounts?")
    body = f"{app} is signed in as {live_name}." if live_name else ""
    return title, body


_ROSTER_VOLATILE_KEYS = ("activeAccountNumber", "lastUpdated")


def _roster_digest(path) -> str | None:
    """The index file's content minus the keys every switch rewrites."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    stable = {k: v for k, v in data.items() if k not in _ROSTER_VOLATILE_KEYS}
    return json.dumps(stable, sort_keys=True)


def store_roster_changed(paths, seen: dict) -> bool:
    """True when a store index file's roster (slots, aliases, disabled flags)
    differs from the last call.

    ``seen`` maps path to ``(stamp, digest)`` and is updated in place, where
    stamp is (mtime_ns, size, inode): the writers replace the file
    atomically, so a rewrite inside one coarse timestamp tick still changes
    the inode. The first call only primes it, so startup does not
    trigger a refresh. The file is parsed only when its stamp moved. Switches
    rewrite the index too,
    but only its volatile keys, which the digest ignores: the active-slot
    watcher already covers those and the app refreshes itself after its own
    actions. A file appearing, vanishing, or turning unparseable counts as a
    change.
    """
    changed = False
    for path in paths:
        key = str(path)
        try:
            st = path.stat()
            stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            stamp = None
        previous = seen.get(key)
        if previous is not None and previous[0] == stamp:
            continue
        digest = _roster_digest(path) if stamp is not None else None
        if previous is not None and (
            previous[1] != digest or (previous[0] is None) != (stamp is None)
        ):
            changed = True
        seen[key] = (stamp, digest)
    return changed


def window_suffix(win: dict, *, stale: bool) -> str:
    """Right-hand note on a card row: the reset countdown when there is one,
    else "max" or "ahead" for a live measurement. The red 100% already says
    maxed, so the countdown wins."""
    suffix = win.get("countdown") or ""
    if suffix or stale:
        return suffix
    if win.get("maxed"):
        return "max"
    if win.get("ahead"):
        return "ahead"
    return ""


def alias_edit(text: str, current: str | None) -> tuple[str, str | None]:
    """Decide what a rename prompt's answer means: set, clear, or noop."""
    value = text.strip()
    if not value:
        return ("clear", None) if current else ("noop", None)
    if value == current:
        return ("noop", None)
    return ("set", value)


def trailing_header_frames(
    panel_width: float,
    pad: float,
    label_wh: tuple[float, float],
    control_wh: tuple[float, float],
    *,
    title_h: float = HEADER_TITLE_H,
    gap: float = HEADER_CONTROL_GAP,
    outset: float = 0.0,
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]]:
    """Pin a label+control pair to the top-right of the popover header.

    Sizes are ``(width, height)``. Returns ``(label_frame, control_frame)``
    as ``(x, y, w, h)`` in a flipped view (origin at the top-left). The
    control's trailing edge sits ``pad - outset`` from the panel's right edge,
    so a borderless icon's padding can reach into the margin while its glyph
    lines up with the content. Both are centered on the title row, even when
    taller than it, so they share a center line with the title.
    """
    lw, lh = label_wh
    cw, ch = control_wh
    x = panel_width - pad + outset - (lw + gap + cw)
    mid_y = pad + title_h / 2.0
    return (x, mid_y - lh / 2.0, lw, lh), (x + lw + gap, mid_y - ch / 2.0, cw, ch)


def trailing_row_frames(
    panel_width: float,
    pad: float,
    sizes: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    *,
    row_y: float,
    row_h: float,
    gap: float = HEADER_CONTROL_GAP,
) -> list[tuple[float, float, float, float]]:
    """Pack controls against the right edge of a row, in the given order.

    ``sizes`` runs left to right; the last control's trailing edge sits ``pad``
    from the panel's right edge and every control is vertically centered on
    the row. Returns ``(x, y, w, h)`` frames in a flipped view, in the same
    order as ``sizes``. The main-page footer uses this for Auto-switch and
    Add account so the leading Rotate / Best pair can keep fixed positions.
    """
    frames: list[tuple[float, float, float, float]] = []
    x = panel_width - pad
    for w, h in reversed(list(sizes)):
        x -= w
        frames.append((x, row_y + (row_h - h) / 2.0, w, h))
        x -= gap
    frames.reverse()
    return frames


def card_list_height(
    content_h: float, chrome_h: float, available_h: float | None
) -> tuple[float, bool]:
    """Height of the main page's account list, and whether it scrolls.

    ``chrome_h`` is everything else on the page (header, tabs, footer) and
    ``available_h`` the most the popover's content can take on its screen
    (None when the status item has no screen yet). The list shows in full
    while the page fits; past that it scrolls, keeping at least
    ``MIN_CARD_LIST_H`` so a short screen still shows a card.
    """
    if available_h is None or chrome_h + content_h <= available_h:
        return content_h, False
    height = max(MIN_CARD_LIST_H, available_h - chrome_h)
    if height >= content_h:
        return content_h, False
    return height, True


def kept_card_list_offset(
    offset: float | None, *, same_provider: bool, shown: bool
) -> float:
    """Where a rebuilt card list starts scrolled to.

    A rebuild of the open popover (a refresh, a switch, back from Settings)
    keeps the reader's place in the same tab's list; opening the popover or
    changing tabs starts at the top.
    """
    if offset is None or not same_provider or not shown:
        return 0.0
    return offset


CARD_MENU_RENAME = "rename"
CARD_MENU_TOGGLE_DISABLED = "toggle_disabled"
CARD_MENU_REMOVE = "remove"


def account_disabled(card: dict) -> bool:
    """The account's stored disabled flag, ignoring a tab-only ``disabled`` mark."""
    if "account_disabled" in card:
        return bool(card["account_disabled"])
    return bool(card.get("disabled"))


def card_menu_items(card: dict, provider: str, *, desktop: bool = True) -> list[tuple[str, str]]:
    """``(action, label)`` rows for an account card's ··· menu.

    These are the per-account management actions that used to live under
    More › Rename / Disable / Remove as submenus listing every account. The
    disable flag only ever holds a slot out of auto-rotation, so on the
    desktop-app tab the row says so instead of pretending to pause ChatGPT.
    """
    disabled = account_disabled(card)
    if provider == "chatgpt" and desktop:
        toggle = "Back in rotation" if disabled else "Hold out of rotation"
    else:
        toggle = "Enable" if disabled else "Disable"
    return [
        (CARD_MENU_RENAME, "Rename…"),
        (CARD_MENU_TOGGLE_DISABLED, toggle),
        (CARD_MENU_REMOVE, "Remove…"),
    ]


def card_title_suffix(card: dict, provider: str, *, desktop: bool = True) -> str:
    """Parenthetical after a disabled card's title; empty for an enabled one."""
    if not card.get("disabled"):
        return ""
    if card.get("api_key") and not (provider == "chatgpt" and not desktop):
        # Claude and the desktop-app tab: the key is usable from the CLI only.
        # The Codex tab *is* the CLI, so a disabled key there is just disabled.
        return "CLI only"
    if provider == "chatgpt" and desktop:
        return "out of rotation"
    return "disabled"


def card_badge_text(card: dict, provider: str, *, desktop: bool = True) -> str:
    """Trailing badge on an active or action-required card.

    ``shared`` on the desktop-app tab: the row is selected in the shared
    credential file, which does not prove the running ChatGPT session uses it.
    """
    if card.get("action_required"):
        if card.get("needs_restore") or card.get("needs_reconcile"):
            return "repair login"
        return "sign in needed"
    if card.get("active"):
        return "shared" if (provider == "chatgpt" and desktop) else "active"
    return ""


def settings_header_frames(
    pad: float,
    back_wh: tuple[float, float],
    title_wh: tuple[float, float],
    *,
    title_h: float = HEADER_TITLE_H,
    gap: float = SETTINGS_HEADER_GAP,
    cap_mid: float = HEADER_LABEL_CAP_MID,
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]]:
    """Back button + page title on the main header's center line.

    Returns ``(back_frame, title_frame)`` as ``(x, y, w, h)`` in a flipped
    view. The button and the title's capitals share the row's center, the
    same line the main page's "OpenSwap" title sits on, so switching pages
    does not shift the header.
    """
    bw, bh = back_wh
    tw, th = title_wh
    mid = pad + title_h / 2.0
    return (pad, mid - bh / 2.0, bw, bh), (pad + bw + gap, mid - cap_mid, tw, th)


def format_usage_log(email: str, usage: dict | str | None) -> str | None:
    """A log line of an account's session (5h) and weekly (7d) limits.

    Uses each window's absolute reset ``clock`` rather than a live countdown,
    since log lines are already timestamped. Returns ``None`` when no numeric
    window is available (sentinels, ``None``, or spend-only) so callers can skip
    logging nothing.
    """
    parts: list[str] = []
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        pct = _window_pct(usage, key)
        if pct is None:
            continue
        window = usage.get(key)  # a dict — _window_pct found a numeric pct in it
        clock = window.get("clock") if isinstance(window, dict) else None
        seg = f"{label} {pct:.0f}%"
        if clock:
            seg += f" (resets {clock})"
        parts.append(seg)
    if not parts:
        return None
    return f"usage {email}: " + " · ".join(parts)


def _usage_log_key(usage: dict | str | None) -> tuple[float | None, float | None]:
    """De-dupe key for usage logging: the (5h, 7d) percentages only.

    Reset clocks change every refresh; keying on the percentages means an idle
    account isn't re-logged every cycle.
    """
    return (_window_pct(usage, "five_hour"), _window_pct(usage, "seven_day"))


_SWITCH_LOG_RE = re.compile(r"Switched from account (\d+) to (\d+)")


def parse_switch_history(log_text: str, limit: int = SWITCH_HISTORY_LIMIT) -> list[str]:
    """Recent account switches from the log, most-recent first.

    Reads the ``Switched from account X to Y`` lines the switcher logs and pairs
    each with its timestamp (trimmed to the minute). Returns at most ``limit``
    entries like ``"3 → 1   2026-06-27 02:06"``. Any unparseable line is skipped.
    """
    out: list[str] = []
    for line in log_text.splitlines():
        m = _SWITCH_LOG_RE.search(line)
        if not m:
            continue
        stamp = line.split(" - ", 1)[0].strip()[:16]  # "YYYY-MM-DD HH:MM"
        out.append(f"{m.group(1)} → {m.group(2)}   {stamp}")
    return out[-limit:][::-1]


def _account_display_usage(entry) -> dict | str | None:
    """Menu-display usage for a ``UsageEntry``.

    A human-readable note for a sentinel state (token expired / API key /
    keychain unavailable), otherwise the last-good measurement dict, otherwise
    ``None``.
    """
    if entry.sentinel:
        return SENTINEL_NOTES.get(entry.sentinel, entry.sentinel)
    return entry.last_good


EMPTY_SNAPSHOT: dict = {
    "accounts": [],
    "active_email": None,
    "active_num": None,
    "active_usage": None,
    "active_last_good": None,
    "active_fetched_at": None,
    "active_alias": None,
    "active_org": None,
    "identities": {},
    "kinds": {},
    "credit_for": {},
    "codex_active_num": None,
}


def _adapt_snapshot(snap, codex_snap=None) -> dict:
    """Adapt an ``AccountsSnapshot`` to the menu bar's render dict.

    Shape: ``{"accounts": [(num, email, is_active, display_usage, last_good, alias, org_name, disabled, fetched_at), ...],
    "active_email": str | None, "active_num": str | None,
    "active_usage": dict | str | None, "active_last_good": dict | None,
    "active_fetched_at": float | None,
    "active_alias": str | None, "active_org": str | None,
    "identities": {num: (email, org_uuid)}, "kinds": {num: "oauth" | "api_key"},
    "credit_for": {num: parent_num | ""}}``. The snapshot itself is produced by
    ``SnapshotSource`` (the paced read path), so this is a pure transform — no
    fetching, no I/O. Per-account ``fetched_at`` is the underlying
    measurement's fetch time (pace marker, signed-out freeze, widget age).
    """
    accounts = []
    active_email = None
    active_num = None
    active_usage = None
    active_last_good = None
    active_fetched_at = None
    active_alias = None
    active_org = None
    identities: dict[str, tuple[str, str]] = {}
    kinds: dict[str, str] = {}
    credit_for: dict[str, str] = {}
    for acc in snap.accounts:
        display = _account_display_usage(acc.usage)
        org_name = getattr(acc, "org_name", "") or ""
        accounts.append(
            (
                acc.number, acc.email, acc.is_active, display, acc.usage.last_good,
                acc.alias, org_name, acc.disabled, acc.usage.fetched_at,
            )
        )
        identities[str(acc.number)] = (
            acc.email, getattr(acc, "org_uuid", "") or "",
        )
        kinds[str(acc.number)] = getattr(acc, "kind", "oauth")
        credit_for[str(acc.number)] = getattr(acc, "credit_for", "") or ""
        if acc.is_active:
            active_email, active_usage, active_alias = acc.email, display, acc.alias
            active_org = org_name
            active_num = str(acc.number)
            active_last_good = acc.usage.last_good
            active_fetched_at = acc.usage.fetched_at
    codex_active_num = None
    if codex_snap is not None:
        for acc in codex_snap.accounts:
            display = _account_display_usage(acc.usage)
            org_name = getattr(acc, "org_name", "") or ""
            num = f"codex:{acc.number}"
            accounts.append(
                (
                    num, acc.email, acc.is_active, display, acc.usage.last_good,
                    acc.alias, org_name, acc.disabled, acc.usage.fetched_at,
                )
            )
            identities[num] = (
                acc.email, getattr(acc, "org_uuid", "") or "",
            )
            kinds[num] = getattr(acc, "kind", "oauth")
            if acc.is_active:
                codex_active_num = str(acc.number)
    return {
        "accounts": accounts,
        "active_email": active_email,
        "active_num": active_num,
        "active_usage": active_usage,
        "active_last_good": active_last_good,
        "active_fetched_at": active_fetched_at,
        "active_alias": active_alias,
        "active_org": active_org,
        "identities": identities,
        "kinds": kinds,
        "credit_for": credit_for,
        "codex_active_num": codex_active_num,
    }


def title_usage(snapshot: dict) -> dict | str | None:
    """Usage dict for the extra title.

    A sentinel note on the active slot still has ``last_good``. Percentages
    should follow that instead of going blank.
    """
    usage = snapshot.get("active_usage")
    if isinstance(usage, dict):
        return usage
    last = snapshot.get("active_last_good")
    if isinstance(last, dict):
        return last
    return usage


def title_clock(snapshot: dict, now: float | None = None) -> float:
    """Clock ``format_title`` should use for last-good vs live measurements.

    Sentinel active slots still title from ``last_good``. Rolling those
    windows against wall-clock ``now`` zeros a weekly bar that we have not
    re-fetched, which looks like a fresh 0%. Freeze at ``active_fetched_at``.
    """
    if now is None:
        now = time.time()
    if isinstance(snapshot.get("active_usage"), str):
        fetched = snapshot.get("active_fetched_at")
        if isinstance(fetched, (int, float)):
            return float(fetched)
    return now


def should_notify_manual_switch(result: dict | None) -> bool:
    """Toast only when credentials actually moved, not on already-active."""
    return bool(result and result.get("switched"))


def should_dismiss_panel_after_switch(result: dict | None) -> bool:
    """Close the popover after a handled click; keep it open on error."""
    return result is not None


def live_slot_changed(snapshot: dict, live_num: str | int | None) -> bool:
    """True when the live slot differs from the snapshot, even if emails match."""
    snap = snapshot.get("active_num")
    snap_s = str(snap) if snap is not None else None
    live_s = str(live_num) if live_num is not None else None
    return snap_s != live_s


def codex_live_slot_changed(snapshot: dict, live_num: str | int | None) -> bool:
    """True when the live Codex slot differs from the snapshot."""
    snap = snapshot.get("codex_active_num")
    snap_s = str(snap) if snap is not None else None
    live_s = str(live_num) if live_num is not None else None
    return snap_s != live_s


def codex_restart_hint() -> str:
    return switch_codex_restart_hint(True)
