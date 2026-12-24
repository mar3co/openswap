"""Update now: which way this install updates, the verified download, the
Homebrew run, the finished marker, and the menu bar's buttons. No network,
no codesign, no brew; never imports rumps or AppKit."""

from __future__ import annotations

import hashlib
import io
import json
import os
import plistlib
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openswap import bundle, self_update
from openswap.exceptions import ClaudeSwitchError

TEAM = "KJ999FVUJ4"


def _app(folder: Path, version: str | None = "0.5.0") -> Path:
    app = folder / "OpenSwap.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "MacOS" / "OpenSwap").write_text("#!/bin/sh\n")
    info = {"CFBundleIdentifier": "com.opensoft.openswap"}
    if version is not None:
        info["CFBundleShortVersionString"] = version
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
    return app


# ---- which way ------------------------------------------------------------------

class TestPlan:
    @pytest.fixture
    def frozen(self, monkeypatch, tmp_path):
        app = _app(tmp_path / "Applications")
        monkeypatch.setattr(bundle, "is_frozen", lambda: True)
        monkeypatch.setattr(bundle, "app_path", lambda: app)
        monkeypatch.setattr(bundle, "installed_by_homebrew", lambda home=None: False)
        monkeypatch.setattr(bundle, "runs_from_temporary_location", lambda app=None: False)
        monkeypatch.setattr(self_update, "signing_team", lambda app, run=None: TEAM)
        return app

    def test_a_source_install_keeps_openswap_upgrade(self, monkeypatch):
        monkeypatch.setattr(bundle, "is_frozen", lambda: False)
        chosen = self_update.plan()
        assert chosen.method == "source" and not chosen.automatic
        assert "openswap upgrade" in chosen.hint

    def test_homebrews_app_updates_through_brew(self, frozen, monkeypatch):
        monkeypatch.setattr(bundle, "installed_by_homebrew", lambda home=None: True)
        chosen = self_update.plan()
        assert chosen.method == "homebrew" and chosen.automatic
        assert "brew upgrade --cask openswap" in chosen.hint
        assert "Homebrew" in self_update.description(chosen)

    def test_a_signed_finder_install_downloads(self, frozen):
        chosen = self_update.plan()
        assert chosen.method == "download" and chosen.automatic
        assert "signature" in self_update.description(chosen)

    def test_a_copy_still_on_its_disk_image_is_manual(self, frozen, monkeypatch):
        monkeypatch.setattr(bundle, "runs_from_temporary_location", lambda app=None: True)
        chosen = self_update.plan()
        assert chosen.method == "manual" and not chosen.automatic
        assert "Move OpenSwap to Applications" in chosen.hint

    def test_an_unsigned_build_is_manual(self, frozen, monkeypatch):
        monkeypatch.setattr(self_update, "signing_team", lambda app, run=None: None)
        chosen = self_update.plan()
        assert chosen.method == "manual"
        assert "releases" in chosen.hint


# ---- signing --------------------------------------------------------------------

def test_the_team_is_read_from_codesign_and_not_set_is_none():
    text = "Executable=/x\nIdentifier=com.opensoft.openswap\nTeamIdentifier=KJ999FVUJ4\n"
    assert self_update.team_from_codesign_output(text) == TEAM
    assert self_update.team_from_codesign_output("TeamIdentifier=not set\n") is None
    assert self_update.team_from_codesign_output("") is None


def test_the_requirement_pins_identifier_and_team():
    assert self_update.requirement(TEAM) == (
        'anchor apple generic and identifier "com.opensoft.openswap" and certificate leaf[subject.OU] = "KJ999FVUJ4"'
    )


def test_verify_signature_passes_the_requirement_and_fails_on_codesigns_word(tmp_path):
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    self_update.verify_signature(tmp_path / "OpenSwap.app", TEAM, run=run)
    assert seen[0][:4] == ["/usr/bin/codesign", "--verify", "--deep", "--strict"]
    assert seen[0][4] == f"-R={self_update.requirement(TEAM)}"

    def refuse(argv, **kwargs):
        return SimpleNamespace(returncode=3, stdout="", stderr="test-requirement: code failed to satisfy specified code requirement(s)\n")

    with pytest.raises(ClaudeSwitchError, match="not signed by the same publisher"):
        self_update.verify_signature(tmp_path / "OpenSwap.app", TEAM, run=refuse)


# ---- the download -----------------------------------------------------------------

def test_the_cpu_names_the_zip_and_an_unknown_one_is_refused():
    assert self_update.architecture("arm64") == "arm64"
    assert self_update.asset_name("0.5.0", "x86_64") == "OpenSwap-0.5.0-x86_64.zip"
    assert self_update.asset_url("0.5.0", "a.zip") == "https://github.com/mar3co/openswap/releases/download/v0.5.0/a.zip"
    with pytest.raises(ClaudeSwitchError, match="No OpenSwap release is built for i386"):
        self_update.architecture("i386")


def test_the_checksum_line_for_the_zip_is_found_in_either_spelling():
    digest = "a" * 64
    assert self_update.expected_digest(f"{digest}  OpenSwap-0.5.0-arm64.zip\n", "OpenSwap-0.5.0-arm64.zip") == digest
    assert self_update.expected_digest(f"{digest.upper()} *OpenSwap-0.5.0-arm64.zip\n", "OpenSwap-0.5.0-arm64.zip") == digest
    with pytest.raises(ClaudeSwitchError, match="does not name"):
        self_update.expected_digest(f"{digest}  other.zip\n", "OpenSwap-0.5.0-arm64.zip")


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeRelease:
    """The release's two files over a fake urlopen, and a ditto that unpacks
    by writing the app the zip stands for."""

    def __init__(self, version="0.5.0", inside="0.5.0", zip_bytes=b"zip-bytes", sums=None, holds_app=True):
        self.version, self.inside, self.zip_bytes, self.holds_app = version, inside, zip_bytes, holds_app
        name = self_update.asset_name(version, "arm64")
        digest = hashlib.sha256(zip_bytes).hexdigest()
        self.files = {name: zip_bytes, name + ".sha256": (sums if sums is not None else f"{digest}  {name}\n").encode()}
        self.urls, self.ran = [], []

    def urlopen(self, request, timeout=None):
        url = request.full_url
        self.urls.append(url)
        name = url.rsplit("/", 1)[-1]
        if name not in self.files:
            raise OSError(f"404 {name}")
        return _Response(self.files[name])

    def run(self, argv, **kwargs):
        self.ran.append(argv)
        if argv[0] == "/usr/bin/ditto":
            assert Path(argv[3]).read_bytes() == self.zip_bytes
            if self.holds_app:
                _app(Path(argv[4]), self.inside)
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def test_a_release_is_fetched_checked_and_unpacked(tmp_path):
    release = FakeRelease()
    app = self_update.download("0.5.0", tmp_path, arch="arm64", urlopen=release.urlopen, run=release.run)
    assert app == tmp_path / "unpacked" / "OpenSwap.app"
    assert bundle.bundle_version(app) == "0.5.0"
    assert [u.rsplit("/", 1)[-1] for u in release.urls] == ["OpenSwap-0.5.0-arm64.zip.sha256", "OpenSwap-0.5.0-arm64.zip"]
    assert all(u.startswith("https://github.com/mar3co/openswap/releases/download/v0.5.0/") for u in release.urls)
    assert release.ran[0][:3] == ["/usr/bin/ditto", "-x", "-k"]


def test_a_zip_that_fails_its_checksum_is_never_unpacked(tmp_path):
    release = FakeRelease(sums=f"{'0' * 64}  OpenSwap-0.5.0-arm64.zip\n")
    with pytest.raises(ClaudeSwitchError, match="did not match the release's checksum"):
        self_update.download("0.5.0", tmp_path, arch="arm64", urlopen=release.urlopen, run=release.run)
    assert release.ran == []


def test_a_zip_holding_another_version_is_refused(tmp_path):
    release = FakeRelease(inside="0.4.9")
    with pytest.raises(ClaudeSwitchError, match="holds OpenSwap 0.4.9, not 0.5.0"):
        self_update.download("0.5.0", tmp_path, arch="arm64", urlopen=release.urlopen, run=release.run)


def test_a_zip_without_the_app_is_refused(tmp_path):
    release = FakeRelease(holds_app=False)
    with pytest.raises(ClaudeSwitchError, match="does not hold OpenSwap.app"):
        self_update.download("0.5.0", tmp_path, arch="arm64", urlopen=release.urlopen, run=release.run)


def test_a_failed_fetch_says_which_file(tmp_path):
    release = FakeRelease()
    del release.files["OpenSwap-0.5.0-arm64.zip"]
    with pytest.raises(ClaudeSwitchError, match="Could not download OpenSwap-0.5.0-arm64.zip"):
        self_update.download("0.5.0", tmp_path, arch="arm64", urlopen=release.urlopen, run=release.run)


class TestInstallDownload:
    @pytest.fixture
    def installed(self, monkeypatch, tmp_path):
        current = _app(tmp_path / "Applications", "0.4.8")
        monkeypatch.setattr(bundle, "app_path", lambda: current)
        monkeypatch.setattr(self_update, "signing_team", lambda app, run=None: TEAM)
        monkeypatch.setattr(self_update.tempfile, "mkdtemp", lambda prefix: str((tmp_path / "work").mkdir() or tmp_path / "work"))
        calls = {"verified": [], "copied": []}
        staged = tmp_path / "work" / "unpacked" / "OpenSwap.app"
        monkeypatch.setattr(self_update, "download", lambda version, work, **kw: calls.setdefault("downloaded", (version, work)) and staged)
        monkeypatch.setattr(self_update, "verify_signature", lambda app, team, run=None: calls["verified"].append((app, team)))

        def copy(app, plan):
            calls["copied"].append((app, plan))
            return Path(plan["target"])

        monkeypatch.setattr(bundle, "copy_to_applications", copy)
        return {"current": current, "staged": staged, "calls": calls, "tmp": tmp_path}

    def test_the_verified_download_replaces_the_running_app(self, installed):
        target = self_update.install_download("0.5.0", urlopen=None, run=None, arch="arm64")
        assert target == installed["current"]
        assert installed["calls"]["downloaded"] == ("0.5.0", installed["tmp"] / "work")
        assert installed["calls"]["verified"] == [(installed["staged"], TEAM)]
        assert installed["calls"]["copied"] == [(installed["staged"], {"action": "replace", "target": str(installed["current"])})]
        assert not (installed["tmp"] / "work").exists()

    def test_a_bad_signature_installs_nothing_and_cleans_up(self, installed, monkeypatch):
        def refuse(app, team, run=None):
            raise ClaudeSwitchError("not signed by the same publisher")

        monkeypatch.setattr(self_update, "verify_signature", refuse)
        with pytest.raises(ClaudeSwitchError, match="not signed"):
            self_update.install_download("0.5.0", urlopen=None, run=None, arch="arm64")
        assert installed["calls"]["copied"] == []
        assert not (installed["tmp"] / "work").exists()

    def test_an_unsigned_running_copy_cannot_check_a_download(self, installed, monkeypatch):
        monkeypatch.setattr(self_update, "signing_team", lambda app, run=None: None)
        with pytest.raises(ClaudeSwitchError, match="not signed"):
            self_update.install_download("0.5.0", urlopen=None, run=None, arch="arm64")
        assert installed["calls"]["copied"] == []

    def test_a_source_install_is_refused(self, installed, monkeypatch):
        monkeypatch.setattr(bundle, "app_path", lambda: None)
        with pytest.raises(ClaudeSwitchError, match="Only the OpenSwap app"):
            self_update.install_download("0.5.0", urlopen=None, run=None)


# ---- Homebrew ---------------------------------------------------------------------

def test_brew_runs_first_on_path_with_hints_and_auto_update_off(tmp_path):
    env = self_update.brew_environment(tmp_path / "opt" / "homebrew" / "bin" / "brew", {"PATH": os.pathsep.join(["/usr/bin", "/me/bin"]), "HOME": "/me"})
    assert env["PATH"].split(os.pathsep) == [str(tmp_path / "opt" / "homebrew" / "bin"), "/usr/bin", "/bin", "/usr/sbin", "/sbin", "/me/bin"]
    assert env["HOME"] == "/me"
    assert env["HOMEBREW_NO_AUTO_UPDATE"] == "1" and env["HOMEBREW_NO_ENV_HINTS"] == "1" and env["NO_COLOR"] == "1"


class FakeBrew:
    def __init__(self, app, *, after="0.5.0", codes=(0, 0)):
        self.app, self.after, self.codes = app, after, list(codes)
        self.calls = []

    def popen(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        code = self.codes.pop(0)
        if argv[1] == "upgrade" and code == 0:
            info = self.app / "Contents" / "Info.plist"
            info.write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.opensoft.openswap", "CFBundleShortVersionString": self.after}))
        return SimpleNamespace(wait=lambda timeout=None: code, kill=lambda: None)


class TestHomebrewUpgrade:
    @pytest.fixture
    def cask(self, monkeypatch, tmp_path):
        app = _app(tmp_path / "Applications", "0.4.8")
        brew = tmp_path / "opt" / "homebrew" / "bin" / "brew"
        brew.parent.mkdir(parents=True)
        brew.write_text("#!/bin/sh\n")
        monkeypatch.setattr(bundle, "app_path", lambda: app)
        monkeypatch.setattr(bundle, "cask_prefix", lambda: tmp_path / "opt" / "homebrew")
        return {"app": app, "brew": brew, "log": tmp_path / "self-update.log"}

    def test_update_then_upgrade_run_detached_and_the_new_version_is_confirmed(self, cask):
        fake = FakeBrew(cask["app"])
        text = self_update.run_homebrew_upgrade("0.5.0", popen=fake.popen, log=cask["log"])
        assert text == "OpenSwap 0.5.0 is installed."
        assert [argv for argv, _ in fake.calls] == [
            [str(cask["brew"]), "update", "--quiet"],
            [str(cask["brew"]), "upgrade", "--cask", "openswap"],
        ]
        assert all(kw["start_new_session"] for _, kw in fake.calls)
        assert all(kw["env"]["PATH"].startswith(str(cask["brew"].parent)) for _, kw in fake.calls)
        log = cask["log"].read_text()
        assert "update to 0.5.0" in log and "$ " in log

    def test_a_failed_brew_update_still_tries_the_upgrade(self, cask):
        fake = FakeBrew(cask["app"], codes=(1, 0))
        assert self_update.run_homebrew_upgrade("0.5.0", popen=fake.popen, log=cask["log"]).startswith("OpenSwap 0.5.0")
        assert len(fake.calls) == 2

    def test_a_failed_upgrade_names_the_log(self, cask):
        fake = FakeBrew(cask["app"], codes=(0, 1))
        with pytest.raises(ClaudeSwitchError, match=r"upgrade failed \(exit 1\)") as info:
            self_update.run_homebrew_upgrade("0.5.0", popen=fake.popen, log=cask["log"])
        assert str(cask["log"]) in str(info.value)

    def test_a_tap_without_the_release_is_reported_not_celebrated(self, cask):
        fake = FakeBrew(cask["app"], after="0.4.8")
        with pytest.raises(ClaudeSwitchError, match="OpenSwap 0.4.8 is installed, not 0.5.0"):
            self_update.run_homebrew_upgrade("0.5.0", popen=fake.popen, log=cask["log"])

    def test_no_brew_is_an_error_before_anything_runs(self, cask, monkeypatch):
        monkeypatch.setattr(bundle, "cask_prefix", lambda: None)
        fake = FakeBrew(cask["app"])
        with pytest.raises(ClaudeSwitchError, match="Homebrew was not found"):
            self_update.run_homebrew_upgrade("0.5.0", popen=fake.popen, log=cask["log"])
        assert fake.calls == []


# ---- the marker ------------------------------------------------------------------

class TestMarker:
    @pytest.fixture(autouse=True)
    def marker(self, monkeypatch, tmp_path):
        path = tmp_path / "cache" / "self_update_pending.json"
        monkeypatch.setattr(self_update, "_marker_path", lambda: path)
        return path

    def test_the_version_an_update_installed_is_announced_once(self, marker):
        self_update.mark_pending("0.5.0")
        assert self_update.claim_installed("0.5.0") == "0.5.0"
        assert not marker.exists()
        assert self_update.claim_installed("0.5.0") is None

    def test_a_fresh_marker_for_another_version_waits(self, marker):
        self_update.mark_pending("0.5.0")
        assert self_update.claim_installed("0.4.8") is None
        assert marker.exists()

    def test_a_stale_marker_is_dropped_quietly(self, marker):
        marker.parent.mkdir()
        marker.write_text(json.dumps({"timestamp": time.time() - self_update.PENDING_MAX_AGE - 1, "data": "0.5.0"}))
        assert self_update.claim_installed("0.4.8") is None
        assert not marker.exists()

    def test_no_marker_is_nothing(self):
        assert self_update.claim_installed("0.5.0") is None


def test_the_log_tail_is_its_last_lines_or_empty(tmp_path):
    log = tmp_path / "log"
    log.write_text("\n".join(str(i) for i in range(20)) + "\n")
    assert self_update.tail(log, 3) == "17\n18\n19"
    assert self_update.tail(tmp_path / "missing") == ""


# ---- the menu bar -------------------------------------------------------------

class TestMenuBarUpdateNow:
    @pytest.fixture
    def app(self, monkeypatch, tmp_path):
        import os
        import threading

        from openswap import menubar
        from openswap.menubar_display import NotificationCopy
        from tests.menubar_harness import extract_class

        started = []

        class Thread:
            def __init__(self, target=None, args=(), **kwargs):
                self.target, self.args = target, args

            def start(self):
                started.append(self)

        app = extract_class(
            menubar.__file__, "MenuBarApp",
            {"on_update", "_start_self_update", "_self_update_worker", "_drain_self_update", "_announce_self_update"},
            {"threading": SimpleNamespace(Thread=Thread), "ClaudeSwitchError": ClaudeSwitchError,
             "NotificationCopy": NotificationCopy, "os": os},
        )()
        app._update_shown = "0.5.0"
        app._self_update_running = None
        app._self_update_result = None
        app._event_lock = threading.Lock()
        app._dirty = False
        app.rebuilt = 0
        app.rebuild_menu = lambda: setattr(app, "rebuilt", app.rebuilt + 1)
        app.alerts, app.errors, app.notified, app.quit = [], [], [], 0
        app.answer = 1
        app._alert = lambda **kw: app.alerts.append(kw) or app.answer
        app._show_error = app.errors.append
        app._notify = app.notified.append
        app.on_quit = lambda sender: setattr(app, "quit", app.quit + 1)
        app.switcher = SimpleNamespace(
            backup_dir=tmp_path,
            _logger=SimpleNamespace(info=lambda *a: None, error=lambda *a, **k: None, debug=lambda *a, **k: None),
        )
        app._guided_setup = None
        app.started = started
        app.marked = []
        monkeypatch.setattr(self_update, "mark_pending", app.marked.append)
        app.opened = []
        monkeypatch.setattr("webbrowser.open", app.opened.append)
        return app

    def test_update_now_starts_the_worker_and_marks_the_version(self, app, monkeypatch):
        monkeypatch.setattr(self_update, "plan", lambda: self_update.UpdatePlan("homebrew", "HINT"))
        app.on_update(None)
        alert = app.alerts[0]
        assert alert["ok"] == "Update Now" and alert["other"] == "Release Notes" and "Homebrew" in alert["message"]
        assert app._self_update_running == "0.5.0" and app.marked == ["0.5.0"] and app.rebuilt == 1
        assert [t.args for t in app.started] == [("0.5.0", "homebrew")]
        assert app.opened == []

    def test_release_notes_opens_the_page_without_updating(self, app, monkeypatch):
        monkeypatch.setattr(self_update, "plan", lambda: self_update.UpdatePlan("download", "HINT"))
        app.answer = -1
        app.on_update(None)
        assert app.opened and app.started == [] and app._self_update_running is None

    def test_a_manual_install_keeps_the_hint_and_release_notes(self, app, monkeypatch):
        monkeypatch.setattr(self_update, "plan", lambda: self_update.UpdatePlan("source", "Run `openswap upgrade` to update."))
        app.on_update(None)
        alert = app.alerts[0]
        assert alert["ok"] == "Release Notes" and "other" not in alert and "openswap upgrade" in alert["message"]
        assert app.opened and app.started == []

    def test_a_second_click_while_updating_does_nothing(self, app, monkeypatch):
        monkeypatch.setattr(self_update, "plan", lambda: pytest.fail("planned again"))
        app._self_update_running = "0.5.0"
        app.on_update(None)
        assert app.alerts == []

    @pytest.mark.parametrize("busy", ["setup", "check"])
    def test_an_update_waits_for_remote_task_setup_and_its_check(self, app, monkeypatch, busy):
        monkeypatch.setattr(self_update, "plan", lambda: self_update.UpdatePlan("homebrew", "HINT"))
        if busy == "setup":
            app._guided_setup = object()
        else:
            monkeypatch.setattr("openswap.worker.live_setup.running", lambda root: True)
        app.on_update(None)
        assert app.started == [] and app.marked == [] and app._self_update_running is None
        assert "Update when that's done" in app.alerts[0]["message"]

    def test_remote_task_setup_waits_for_an_update(self):
        from openswap import menubar
        from tests.menubar_harness import extract_class

        methods = {"_run_guided_setup", "_run_connect", "_connect_other_server", "_updating"}
        app = extract_class(menubar.__file__, "MenuBarApp", methods, {})()
        alerts = []
        app._alert = lambda **kw: alerts.append(kw["title"])
        app._setup_running = app._worker_busy = lambda: False
        app._self_update_running = "0.5.0"
        app._run_guided_setup()
        app._run_guided_setup(live=True)
        app._run_connect()
        app._connect_other_server()
        assert alerts == ["OpenSwap is updating"] * 4

    def test_the_worker_installs_by_method_and_leaves_a_result(self, app, monkeypatch):
        monkeypatch.setattr(self_update, "run_homebrew_upgrade", lambda v: f"brew {v}")
        installed = Path("/Applications/OpenSwap.app")
        monkeypatch.setattr(self_update, "install_download", lambda v: installed)
        app._self_update_worker("0.5.0", "homebrew")
        assert app._self_update_result == ("brew 0.5.0", None)
        app._self_update_worker("0.5.0", "download")
        assert app._self_update_result == (f"OpenSwap 0.5.0 is in {installed.parent}.", None)

        def fail(v):
            raise ClaudeSwitchError("no network")

        monkeypatch.setattr(self_update, "run_homebrew_upgrade", fail)
        app._self_update_worker("0.5.0", "homebrew")
        assert app._self_update_result == (None, "no network")

    def test_a_finished_update_relaunches_on_the_new_copy(self, app, monkeypatch, tmp_path):
        relaunched = []
        monkeypatch.setattr(bundle, "app_path", lambda: tmp_path / "OpenSwap.app")
        monkeypatch.setattr(bundle, "relaunch_after_exit", lambda app_, pid, eject=None: relaunched.append((app_, pid)))
        app._self_update_running = "0.5.0"
        app._self_update_result = ("OpenSwap 0.5.0 is installed.", None)
        app._drain_self_update()
        assert relaunched == [(tmp_path / "OpenSwap.app", __import__("os").getpid())]
        assert app.quit == 1 and app._self_update_running is None and app.errors == []

    def test_a_failed_update_is_an_alert_and_the_item_comes_back(self, app):
        app._self_update_running = "0.5.0"
        app._self_update_result = (None, "Homebrew's upgrade failed (exit 1).")
        app._drain_self_update()
        assert app._self_update_running is None and app.quit == 0 and app.rebuilt == 1
        assert app.errors == ["OpenSwap 0.5.0 was not installed. Homebrew's upgrade failed (exit 1).\nYou can download it from https://github.com/mar3co/openswap/releases/latest"]

    def test_nothing_pending_drains_nothing(self, app):
        app._drain_self_update()
        assert app.rebuilt == 0 and app.errors == []

    def test_the_new_copy_announces_the_update_it_came_from(self, app, monkeypatch):
        from openswap import __version__

        monkeypatch.setattr(self_update, "claim_installed", lambda running: running)
        app._announce_self_update()
        assert [n.title for n in app.notified] == [f"OpenSwap {__version__} installed"]
        monkeypatch.setattr(self_update, "claim_installed", lambda running: None)
        app._announce_self_update()
        assert len(app.notified) == 1
