"""The backend's switch for whether assistants may choose the account, read and set from this Mac."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
import time

import pytest

from openswap import menubar
from openswap.settings import configure_worker_service
from openswap.worker import assistant_accounts as switch
from openswap.worker import cli
from openswap.worker.guided_setup import control_message
from openswap.worker.pairing import Enrollment
from openswap.worker.protocol import ProtocolError
from tests.menubar_harness import extract_class
from tests.test_worker_accounts import _menu_app, root  # noqa: F401 (fixture)

URL = "http://127.0.0.1:8765"


class Backend:
    def __init__(self, enabled=False, error=None):
        self.enabled, self.error, self.requests = enabled, error, []

    def request(self, operation, body):
        self.requests.append((operation, body))
        if self.error is not None:
            raise self.error
        self.enabled = body.get("enabled", self.enabled)
        return {"enabled": self.enabled}


@pytest.fixture
def paired(root, monkeypatch):  # noqa: F811
    configure_worker_service(root, URL, "worker-1")
    monkeypatch.setattr(switch, "load_enrollment",
                        lambda _url: Enrollment("worker-1", "key", datetime.now(timezone.utc) + timedelta(days=9)))
    return root


def test_reads_with_an_empty_body_and_sets_with_a_boolean(paired):
    backend = Backend()
    assert switch.assistant_accounts(paired, transport=backend) is False
    assert switch.assistant_accounts(paired, True, transport=backend) is True
    assert switch.assistant_accounts(paired, transport=backend) is True
    assert backend.requests == [("assistant_accounts", {}), ("assistant_accounts", {"enabled": True}),
                                ("assistant_accounts", {})]


@pytest.mark.parametrize("code", ["unsupported_version", "not_found"])
def test_a_backend_without_the_switch_answers_none(paired, code):
    assert switch.assistant_accounts(paired, transport=Backend(error=ProtocolError(code, 404))) is None


def test_other_failures_and_odd_answers_raise(paired):
    with pytest.raises(ProtocolError):
        switch.assistant_accounts(paired, transport=Backend(error=ProtocolError("service_unavailable", 503)))
    for answer in ({"enabled": "true"}, {}, {"enabled": True, "more": 1}):
        backend = Backend()
        backend.request = lambda *_args, answer=answer: answer
        with pytest.raises(ProtocolError):
            switch.assistant_accounts(paired, transport=backend)


def test_an_unpaired_mac_sends_nothing(root):  # noqa: F811
    backend = Backend()
    with pytest.raises(ProtocolError):
        switch.assistant_accounts(root, True, transport=backend)
    assert backend.requests == []


def _rows(allowed, paired=True, **status):
    picker = {"pinned_account_ref": None, "codex": [], "claude": [],
              "allowlist": [{"identity": f"codex:{n}", "label": str(n)} for n in range(allowed)]}
    rows = menubar.settings_page_rows(menubar.MenuBarSettings(), strategy="best", threshold=90, worker_paired=paired,
                                      section=menubar.SETTINGS_SECTION_REMOTE,
                                      worker_status={"account_picker": picker, **status})
    return {row["id"]: row for row in rows}


def test_the_row_shows_once_there_is_a_choice_and_the_backend_has_the_switch():
    name = "remote_tasks_assistant_accounts"
    rows = _rows(2, assistant_accounts=False)
    assert (rows[name]["kind"], rows[name]["label"], rows[name]["value"]) == (
        "toggle", "Assistants can choose the account", False)
    ids = list(rows)
    assert ids.index(name) == ids.index("remote_tasks_web_choice") + 1
    assert name in _rows(1, assistant_accounts=True)  # on: it can always be turned off
    assert name not in _rows(1, assistant_accounts=False)
    assert name not in _rows(2)
    assert name not in _rows(2, assistant_accounts=None)
    assert name not in _rows(2, paired=False, assistant_accounts=True)


def _app(root):  # noqa: F811
    app = _menu_app(root)
    names = {"_worker_action", "_worker_action_worker", "_with_account_picker", "_with_folders", "_with_live_setup",
             "_drain_worker_result", "_on_setting", "_reload_remote_settings", "_setup_changing_folders",
             "_pairing_id", "_refresh_assistant_accounts", "_read_assistant_accounts", "_toggle_assistant_accounts"}
    lifted = extract_class(menubar.__file__, "MenuBarApp", names, {"threading": threading, "time": time})()
    lifted.__dict__.update(app.__dict__)
    lifted._assistant_accounts, lifted._assistant_accounts_next_at = None, 0.0
    return lifted


def _finish(app):
    deadline = time.monotonic() + 5
    while app._worker_result is None and time.monotonic() < deadline:
        time.sleep(0.01)
    app._drain_worker_result()


@pytest.fixture
def backend(paired, monkeypatch):
    backend = Backend()
    monkeypatch.setattr(switch, "Transport", lambda _url, _key: backend)
    monkeypatch.setattr(cli, "read_status", lambda _root: {"process_state": "stopped"})
    return backend


def test_settings_reads_it_then_flips_what_it_shows(paired, backend):
    app = _app(paired)
    app._read_assistant_accounts()
    app._worker_status_cache = app._with_account_picker(app._worker_status_cache)
    assert app._worker_status_cache["assistant_accounts"] is False
    app._on_setting("remote_tasks_assistant_accounts", None)
    _finish(app)
    assert backend.enabled is True
    assert app._worker_status_cache["assistant_accounts"] is True
    assert app._worker_status_cache["diagnostic_notice"] is None


def test_a_failed_change_says_so_and_keeps_the_value(paired, backend):
    app = _app(paired)
    app._read_assistant_accounts()
    app._worker_status_cache = app._with_account_picker(app._worker_status_cache)
    backend.error = ProtocolError("service_unavailable", 503)
    app._on_setting("remote_tasks_assistant_accounts", None)
    _finish(app)
    cache = app._worker_status_cache
    assert cache["assistant_accounts"] is False
    assert control_message(cache["diagnostic_notice"], cache["notice_action"]) == (
        "Couldn't change what assistants can choose: OpenTag didn't answer; try again in a moment.")


def test_an_answer_older_than_a_change_or_from_another_pairing_is_dropped(paired, backend, monkeypatch):
    app = _app(paired)

    def slow(_root):
        app._assistant_accounts = (app._pairing_id(), True, time.monotonic())  # changed here while the read was on its way
        return False

    monkeypatch.setattr(switch, "assistant_accounts", slow)
    app._read_assistant_accounts()
    assert app._assistant_accounts[1] is True
    app._assistant_accounts = ((URL, "another-worker"), True, time.monotonic())
    assert "assistant_accounts" not in app._with_account_picker({})


def test_an_old_answer_is_not_shown(paired, backend):
    app = _app(paired)
    app._read_assistant_accounts()
    pairing, value, at = app._assistant_accounts
    app._assistant_accounts = (pairing, value, at - switch.STALE_SECONDS)
    assert "assistant_accounts" not in app._with_account_picker({})


@pytest.mark.parametrize("error", [ProtocolError("device_expired", 401), ProtocolError("revoked", 403)])
def test_a_refused_key_drops_the_value_and_says_to_reconnect(paired, backend, error):
    app = _app(paired)
    app._read_assistant_accounts()
    app._worker_status_cache = app._with_account_picker(app._worker_status_cache)
    backend.error = error
    assert app._toggle_assistant_accounts(paired) == "reconnect_needed"
    assert control_message("reconnect_needed", "assistant_accounts") == (
        "Couldn't change what assistants can choose: this Mac must be reconnected to OpenTag first.")
    app._read_assistant_accounts()
    assert app._with_account_picker({})["assistant_accounts"] is None


def test_it_asks_again_only_after_a_while(paired, monkeypatch):
    app, reads = _app(paired), []
    monkeypatch.setattr(type(app), "_read_assistant_accounts", lambda self: reads.append(1))
    app._refresh_assistant_accounts()
    app._refresh_assistant_accounts()
    time.sleep(0.05)
    assert reads == [1]
