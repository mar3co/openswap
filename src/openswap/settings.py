"""Shared policy persisted at ``<backup_root>/settings.json``.

This is CLI + extra *policy* (``autoswitch.*``, CLI ``ui.theme``), not extra
display (``menubar_settings.json``) and not engine cooldown state
(``autoswitch_state.json``). Written atomically with the backup dir's
0600/0700 modes. v1 carries the ``autoswitch`` and ``ui`` sections; other
sections can be added additively. Unknown keys survive a round trip.

Reading is forgiving: a missing or corrupt file yields defaults with a logged
warning, never a crash, so a bad hand edit degrades to default behavior.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from openswap import pathid
from openswap.exceptions import ConfigError
from openswap.fsutil import replace_with_retry
from openswap.locking import FileLock

SETTINGS_SCHEMA_VERSION = 1
SETTINGS_FILENAME = "settings.json"

_logger = logging.getLogger("openswap")


@dataclass(frozen=True)
class AutoSwitchSettings:
    """Policy knobs for the auto-switch engine (``openswap auto``).

    ``threshold`` is binding-window utilization (max of the 5h/7d percentages):
    at or above it the engine looks for a better account. 90 rather than 95
    leaves margin for the macOS ~30s Keychain pickup tail and for heavy
    subagent turns burning past the mark before a swap lands. A proactive
    candidate must itself sit below the threshold (never land somewhere that
    re-triggers next tick) and beat the active account's utilization by at
    least ``hysteresis_pct``, so two accounts hovering at the line never
    ping-pong while a strictly better account is always taken.
    """

    threshold: float = 90.0
    interval_seconds: float = 60.0
    cooldown_seconds: float = 300.0
    hysteresis_pct: float = 10.0
    strategy: str = "best"  # "best" | "consume-first" (7-day reset) | "soonest-5h" (5-hour reset)
    include_api_key_accounts: bool = False
    unhealthy_ticks: int = 3
    # Comma-separated model display name(s) (e.g. "Fable" or "Fable,Opus"),
    # or "all" for every scoped window an account reports. Each named model's
    # per-model weekly limit is folded into the binding window, so the engine
    # switches off an account whose model quota is exhausted even while its
    # 5h/7d windows still have headroom. None = account-wide 5h/7d only
    # (default).
    model: str | None = None
    # Gate Codex AutoSwitchEngine construction and recheck before its auth commit.
    codex_enabled: bool = True


@dataclass(frozen=True)
class UiSettings:
    """Appearance preferences (``ui`` section). ``theme`` selects the CLI
    color theme; ``auto`` follows terminal-background detection."""

    theme: str = "auto"


@dataclass(frozen=True)
class WorkerWorkspace:
    """Locally approved mapping; never selected by remote task fields."""

    workspace_id: str
    output_root: Path
    readonly_roots: tuple[Path, ...] = ()
    # Owner-chosen display name reported to the control service with the ID
    # (readiness extension); None reports the folder's own name.
    label: str | None = None
    # A work folder: where the Claude or Codex session is launched and works.
    # None is a research workspace (the session works in its results folder
    # and may read ``readonly_roots``).
    work_root: Path | None = None
    # "worktree" (default): each task works in its own git worktree of the
    # repo; "direct": the session works in ``work_root`` itself. Set on this
    # Mac only, never by the control service.
    mode: str = "worktree"
    # ``work_root`` is a folder of git repos: each repo directly inside it is
    # offered as a work folder of its own (see ``cli.launchable_workspaces``).
    repos: bool = False

    @property
    def display_label(self) -> str:
        """The label the control service sees: the owner's, else the folder name, else the ID."""
        if self.label is not None:
            return self.label
        named = self.work_root if self.work_root is not None else self.output_root
        name = "".join(c for c in Path(named).name if unicodedata.category(c) != "Cc")
        return name[:MAX_ACCOUNT_LABEL] or self.workspace_id


@dataclass(frozen=True)
class AllowlistedAccount:
    """One account the owner approved for a per-job choice by the control service.

    ``account_ref`` is random (``secrets.token_hex(16)``), generated once when
    the account is first allowlisted and never derived from the provider
    account ID, email or token: it is the only reference the service sees.
    ``identity`` is the local ``codex:`` identity (the same form as the pin)
    and never leaves this Mac. ``label`` is owner-chosen display text.
    """

    account_ref: str
    identity: str
    label: str


@dataclass(frozen=True)
class WorkerSettings:
    """Explicit local-worker policy. Both controls default to fail-closed."""

    enabled: bool = False
    paused: bool = False
    pinned_account_ref: str | None = None
    control_service_url: str | None = None
    # The worker ID the configured URL was paired as; a re-pair changes it.
    control_service_worker_id: str | None = None
    # Display only: the workspace name and the owner's sign-in email that a
    # Connect pairing returned (None for a pasted code or an older pairing).
    control_service_workspace_label: str | None = None
    control_service_owner_label: str | None = None
    workspaces: tuple[WorkerWorkspace, ...] = ()
    # Accounts a control service may choose per job (the pin is the default
    # and is always one of them). Empty for settings written before the
    # allowlist existed: their pin migrates to a one-entry list on next write.
    account_allowlist: tuple[AllowlistedAccount, ...] = ()

    @property
    def default_account(self) -> AllowlistedAccount | None:
        return next(
            (entry for entry in self.account_allowlist if entry.identity == self.pinned_account_ref),
            None,
        )

    def allowlisted(self, account_ref: str) -> AllowlistedAccount | None:
        return next((entry for entry in self.account_allowlist if entry.account_ref == account_ref), None)


_SECTION_DEFAULT_SOURCES = {"autoswitch": AutoSwitchSettings, "ui": UiSettings}


@dataclass(frozen=True)
class SettingSpec:
    """Metadata for one user-tunable settings.json key.

    Single source of truth for bounds/choices: both the lenient clamp on load
    (`_clamped`) and the strict validation in `openswap config set`
    (`parse_setting_value`) read from here, so the two can't drift.
    """

    section: str  # top-level JSON section ("autoswitch", "ui")
    json_key: str  # camelCase key inside the section
    field: str  # snake_case AutoSwitchSettings field
    kind: str  # "float" | "int" | "bool" | "choice"
    lo: float | None = None
    hi: float | None = None
    choices: tuple[str, ...] = ()
    help: str = ""

    @property
    def dotted(self) -> str:
        return f"{self.section}.{self.json_key}"

    @property
    def default(self):
        return getattr(_SECTION_DEFAULT_SOURCES[self.section](), self.field)


# settings.json uses camelCase (matching the repo's other JSON artifacts);
# dataclass fields stay snake_case.
SETTING_SPECS: dict[str, SettingSpec] = {
    spec.dotted: spec
    for spec in (
        SettingSpec(
            "autoswitch", "threshold", "threshold", "float", 50.0, 99.9,
            help="Switch when the binding 5h/7d window reaches this pct",
        ),
        SettingSpec(
            "autoswitch", "intervalSeconds", "interval_seconds", "float", 15.0, 3600.0,
            help="Poll interval for the openswap auto loop, in seconds",
        ),
        SettingSpec(
            "autoswitch", "cooldownSeconds", "cooldown_seconds", "float", 0.0, 86400.0,
            help="Minimum seconds between proactive, consume-first, and credit-return switches",
        ),
        SettingSpec(
            "autoswitch", "hysteresisPct", "hysteresis_pct", "float", 0.0, 50.0,
            help="A target must beat the active account by this many pct",
        ),
        SettingSpec(
            "autoswitch", "strategy", "strategy", "choice",
            choices=("best", "consume-first", "soonest-5h"),
            help=(
                "How auto-switch picks the target: best (most quota left), "
                "consume-first (burn weekly first: soonest 7-day reset), "
                "soonest-5h (burn 5-hour first: soonest 5-hour session reset)"
            ),
        ),
        SettingSpec(
            "autoswitch", "includeApiKeyAccounts", "include_api_key_accounts", "bool",
            help=(
                "Allow rotating onto API-key accounts that are not linked to a "
                "subscription account (bill per token); keys added with "
                "'add-token --for' are always eligible as a last resort"
            ),
        ),
        SettingSpec(
            "autoswitch", "unhealthyTicks", "unhealthy_ticks", "int", 1, 100,
            help="Consecutive failed polls before an account is unhealthy",
        ),
        SettingSpec(
            "autoswitch", "model", "model", "string",
            help="Also switch on these models' weekly limits (e.g. Fable, Fable,Opus, or all)",
        ),
        SettingSpec(
            "autoswitch", "codexEnabled", "codex_enabled", "bool",
            help="Rotate Codex CLI accounts alongside Claude",
        ),
        SettingSpec(
            "ui", "theme", "theme", "choice", choices=("dark", "light", "auto"),
            help="Color theme; auto follows the terminal background",
        ),
    )
}

_AUTOSWITCH_KEYS: dict[str, str] = {
    spec.field: spec.json_key
    for spec in SETTING_SPECS.values()
    if spec.section == "autoswitch"
}


def settings_path(backup_root: Path) -> Path:
    return backup_root / SETTINGS_FILENAME


def _settings_write_lock(backup_root: Path) -> FileLock:
    return FileLock(backup_root / ".settings.lock")


def parse_model_names(value: str | None) -> tuple[str, ...]:
    """Split a comma-separated model list, trimmed and case-insensitively
    deduped (first spelling wins). Shared by the auto engine and the manual
    switch strategies so both read ``autoswitch.model`` identically."""
    if not value:
        return ()
    seen: dict[str, str] = {}
    for part in value.split(","):
        name = part.strip()
        if name and name.lower() not in seen:
            seen[name.lower()] = name
    return tuple(seen.values())


def _clamped(settings: AutoSwitchSettings) -> AutoSwitchSettings:
    """Clamp values into the SETTING_SPECS ranges; bad types → the default."""

    def num(value, default: float, lo: float, hi: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        return float(min(max(value, lo), hi))

    kwargs = {}
    for spec in SETTING_SPECS.values():
        if spec.section != "autoswitch":
            continue
        value = getattr(settings, spec.field)
        if spec.kind in ("float", "int"):
            clamped = num(value, spec.default, spec.lo, spec.hi)
            kwargs[spec.field] = int(clamped) if spec.kind == "int" else clamped
        elif spec.kind == "bool":
            kwargs[spec.field] = bool(value)
        elif spec.kind == "string":
            # A non-empty string keeps as-is; anything else reverts to default
            # (None) so a null/garbage settings.json value disables the filter.
            kwargs[spec.field] = value if isinstance(value, str) and value else spec.default
        else:  # choice
            if value not in spec.choices:
                _logger.warning(
                    "settings.json: unsupported %s %r; using %r",
                    spec.dotted, value, spec.default,
                )
                value = spec.default
            kwargs[spec.field] = value
    return AutoSwitchSettings(**kwargs)


def _read_raw(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        _logger.warning("Could not read %s (%s); using defaults", path, e)
        return {}
    if not isinstance(raw, dict):
        _logger.warning("%s is not a JSON object; using defaults", path)
        return {}
    return raw


def _autoswitch_from_raw(raw: dict) -> AutoSwitchSettings:
    """Parse the autoswitch section of an already-read settings.json object."""
    section = raw.get("autoswitch")
    if not isinstance(section, dict):
        return AutoSwitchSettings()
    kwargs = {}
    for field, json_key in _AUTOSWITCH_KEYS.items():
        if json_key in section:
            kwargs[field] = section[json_key]
    try:
        settings = AutoSwitchSettings(**kwargs)
    except TypeError:
        settings = AutoSwitchSettings()
    return _clamped(settings)


def _ui_from_raw(raw: dict) -> UiSettings:
    """Parse the ui section of an already-read settings.json object."""
    section = raw.get("ui")
    default = UiSettings()
    if not isinstance(section, dict):
        return default
    theme = section.get("theme", default.theme)
    if theme not in SETTING_SPECS["ui.theme"].choices:
        _logger.warning(
            "settings.json: unsupported ui.theme %r; using %r",
            theme, default.theme,
        )
        return default
    return UiSettings(theme=theme)


def load_settings(backup_root: Path) -> AutoSwitchSettings:
    """Load the autoswitch section; missing/corrupt file or fields → defaults."""
    return _autoswitch_from_raw(_read_raw(settings_path(backup_root)))


def load_ui_settings(backup_root: Path) -> UiSettings:
    """Load the ui section; missing/corrupt file or unknown theme → default."""
    return _ui_from_raw(_read_raw(settings_path(backup_root)))


_WORKSPACE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
WORK_MODES = ("worktree", "direct")
_PINNED_ACCOUNT_RE = re.compile(r"^(?:codex|claude):[0-9a-f]{64}$")
_ALLOWLIST_REF_RE = re.compile(r"^[0-9a-f]{32}$")
MAX_ACCOUNT_ALLOWLIST = 20
MAX_ACCOUNT_LABEL = 100


class AccountAllowlistFullError(ValueError):
    """Adding one more account would exceed MAX_ACCOUNT_ALLOWLIST."""


def valid_account_label(label: object) -> bool:
    """1-100 characters with no control characters (stricter than the wire's below-U+0020 rule)."""
    return (
        isinstance(label, str) and 1 <= len(label) <= MAX_ACCOUNT_LABEL
        and not any(unicodedata.category(c) == "Cc" for c in label)
    )


def new_allowlist_ref() -> str:
    """A fresh opaque reference: random, never derived from the account."""
    return secrets.token_hex(16)


# Marks a worker section with no ``accountAllowlist`` key at all (settings
# written before the allowlist existed), as distinct from an explicit JSON null.
_ALLOWLIST_ABSENT = object()


def _raw_allowlist(section: dict) -> object:
    return section.get("accountAllowlist", _ALLOWLIST_ABSENT)


def _allowlist_from_raw(value: object, pinned: str | None) -> tuple[AllowlistedAccount, ...]:
    """Parse ``accountAllowlist``; ``ValueError`` when anything is off.

    Only a missing key is the legacy exemption; an explicit null is malformed.
    """
    if value is _ALLOWLIST_ABSENT:
        return ()
    if not isinstance(value, list) or len(value) > MAX_ACCOUNT_ALLOWLIST:
        raise ValueError
    entries: list[AllowlistedAccount] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"accountRef", "identity", "label"}:
            raise ValueError
        ref, identity, label = item["accountRef"], item["identity"], item["label"]
        if (not isinstance(ref, str) or not _ALLOWLIST_REF_RE.fullmatch(ref)
                or not isinstance(identity, str) or not _PINNED_ACCOUNT_RE.fullmatch(identity)
                or not valid_account_label(label)):
            raise ValueError
        entries.append(AllowlistedAccount(ref, identity, label))
    if (len({entry.account_ref for entry in entries}) != len(entries)
            or len({entry.identity for entry in entries}) != len(entries)):
        raise ValueError
    # The pinned default is always allowlisted, an explicitly empty list
    # included; only settings written before the allowlist existed (no key at
    # all, handled above) are exempt, and they migrate on write.
    if pinned is not None and pinned not in {entry.identity for entry in entries}:
        raise ValueError
    return tuple(entries)


def _encode_allowlist(entries) -> list[dict[str, str]]:
    return [
        {"accountRef": entry.account_ref, "identity": entry.identity, "label": entry.label}
        for entry in entries
    ]


def _default_label(backup_root: Path, identity: str) -> str:
    try:
        from openswap.worker.accounts import default_account_label
        return default_account_label(backup_root, identity)
    except Exception:
        return "Codex account"


def _migrate_account_allowlist(section: dict, backup_root: Path) -> None:
    """Give a pin written before the allowlist existed its one-entry allowlist.

    Runs inside every worker-section write. Only the legacy shape (a valid pin
    and no ``accountAllowlist`` key) changes; the entry gets a fresh random
    reference and the default label (slot alias or "Codex account N").
    """
    pinned = section.get("pinnedAccountRef")
    if ("accountAllowlist" in section or not isinstance(pinned, str)
            or not _PINNED_ACCOUNT_RE.fullmatch(pinned)):
        return
    section["accountAllowlist"] = _encode_allowlist(
        (AllowlistedAccount(new_allowlist_ref(), pinned, _default_label(backup_root, pinned)),)
    )


def _pairing_label(section: dict, key: str, control_url: str | None) -> str | None:
    """A saved pairing label, or None: being display only, a bad one never disables the worker."""
    value = section.get(key)
    if (control_url is None or not isinstance(value, str) or not value or len(value) > 200
            or any(unicodedata.category(c).startswith("C") for c in value)):
        return None
    return value


def _default_worker_workspace(backup_root: Path) -> WorkerWorkspace:
    return WorkerWorkspace(
        workspace_id="research",
        output_root=pathid.canonical(Path(backup_root) / "worker" / "research"),
    )


def _worker_from_raw(raw: dict, backup_root: Path) -> WorkerSettings:
    section = raw.get("worker")
    if not isinstance(section, dict):
        return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    enabled = section.get("enabled", False)
    paused = section.get("paused", False)
    if type(enabled) is not bool or type(paused) is not bool:
        _logger.warning("settings.json worker policy is invalid; disabling the worker")
        return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    pinned = section.get("pinnedAccountRef")
    if pinned is not None and (not isinstance(pinned, str) or not _PINNED_ACCOUNT_RE.fullmatch(pinned)):
        _logger.warning("settings.json worker account reference is invalid; disabling the worker")
        return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    control_url = section.get("controlServiceUrl")
    if control_url is not None:
        from openswap.worker.protocol import ProtocolError, validate_url
        try:
            control_url = validate_url(control_url)
        except ProtocolError:
            _logger.warning("settings.json worker control service URL is invalid; disabling the worker")
            return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    control_worker = section.get("controlServiceWorkerId")
    if control_worker is not None and (
            control_url is None or not isinstance(control_worker, str) or not control_worker
            or len(control_worker) > 200 or any(ord(c) < 32 for c in control_worker)):
        _logger.warning("settings.json worker control service identity is invalid; disabling the worker")
        return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    raw_workspaces = section.get("workspaces")
    workspaces: list[WorkerWorkspace] = []
    if raw_workspaces is None:
        workspaces = [_default_worker_workspace(backup_root)]
    elif isinstance(raw_workspaces, dict) and len(raw_workspaces) <= 16:
        try:
            for workspace_id, config in raw_workspaces.items():
                if not isinstance(workspace_id, str) or not _WORKSPACE_ID_RE.fullmatch(workspace_id):
                    raise ValueError
                if not isinstance(config, dict):
                    raise ValueError
                root_text = config.get("outputRoot")
                readonly_text = config.get("readonlyRoots", [])
                label = config.get("label")
                if label is not None and not valid_account_label(label):
                    raise ValueError
                work_text = config.get("workRoot")
                mode = config.get("mode", "worktree")
                repos = config.get("repos", False)
                if (mode not in WORK_MODES or not isinstance(repos, bool)
                        or (work_text is not None and (not isinstance(work_text, str) or len(work_text) > 2048
                                                       or not Path(work_text).is_absolute()))
                        or (work_text is None and (repos or "mode" in config))):
                    raise ValueError
                if (not isinstance(root_text, str) or len(root_text) > 2048
                        or not Path(root_text).is_absolute()
                        or not isinstance(readonly_text, list) or len(readonly_text) > 16
                        or any(not isinstance(item, str) or len(item) > 2048
                               or not Path(item).is_absolute() for item in readonly_text)):
                    raise ValueError
                # On-disk spelling: a case variant on a case-insensitive
                # volume is the same folder, and is compared as one.
                output = pathid.canonical(root_text)
                readonly = tuple(pathid.canonical(item) for item in readonly_text)
                if any(pathid.overlap(output, root) for root in readonly):
                    raise ValueError
                work = pathid.canonical(work_text) if work_text is not None else None
                if work is not None and pathid.overlap(output, work):
                    raise ValueError
                workspaces.append(WorkerWorkspace(workspace_id, output, readonly, label, work, mode, repos))
        except (TypeError, ValueError, OSError):
            _logger.warning("settings.json worker workspace registry is invalid; disabling the worker")
            return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    else:
        _logger.warning("settings.json worker workspace registry is invalid; disabling the worker")
        return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    if not workspaces:
        _logger.warning("settings.json worker workspace registry is empty; disabling the worker")
        return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    try:
        allowlist = _allowlist_from_raw(_raw_allowlist(section), pinned)
    except (TypeError, ValueError):
        _logger.warning("settings.json worker account allowlist is invalid; disabling the worker")
        return WorkerSettings(workspaces=(_default_worker_workspace(backup_root),))
    return WorkerSettings(
        enabled=enabled,
        paused=paused,
        pinned_account_ref=pinned,
        control_service_url=control_url,
        control_service_worker_id=control_worker,
        control_service_workspace_label=_pairing_label(section, "controlServiceWorkspaceLabel", control_url),
        control_service_owner_label=_pairing_label(section, "controlServiceOwnerLabel", control_url),
        workspaces=tuple(workspaces),
        account_allowlist=allowlist,
    )


@dataclass(frozen=True)
class LiveExecutionSettings:
    """The owner's explicit opt-in to run real provider jobs (default off).

    Bound to the passing live-check evidence it was enabled from (its
    SHA-256) and to the pinned Codex binary that evidence measured, so a
    different binary is never run under an old opt-in. Read leniently: any
    malformed value reads as disabled and leaves the rest of the worker
    policy alone.
    """

    enabled: bool = False
    evidence_sha256: str | None = None
    # The SHA-256 of the provider binary the evidence measured (Codex or
    # Claude Code, by which opt-in this is).
    codex_sha256: str | None = None
    enabled_at: str | None = None
    # The accounts a passing live check ran on with this binary; a job on any
    # other account is refused (its sign-in and refresh were never measured).
    accounts: tuple[str, ...] = ()
    # The Mac and install the passing check ran on (see live.host_binding):
    # a restored or copied opt-in never applies anywhere else.
    host_binding: str | None = None
    # Which job permission behavior the check measured (LIVE_POLICY_VERSION).
    # An opt-in stored before the key existed reads as 1 (OpenSwap's fixed
    # tool list): it no longer applies once jobs follow the account's own
    # permission settings.
    policy_version: int = 2
    # Whether a passing check on this binary also passed the session gate, so
    # this Mac may host assistant-steered sessions (Claude Code only).
    sessions: bool = False

    @property
    def binary_sha256(self) -> str | None:
        return self.codex_sha256


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
# What job permission behavior a live check measures (see openswap.worker.live).
LIVE_POLICY_VERSION = LiveExecutionSettings.policy_version
# One opt-in per provider; Codex keeps the original key.
_LIVE_KEYS = {"codex": "liveExecution", "claude": "liveExecutionClaude"}
_LIVE_ACCOUNT_RE = re.compile(r"^(?:codex|claude):[0-9a-f]{64}$")


def _live_key(provider: str) -> str:
    if provider not in _LIVE_KEYS:
        raise ValueError("unknown provider")
    return _LIVE_KEYS[provider]


def _live_from_raw(raw: dict, provider: str = "codex") -> LiveExecutionSettings:
    section = raw.get("worker")
    live = section.get(_live_key(provider)) if isinstance(section, dict) else None
    if not isinstance(live, dict) or live.get("enabled") is not True:
        return LiveExecutionSettings()
    evidence = live.get("evidenceSha256")
    codex = live.get("codexSha256")
    enabled_at = live.get("enabledAt")
    accounts = live.get("accounts", [])
    host = live.get("hostBinding")
    policy = live.get("policyVersion", 1)
    sessions = live.get("sessions", False)
    if (type(sessions) is not bool or not isinstance(host, str) or not _HEX64_RE.fullmatch(host)
            or type(policy) is not int or not 1 <= policy <= 1000
            or not isinstance(evidence, str) or not _HEX64_RE.fullmatch(evidence)
            or not isinstance(codex, str) or not _HEX64_RE.fullmatch(codex)
            or not isinstance(enabled_at, str) or len(enabled_at) > 64
            or not isinstance(accounts, list) or len(accounts) > 64
            or not all(isinstance(a, str) and _LIVE_ACCOUNT_RE.fullmatch(a) for a in accounts)):
        _logger.warning("settings.json live execution opt-in is invalid; live execution stays off")
        return LiveExecutionSettings()
    return LiveExecutionSettings(True, evidence, codex, enabled_at, tuple(dict.fromkeys(accounts)), host, policy,
                                 sessions)


def load_live_execution(backup_root: Path, provider: str = "codex") -> LiveExecutionSettings:
    """Read a provider's live-execution opt-in without creating files."""
    return _live_from_raw(_read_raw(settings_path(Path(backup_root))), provider)


def write_live_execution(
    backup_root: Path, value: LiveExecutionSettings, provider: str = "codex",
) -> LiveExecutionSettings:
    """Atomically set (or clear, with a disabled value) a provider's live-execution opt-in."""
    key = _live_key(provider)
    if not isinstance(value, LiveExecutionSettings):
        raise ValueError("live execution settings are required")
    path = settings_path(Path(backup_root))
    with _settings_write_lock(Path(backup_root)):
        raw = _read_raw_for_write(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("worker")
        if not isinstance(section, dict):
            section = {}
        if value.enabled:
            section[key] = {
                "enabled": True, "evidenceSha256": value.evidence_sha256,
                "codexSha256": value.codex_sha256, "enabledAt": value.enabled_at,
                "accounts": list(value.accounts), "hostBinding": value.host_binding,
                "policyVersion": value.policy_version, **({"sessions": True} if value.sessions else {}),
            }
        else:
            section.pop(key, None)
        raw["worker"] = section
        parsed = _live_from_raw(raw, provider)
        if parsed != (value if value.enabled else LiveExecutionSettings()):
            raise ValueError("live execution settings failed validation")
        atomic_write_json(path, raw)
        return parsed


# The per-Mac limit on what remote sessions may do (openswap.worker.permissions).
PERMISSION_OVERRIDES = ("follow", "no-shell", "read-only")
_OVERRIDE_KEY = "permissionOverride"


def _override_from_raw(raw: dict) -> str:
    section = raw.get("worker", {})
    if not isinstance(section, dict):
        _logger.warning("settings.json worker section is invalid; remote sessions run read-only")
        return "read-only"
    value = section.get(_OVERRIDE_KEY, "follow")
    if value not in PERMISSION_OVERRIDES:
        # Fail closed: an unreadable limit is the strictest one, never none.
        _logger.warning("settings.json worker permission limit is invalid; remote sessions run read-only")
        return "read-only"
    return value


def load_permission_override(backup_root: Path) -> str:
    """The per-Mac limit on remote sessions: ``follow`` (the default), ``no-shell`` or ``read-only``.

    Set only on this Mac (``openswap worker permissions``); the control
    service has no way to change it. Fails closed: only an absent settings
    file means the default; one that cannot be read or parsed reads as
    ``read-only`` (``_read_raw`` would turn it into defaults).
    """
    path = settings_path(Path(backup_root))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "follow"
    except (OSError, ValueError, UnicodeDecodeError) as error:
        _logger.warning("Could not read %s (%s); remote sessions run read-only", path, error)
        return "read-only"
    if not isinstance(raw, dict):
        _logger.warning("%s is not a JSON object; remote sessions run read-only", path)
        return "read-only"
    return _override_from_raw(raw)


def write_permission_override(backup_root: Path, value: str) -> str:
    if value not in PERMISSION_OVERRIDES:
        raise ValueError("unknown permission limit")
    path = settings_path(Path(backup_root))
    with _settings_write_lock(Path(backup_root)):
        raw = _read_raw_for_write(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("worker")
        if not isinstance(section, dict):
            section = {}
        if value == "follow":
            section.pop(_OVERRIDE_KEY, None)
        else:
            section[_OVERRIDE_KEY] = value
        raw["worker"] = section
        atomic_write_json(path, raw)
        return _override_from_raw(raw)


# Submission origins this Mac refuses (openswap.worker.models.REFUSABLE_ORIGINS):
# the four wire kinds plus "unspecified" for a remote job without an origin.
_REFUSED_ORIGINS_KEY = "refusedOrigins"


def _refusable_origins() -> tuple[str, ...]:
    from openswap.worker.models import REFUSABLE_ORIGINS

    return REFUSABLE_ORIGINS


def _refused_origins_from_raw(raw: dict) -> tuple[str, ...]:
    kinds = _refusable_origins()
    section = raw.get("worker", {})
    if not isinstance(section, dict):
        _logger.warning("settings.json worker section is invalid; every task origin is refused")
        return kinds
    value = section.get(_REFUSED_ORIGINS_KEY, [])
    if (not isinstance(value, list) or not all(isinstance(item, str) and item in kinds for item in value)
            or len(set(value)) != len(value)):
        # Fail closed: an unreadable refusal list refuses every origin, never none.
        _logger.warning("settings.json worker.refusedOrigins is invalid; every task origin is refused")
        return kinds
    return tuple(kind for kind in kinds if kind in value)


def load_refused_origins(backup_root: Path) -> tuple[str, ...]:
    """The submission origins this Mac refuses, in canonical order (default: none).

    Set only on this Mac (``openswap worker origins``); the control service has
    no way to change it. Fails closed: only an absent settings file means the
    default; one that cannot be read or parsed refuses every origin.
    """
    path = settings_path(Path(backup_root))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    except (OSError, ValueError, UnicodeDecodeError) as error:
        _logger.warning("Could not read %s (%s); every task origin is refused", path, error)
        return _refusable_origins()
    if not isinstance(raw, dict):
        _logger.warning("%s is not a JSON object; every task origin is refused", path)
        return _refusable_origins()
    return _refused_origins_from_raw(raw)


def write_refused_origins(backup_root: Path, kinds) -> tuple[str, ...]:
    """Replace the refused origins; an empty list removes the key (the default)."""
    allowed = _refusable_origins()
    kinds = tuple(kinds)
    if not all(isinstance(kind, str) and kind in allowed for kind in kinds):
        raise ValueError("unknown task origin")
    canonical = [kind for kind in allowed if kind in kinds]
    path = settings_path(Path(backup_root))
    with _settings_write_lock(Path(backup_root)):
        raw = _read_raw_for_write(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("worker")
        if not isinstance(section, dict):
            section = {}
        if canonical:
            section[_REFUSED_ORIGINS_KEY] = canonical
        else:
            section.pop(_REFUSED_ORIGINS_KEY, None)
        raw["worker"] = section
        atomic_write_json(path, raw)
        return _refused_origins_from_raw(raw)


# Waking the owner's Claude chats for OpenTag (``openswap.worker.chat_wakes``), set on this Mac only.
_WAKE_CHATS_KEY = "wakeClaudeChats"


def load_wake_chats(backup_root: Path) -> bool:
    """Whether this Mac wakes the owner's Claude chats: off by default, and when it can't be read."""
    path = settings_path(Path(backup_root))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    section = raw.get("worker") if isinstance(raw, dict) else None
    return isinstance(section, dict) and section.get(_WAKE_CHATS_KEY) is True


def write_wake_chats(backup_root: Path, enabled: bool) -> bool:
    """Turn it on or off, keeping every other setting."""
    if type(enabled) is not bool:
        raise ValueError("the switch is a boolean")
    path = settings_path(Path(backup_root))
    with _settings_write_lock(Path(backup_root)):
        raw = _read_raw_for_write(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("worker")
        if not isinstance(section, dict):
            section = {}
        if enabled:
            section[_WAKE_CHATS_KEY] = True
        else:
            section.pop(_WAKE_CHATS_KEY, None)
        raw["worker"] = section
        atomic_write_json(path, raw)
    return enabled


# Session attention (plan 025), set on this Mac only: whether this Mac tells the
# control service when a session needs the owner, and whether it sends details.
_ATTENTION_KEY = "attention"


@dataclass(frozen=True)
class AttentionSettings:
    notices: bool = False
    details: bool = True
    # "Allow replies from my phone and watch": set on this Mac only, never from the web.
    replies: bool = False
    # "Only when I'm away from this Mac": prompts wait for a minute without keyboard or mouse input,
    # and a turn that finishes while the owner is at the Mac is not sent.
    away: bool = True
    # False when the settings could not be read: every switch then reads off,
    # which must not be taken for the owner turning notices off.
    readable: bool = True
    # "Replies from assistants": set on this Mac only, apart from ``replies``.
    assistant_replies: bool = False
    # "Replies from Slack": set on this Mac only. Only a session started from Slack takes them,
    # so it sets up none of the reply paths below.
    slack_replies: bool = False

    @property
    def any_replies(self) -> bool:
        """Either switch sets up the reply paths; each reply still needs its own source's."""
        return self.replies or self.assistant_replies


_ATTENTION_SWITCHES = ("notices", "details", "replies", "away", "assistantReplies", "slackReplies")


def _attention_from_raw(raw: dict, *, strict: bool = False) -> AttentionSettings:
    section = raw.get("worker", {})
    value = section.get(_ATTENTION_KEY, {}) if isinstance(section, dict) else None
    if value == {}:
        return AttentionSettings()
    # A key a newer build wrote is ignored; a known one of the wrong type is not.
    if not isinstance(value, dict) or not all(type(value.get(k, False)) is bool for k in _ATTENTION_SWITCHES):
        if strict:
            raise ConfigError("settings.json worker.attention is invalid")
        # Fail closed: an unreadable setting sends nothing and accepts nothing.
        _logger.warning("settings.json worker.attention is invalid; session notices are off")
        return AttentionSettings(notices=False, details=False, replies=False, away=False, readable=False)
    defaults = AttentionSettings()
    return AttentionSettings(value.get("notices", defaults.notices), value.get("details", defaults.details),
                             value.get("replies", defaults.replies), value.get("away", defaults.away),
                             assistant_replies=value.get("assistantReplies", defaults.assistant_replies),
                             slack_replies=value.get("slackReplies", defaults.slack_replies))


def load_attention_settings(backup_root: Path, *, strict: bool = False) -> AttentionSettings:
    """Whether this Mac reports sessions that need the owner, and with details.

    Off by default; set only on this Mac. Fails closed: a settings file that
    cannot be read or parsed turns notices and details off. ``strict`` raises
    ConfigError instead, for a caller that must not read "unreadable" as "off".
    """
    path = settings_path(Path(backup_root))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return AttentionSettings()
    except (OSError, ValueError, UnicodeDecodeError) as error:
        if strict:
            raise ConfigError(f"could not read {path}: {error}") from error
        _logger.warning("Could not read %s (%s); session notices are off", path, error)
        return AttentionSettings(notices=False, details=False, replies=False, away=False, readable=False)
    return _attention_from_raw(raw, strict=strict)


def write_attention_settings(backup_root: Path, *, notices: bool | None = None, details: bool | None = None,
                             replies: bool | None = None, away: bool | None = None,
                             assistant_replies: bool | None = None,
                             slack_replies: bool | None = None) -> AttentionSettings:
    """Change attention switches, keeping every other setting."""
    if any(value is not None and type(value) is not bool
           for value in (notices, details, replies, away, assistant_replies, slack_replies)):
        raise ValueError("attention switches are booleans")
    path = settings_path(Path(backup_root))
    with _settings_write_lock(Path(backup_root)):
        raw = _read_raw_for_write(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("worker")
        if not isinstance(section, dict):
            section = {}
        current = _attention_from_raw(raw)
        previous = section.get(_ATTENTION_KEY)
        # Keys a newer build wrote stay as they are.
        updated = {k: v for k, v in previous.items() if k not in _ATTENTION_SWITCHES} if isinstance(
            previous, dict) and current.readable else {}
        updated["notices"] = current.notices if notices is None else notices
        updated["details"] = current.details if details is None else details
        replies = current.replies if replies is None else replies
        if replies or (isinstance(previous, dict) and "replies" in previous):
            # Written only once used: an older OpenSwap reads the section with it as invalid.
            updated["replies"] = replies
        assistant_replies = current.assistant_replies if assistant_replies is None else assistant_replies
        if assistant_replies or (isinstance(previous, dict) and "assistantReplies" in previous):
            updated["assistantReplies"] = assistant_replies
        slack_replies = current.slack_replies if slack_replies is None else slack_replies
        if slack_replies or (isinstance(previous, dict) and "slackReplies" in previous):
            updated["slackReplies"] = slack_replies
        if away is None:
            # An unreadable section reads every switch off; this one then starts over at its default.
            away = current.away if current.readable else AttentionSettings.away
        if not away or (isinstance(previous, dict) and "away" in previous):
            updated["away"] = away
        section[_ATTENTION_KEY] = updated
        raw["worker"] = section
        atomic_write_json(path, raw)
        return _attention_from_raw(raw)


def load_worker_settings(backup_root: Path) -> WorkerSettings:
    """Read default-off worker policy without creating directories or files."""
    return _worker_from_raw(_read_raw(settings_path(backup_root)), Path(backup_root))


def update_worker_settings(
    backup_root: Path,
    *,
    enabled: bool | None = None,
    paused: bool | None = None,
) -> WorkerSettings:
    """Atomically update explicit worker policy while preserving other settings."""
    if enabled is not None and type(enabled) is not bool:
        raise ValueError("enabled must be a bool or None")
    if paused is not None and type(paused) is not bool:
        raise ValueError("paused must be a bool or None")
    path = settings_path(backup_root)
    with _settings_write_lock(backup_root):
        raw = _read_raw_for_write(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("worker")
        if not isinstance(section, dict):
            section = {}
        current = _worker_from_raw(raw, Path(backup_root))
        if not isinstance(section.get("workspaces"), dict):
            section["workspaces"] = {
                workspace.workspace_id: _encode_workspace_config(
                    workspace.output_root, workspace.readonly_roots, workspace.label,
                )
                for workspace in current.workspaces
            }
        section.setdefault("pinnedAccountRef", current.pinned_account_ref)
        section["enabled"] = current.enabled if enabled is None else enabled
        section["paused"] = current.paused if paused is None else paused
        _migrate_account_allowlist(section, Path(backup_root))
        raw["worker"] = section
        atomic_write_json(path, raw)
        return _worker_from_raw(raw, Path(backup_root))


def _encode_worker_workspaces(workspaces: tuple[WorkerWorkspace, ...]) -> dict[str, dict[str, object]]:
    """Validate an approved workspace registry and return its settings encoding."""
    if not isinstance(workspaces, tuple) or not 1 <= len(workspaces) <= 16:
        raise ValueError("one to sixteen approved workspaces are required")
    ids: set[str] = set()
    encoded: dict[str, dict[str, object]] = {}
    for workspace in workspaces:
        if (not isinstance(workspace, WorkerWorkspace)
                or not isinstance(workspace.workspace_id, str)
                or not _WORKSPACE_ID_RE.fullmatch(workspace.workspace_id)
                or workspace.workspace_id in ids):
            raise ValueError("workspace identifiers must be unique bounded names")
        ids.add(workspace.workspace_id)
        output = Path(workspace.output_root)
        readonly = tuple(Path(path) for path in workspace.readonly_roots)
        if not output.is_absolute() or len(str(output)) > 2048:
            raise ValueError("workspace output root must be an absolute local path")
        if len(readonly) > 16 or any(not path.is_absolute() or len(str(path)) > 2048 for path in readonly):
            raise ValueError("read-only roots must be bounded absolute paths")
        resolved_output = pathid.canonical(output)
        resolved_readonly = tuple(pathid.canonical(path) for path in readonly)
        if any(pathid.overlap(resolved_output, path) for path in resolved_readonly):
            raise ValueError("writable output and read-only roots must be disjoint")
        if workspace.label is not None and not valid_account_label(workspace.label):
            raise ValueError("workspace labels are 1-100 characters with no control characters")
        work = None
        if workspace.work_root is not None:
            work = Path(workspace.work_root)
            if not work.is_absolute() or len(str(work)) > 2048:
                raise ValueError("a work folder must be an absolute local path")
            work = pathid.canonical(work)
            if pathid.overlap(resolved_output, work):
                raise ValueError("the results folder and the work folder must be disjoint")
        if workspace.mode not in WORK_MODES or not isinstance(workspace.repos, bool):
            raise ValueError("a work folder's mode is worktree or direct")
        if work is None and (workspace.repos or workspace.mode != "worktree"):
            raise ValueError("only a work folder has a mode")
        encoded[workspace.workspace_id] = _encode_workspace_config(
            resolved_output, resolved_readonly, workspace.label, work, workspace.mode, workspace.repos,
        )
    return encoded


def _encode_workspace_config(output_root, readonly_roots, label: str | None, work_root=None,
                             mode: str = "worktree", repos: bool = False) -> dict[str, object]:
    config: dict[str, object] = {
        "outputRoot": str(output_root),
        "readonlyRoots": [str(path) for path in readonly_roots],
    }
    if label is not None:
        # Older releases ignore the key, so a downgrade keeps the folder.
        config["label"] = label
    if work_root is not None:
        # Older releases ignore these too: they run such a task in its
        # results folder with nothing to read, which fails safe.
        config["workRoot"] = str(work_root)
        config["mode"] = mode
        if repos:
            config["repos"] = True
    return config


def _validate_pinned_account_ref(pinned_account_ref: str | None) -> None:
    if pinned_account_ref is not None and (
        not isinstance(pinned_account_ref, str)
        or not _PINNED_ACCOUNT_RE.fullmatch(pinned_account_ref)
    ):
        raise ValueError("pinned account reference is invalid")


def _decoded_workspaces(encoded: dict[str, dict[str, object]]) -> tuple[WorkerWorkspace, ...]:
    return tuple(
        WorkerWorkspace(workspace_id, Path(config["outputRoot"]),
                        tuple(Path(item) for item in config["readonlyRoots"]), config.get("label"),
                        Path(config["workRoot"]) if "workRoot" in config else None,
                        config.get("mode", "worktree"), config.get("repos", False))
        for workspace_id, config in encoded.items()
    )


def _write_worker_local_policy(
    backup_root: Path, *, pinned_account_ref=None, encoded_workspaces=None,
    set_pin: bool, set_workspaces: bool, update_allowlist=None,
) -> WorkerSettings:
    """Read-modify-write the pin, registry and/or allowlist under the settings lock.

    A field not being set keeps its current value. ``update_allowlist`` maps
    the current ``(pin, allowlist)`` to the new pair, read under the same lock
    so concurrent edits cannot be lost. Setting a pin also allowlists it. The
    result is parsed back before it is written: a section that would fail
    closed (for example a malformed field this call does not touch) is
    refused, never written.
    """
    path = settings_path(backup_root)
    with _settings_write_lock(backup_root):
        raw = _read_raw_for_write(path)
        section = raw.get("worker")
        if not isinstance(section, dict):
            section = {}
        if set_pin:
            # Before the migration, so clearing a pre-allowlist pin does not
            # leave its account allowlisted, and a new pin is the one migrated.
            section["pinnedAccountRef"] = pinned_account_ref
        _migrate_account_allowlist(section, Path(backup_root))
        if set_pin and pinned_account_ref is not None:
            _allowlist_pin(section, Path(backup_root), pinned_account_ref)
        if update_allowlist is not None:
            current = _allowlist_from_raw(_raw_allowlist(section), None)
            pin, entries = update_allowlist(section.get("pinnedAccountRef"), current)
            _validate_pinned_account_ref(pin)
            entries = tuple(entries)
            if len(entries) > MAX_ACCOUNT_ALLOWLIST:
                raise AccountAllowlistFullError("account allowlist is full")
            if pin is not None and pin not in {entry.identity for entry in entries}:
                raise ValueError("the pinned default must stay allowlisted")
            section["pinnedAccountRef"] = pin
            section["accountAllowlist"] = _encode_allowlist(entries)
        if set_workspaces:
            section["workspaces"] = encoded_workspaces
        section.setdefault("enabled", False)
        section.setdefault("paused", False)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        raw["worker"] = section
        parsed = _worker_from_raw(raw, Path(backup_root))
        expected_allowlist = section.get("accountAllowlist")
        if (set_workspaces and parsed.workspaces != _decoded_workspaces(encoded_workspaces)) or (
            parsed.pinned_account_ref != section.get("pinnedAccountRef")
        ) or (
            expected_allowlist is not None
            and _encode_allowlist(parsed.account_allowlist) != expected_allowlist
        ):
            raise ValueError("worker local policy failed validation")
        atomic_write_json(path, raw)
        return parsed


def _allowlist_pin(section: dict, backup_root: Path, pinned_account_ref: str) -> None:
    """Add a newly pinned account to the allowlist when it is not there yet."""
    entries = _allowlist_from_raw(_raw_allowlist(section), None)
    if any(entry.identity == pinned_account_ref for entry in entries):
        return
    if len(entries) >= MAX_ACCOUNT_ALLOWLIST:
        raise AccountAllowlistFullError("account allowlist is full")
    section["accountAllowlist"] = _encode_allowlist((
        *entries,
        AllowlistedAccount(new_allowlist_ref(), pinned_account_ref,
                           _default_label(backup_root, pinned_account_ref)),
    ))


def configure_worker_local_policy(
    backup_root: Path,
    *,
    pinned_account_ref: str | None,
    workspaces: tuple[WorkerWorkspace, ...],
) -> WorkerSettings:
    """Persist locally approved opaque account/workspace references.

    This is a local configuration API only. Job submissions and IPC cannot
    override the pinned account or supply paths.
    """
    _validate_pinned_account_ref(pinned_account_ref)
    encoded = _encode_worker_workspaces(workspaces)
    return _write_worker_local_policy(
        backup_root, pinned_account_ref=pinned_account_ref, encoded_workspaces=encoded,
        set_pin=True, set_workspaces=True,
    )


def set_worker_pinned_account(backup_root: Path, pinned_account_ref: str | None) -> WorkerSettings:
    """Pin (or clear, with ``None``) the owner's local account; workspaces are kept.

    A newly pinned account is added to the account allowlist (default label,
    fresh random reference) when it is not already there; clearing the pin
    keeps the allowlist. Callers own eligibility: this checks only the opaque
    reference's shape.
    """
    _validate_pinned_account_ref(pinned_account_ref)
    return _write_worker_local_policy(
        backup_root, pinned_account_ref=pinned_account_ref, set_pin=True, set_workspaces=False,
    )


def update_worker_account_allowlist(backup_root: Path, update) -> WorkerSettings:
    """Atomically replace the pin and allowlist with ``update(pin, allowlist)``.

    ``update`` receives the current pin and allowlist (already migrated) under
    the settings lock and returns the new ``(pin, entries)``. The result must
    keep the pin allowlisted, at most MAX_ACCOUNT_ALLOWLIST entries, unique
    references and identities, and valid labels, or nothing is written.
    """
    return _write_worker_local_policy(
        backup_root, set_pin=False, set_workspaces=False, update_allowlist=update,
    )


def set_worker_workspaces(backup_root: Path, workspaces: tuple[WorkerWorkspace, ...]) -> WorkerSettings:
    """Replace the approved workspace registry; the pinned account is kept."""
    encoded = _encode_worker_workspaces(workspaces)
    return _write_worker_local_policy(
        backup_root, encoded_workspaces=encoded, set_pin=False, set_workspaces=True,
    )


def save_settings(backup_root: Path, settings: AutoSwitchSettings) -> None:
    """Write the autoswitch section, preserving unknown keys and sections."""
    path = settings_path(backup_root)
    with _settings_write_lock(backup_root):
        raw = _read_raw(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("autoswitch")
        if not isinstance(section, dict):
            section = {}
        for field, json_key in _AUTOSWITCH_KEYS.items():
            section[json_key] = getattr(settings, field)
        raw["autoswitch"] = section
        atomic_write_json(path, raw)


def setting_spec(dotted_key: str) -> SettingSpec:
    """Look up a spec by dotted key; unknown keys raise with the valid list."""
    spec = SETTING_SPECS.get(dotted_key)
    if spec is None:
        raise ConfigError(
            f"unknown setting '{dotted_key}'\n"
            f"Valid keys: {', '.join(SETTING_SPECS)}"
        )
    return spec


_BOOL_WORDS = {
    "true": True, "1": True, "yes": True,
    "false": False, "0": False, "no": False,
}


def parse_setting_value(spec: SettingSpec, raw_value: str):
    """Strictly parse a CLI-provided string for `openswap config set`.

    Unlike the forgiving clamp on load, out-of-range or mistyped values raise
    ConfigError so the user learns about the problem when setting the value,
    not by silently degraded behavior at `openswap auto` time.
    """
    if spec.kind == "bool":
        # Never bool(str): bool("false") is True.
        parsed = _BOOL_WORDS.get(raw_value.strip().lower())
        if parsed is None:
            raise ConfigError(
                f"{spec.dotted} expects true or false (or 1/0, yes/no), "
                f"got '{raw_value}'"
            )
        return parsed
    if spec.kind == "choice":
        if raw_value not in spec.choices:
            raise ConfigError(
                f"{spec.dotted} must be one of: {', '.join(spec.choices)}"
            )
        return raw_value
    if spec.kind == "string":
        value = raw_value.strip()
        if not value:
            raise ConfigError(
                f"{spec.dotted} expects a non-empty value; use "
                f"'openswap config unset {spec.dotted}' to clear it"
            )
        return value
    try:
        value = int(raw_value) if spec.kind == "int" else float(raw_value)
    except ValueError:
        noun = "an integer" if spec.kind == "int" else "a number"
        raise ConfigError(
            f"{spec.dotted} expects {noun}, got '{raw_value}'"
        ) from None
    if not spec.lo <= value <= spec.hi:
        raise ConfigError(
            f"{spec.dotted} must be between {format_setting_value(spec.lo)} "
            f"and {format_setting_value(spec.hi)}"
        )
    return value


def format_setting_value(value) -> str:
    """Render a settings value the way settings.json writes it."""
    if value is None:
        return "(none)"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _read_raw_for_write(path: Path) -> dict:
    """Raw read for the config write path: a corrupt file errors, never {}.

    ``_read_raw``'s degrade-to-defaults is right for reads, but a
    read-modify-write starting from ``{}`` would replace a malformed (and
    maybe hand-recoverable) file with a near-empty one.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"could not read {path}: {e}") from e
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConfigError(
            f"{path} is not valid JSON ({e}); fix or delete it before "
            "changing settings"
        ) from e
    if not isinstance(raw, dict):
        raise ConfigError(
            f"{path} is not a JSON object; fix or delete it before "
            "changing settings"
        )
    return raw


def set_setting(backup_root: Path, dotted_key: str, raw_value: str):
    """Validate and persist one key for `openswap config set`; returns the value.

    Writes only the given key (plus schemaVersion) — deliberately not
    ``save_settings``, which writes every known key and would freeze the
    current defaults into the file, pinning users to them if a later version
    changes a default. Unknown keys and sections in the file survive.
    """
    spec = setting_spec(dotted_key)
    value = parse_setting_value(spec, raw_value)
    path = settings_path(backup_root)
    with _settings_write_lock(backup_root):
        raw = _read_raw_for_write(path)
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get(spec.section)
        if not isinstance(section, dict):
            section = {}
        section[spec.json_key] = value
        raw[spec.section] = section
        atomic_write_json(path, raw)
    return value


def unset_setting(backup_root: Path, dotted_key: str) -> bool:
    """Remove one key from settings.json; False if it wasn't set (no write)."""
    spec = setting_spec(dotted_key)
    path = settings_path(backup_root)
    with _settings_write_lock(backup_root):
        raw = _read_raw_for_write(path)
        section = raw.get(spec.section)
        if not isinstance(section, dict) or spec.json_key not in section:
            return False
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        del section[spec.json_key]
        if not section:
            del raw[spec.section]
        atomic_write_json(path, raw)
        return True


def effective_settings(backup_root: Path) -> list[tuple[SettingSpec, object, bool]]:
    """(spec, effective value, explicitly set?) per key, in registry order.

    "Set" means the key is present in the raw file — an explicit value equal
    to the default still counts — so `openswap config`'s "(default)" marker
    reflects the file, not value equality.
    """
    raw = _read_raw(settings_path(backup_root))
    loaded = {
        "autoswitch": _autoswitch_from_raw(raw),
        "ui": _ui_from_raw(raw),
    }
    rows = []
    for spec in SETTING_SPECS.values():
        section = raw.get(spec.section)
        is_set = isinstance(section, dict) and spec.json_key in section
        rows.append((spec, getattr(loaded[spec.section], spec.field), is_set))
    return rows


def merged_with_cli(settings: AutoSwitchSettings, args) -> AutoSwitchSettings:
    """Overlay non-None CLI overrides (argparse Namespace) onto settings."""
    overrides = {}
    for attr, field in (
        ("threshold", "threshold"),
        ("interval", "interval_seconds"),
        ("cooldown", "cooldown_seconds"),
        ("include_api_key_accounts", "include_api_key_accounts"),
        ("model", "model"),
        ("strategy", "strategy"),
    ):
        value = getattr(args, attr, None)
        if value is not None:
            overrides[field] = value
    if not overrides:
        return settings
    return _clamped(dataclasses.replace(settings, **overrides))


def atomic_write_json(path: Path, data: dict) -> None:
    """Atomically write JSON with the backup dir's 0600/0700 modes.

    Shared by settings.json and the autoswitch state file (and any future
    machine-local state files beside them).

    **Writes THROUGH a symlink, never over it.** A rename swaps a directory
    ENTRY and does not follow links, so renaming onto a symlinked path
    DETACHES the link: the write succeeds, the content is right, and the
    link target silently stops receiving updates — until something restores
    the link (a dotfiles deploy), taking every change written since with
    it. Same shape as #192/#193, which fixed ``session.py``'s own writer;
    this is the shared JSON writer. Three consequences, each deliberate:

    - A DANGLING link still writes where it points; linking a path is a
      request to write there.
    - The temp file is created beside the RESOLVED target, so the rename
      stays on one filesystem and remains atomic (beside the LINK it would
      hit EXDEV whenever the target lives on another mount).
    - The 0700 hardening stays on the directory openswap owns. Applying it to
      the resolved parent would narrow a directory belonging to something
      else, and raise ``PermissionError`` outright when that parent is not
      ours to chmod. The written file still gets 0600, and ``mkstemp``
      creates it 0600 to begin with, so the secret is never exposed.
    """
    target = Path(os.path.realpath(path)) if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        # `path.parent`, NOT the target's: see the docstring.
        os.chmod(path.parent, 0o700)
    fd, tmp_path = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
    try:
        os.write(fd, json.dumps(data, indent=2).encode("utf-8"))
        os.close(fd)
        fd = -1
        replace_with_retry(tmp_path, str(target))
        if sys.platform != "win32":
            os.chmod(str(target), 0o600)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def configure_worker_service(backup_root: Path, url: str | None, worker_id: str | None = None, *,
                             workspace_label: str | None = None, owner_label: str | None = None) -> WorkerSettings:
    """Persist the owner-selected URL (and the worker ID and labels it was paired with);
    configuring it alone never enables remote work. Clearing the URL clears the rest too."""
    if url is not None:
        from openswap.worker.protocol import validate_url
        url = validate_url(url)
    with _settings_write_lock(backup_root):
        raw = _read_raw_for_write(settings_path(backup_root))
        raw["schemaVersion"] = raw.get("schemaVersion", SETTINGS_SCHEMA_VERSION)
        section = raw.get("worker")
        if not isinstance(section, dict):
            # Like the other worker writers: a malformed section is replaced,
            # unrelated settings are kept, and configuration stays usable.
            section = {}
            raw["worker"] = section
        section["controlServiceUrl"] = url
        for key, value in (("controlServiceWorkerId", worker_id), ("controlServiceWorkspaceLabel", workspace_label),
                           ("controlServiceOwnerLabel", owner_label)):
            if url is not None and value is not None:
                section[key] = value
            else:
                section.pop(key, None)
        _migrate_account_allowlist(section, Path(backup_root))
        atomic_write_json(settings_path(backup_root), raw)
    return load_worker_settings(backup_root)
