"""Optional reset events (worker protocol v1 extension): from the menu bar's
handoff over the worker's socket to the service, and every way one is dropped."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import os
import threading

import pytest

from openswap.reset_events import (
    AccountReading, Destination, FiredState, ResetEvent, detect, load_destinations, save_destinations,
    update_destinations, with_opentag, worker_event,
)
from openswap.reset_events_delivery import hand_to_worker_async
from openswap.settings import (
    AllowlistedAccount, configure_worker_service, update_worker_account_allowlist, update_worker_settings,
)
from openswap.worker import ipc
from openswap.worker.client import WorkerClient
from openswap.worker.leases import stable_account_identity
from openswap.worker.protocol import ProtocolError, reset_event, reset_event_report
from openswap.worker.refserver import ControlStore
from openswap.worker.remote import WORKER_FEATURES, RemoteClient
from openswap.worker.reset_events import MAX_HELD, NEWS_SECONDS, ResetEventQueue, opentag_enabled
from openswap.worker.runtime import WorkerRuntime
from tests.test_worker_remote import FakeAdapter, StoreTransport

URL = "http://127.0.0.1:8765"
NOW = datetime(2027, 1, 3, 11, 30, tzinfo=timezone.utc)
REF = "acct_" + "a" * 32
posix_ipc = pytest.mark.skipif(os.name != "posix", reason="worker IPC is POSIX-only")


def local(now=NOW, *, email="a@example.com", window="five_hour", ends_in=1800, **changes):
    reading = AccountReading("claude", email, "org-1", "Work", "Acme", True, True, None, now.timestamp() - 60)
    event = ResetEvent("window.ending_soon", window, reading, int(now.timestamp()) + ends_in, 61.0, ())
    return {**worker_event(event, now.timestamp()), **changes}


def wire(**changes):
    event = local()
    del event["identity"]
    return {**event, "account_ref": REF, **changes}


# --- the event ------------------------------------------------------------------------------


def test_worker_event_names_the_account_only_by_its_local_identity():
    event = local()
    assert event == {
        "id": event["id"], "type": "window.ending_soon", "provider": "claude", "window": "five_hour",
        "identity": stable_account_identity("claude", "a@example.com", "org-1"), "resets_at": "2027-01-03T12:00:00Z",
        "used_pct": 61.0, "measured_at": "2027-01-03T11:29:00Z", "observed_at": "2027-01-03T11:30:00Z"}
    codex = AccountReading("codex", "a@example.com", "account-id", "Work", "", True, True, None, None)
    event = worker_event(ResetEvent("window.reset", "seven_day", codex, NOW.timestamp(), 130.0, ()), NOW.timestamp())
    assert event["identity"] == stable_account_identity("codex", "account-id")
    assert (event["used_pct"], event["measured_at"]) == (100.0, None)
    unnamed = ResetEvent("window.reset", "seven_day", replace(codex, org_uuid=""), NOW.timestamp(), 0.0, ())
    assert worker_event(unnamed, NOW.timestamp()) is None


def test_wire_events_are_closed_and_bounded():
    assert reset_event(wire()) == wire()
    assert reset_event_report([wire()] * 20) == [wire()] * 20
    for bad in ([], [wire()] * 21, None, {}):
        with pytest.raises(ProtocolError):
            reset_event_report(bad)
    for changes in (
        {"email": "a@example.com"}, {"id": "evt_1"}, {"type": "window.other"}, {"type": []}, {"provider": "gemini"},
        {"window": "daily"}, {"account_ref": ""}, {"used_pct": 101}, {"used_pct": -1}, {"used_pct": True},
        {"used_pct": float("nan")}, {"used_pct": None}, {"resets_at": "soon"}, {"resets_at": None},
        {"observed_at": None}, {"measured_at": ""},
    ):
        with pytest.raises(ProtocolError):
            reset_event(wire(**changes))


def test_the_opentag_destination_is_off_until_asked_for_and_sends_every_ending_soon(tmp_path):
    assert [d.id for d in load_destinations(tmp_path)] == ["mac"]
    assert not opentag_enabled(tmp_path)
    update_destinations(tmp_path, lambda ds: [replace(d, enabled=d.kind == "opentag") for d in with_opentag(ds)])
    assert opentag_enabled(tmp_path)
    [mac, opentag] = load_destinations(tmp_path)
    assert with_opentag([mac, opentag]) == [mac, opentag]
    nearly_used = AccountReading("claude", "a@example.com", "org-1", "Work", "Acme", True, True, {
        "five_hour": {"pct": 97.0, "resets_at": "2027-01-03T11:45:00Z"}}, NOW.timestamp())
    fired = detect([nearly_used], [mac, opentag], FiredState({}, {}), NOW.timestamp())
    assert [(d.id, e.type) for d, e in fired] == [("opentag", "window.ending_soon")]
    with pytest.raises(ValueError):
        save_destinations(tmp_path, [Destination(id="other", kind="opentag", enabled=True)])


# --- held by the worker ---------------------------------------------------------------------


def test_the_queue_holds_an_event_until_its_window_ends():
    queue = ResetEventQueue(lambda: True)
    queue.add(local())
    queue.add(local())
    news = local(type="window.started", id="evt_" + "b" * 24, ends_in=18000)
    queue.add(news)
    assert queue.pending(NOW) == [local(), news]
    assert queue.pending(NOW + timedelta(seconds=NEWS_SECONDS)) == [local()]
    assert queue.pending(NOW + timedelta(seconds=1800)) == []
    for i in range(MAX_HELD + 5):
        queue.add(local(id=f"evt_{i:024x}"))
    assert queue.pending(NOW)[0]["id"] == f"evt_{5:024x}"


def test_the_queue_empties_when_the_owner_turns_opentag_off():
    on = [True]
    queue = ResetEventQueue(lambda: on[0])
    queue.add(local())
    on[0] = False
    assert queue.pending(NOW) == []
    on[0] = True
    assert queue.pending(NOW) == []


@pytest.mark.parametrize("value", [
    None, [], {}, local(identity="codex:" + "a" * 64), local(identity="claude:short"), local(identity=1),
    local(account_ref=REF), local(extra=1), local(resets_at="soon"),
])
def test_the_queue_refuses_a_malformed_event(value):
    queue = ResetEventQueue(lambda: True)
    with pytest.raises(ProtocolError):
        queue.add(value)
    assert queue.pending(NOW) == []


def _serve(root, **kwargs):
    stop, ready = threading.Event(), threading.Event()
    path = ipc.socket_path(root)
    thread = threading.Thread(target=ipc.serve, args=(path, None, stop),
                              kwargs={"ready_event": ready, **kwargs}, daemon=True)
    thread.start()
    assert ready.wait(2)
    return path, lambda: (stop.set(), thread.join(5))


@posix_ipc
def test_the_menu_bar_hands_an_event_over_the_worker_socket(tmp_path):
    queue = ResetEventQueue(lambda: True)
    path, stop = _serve(tmp_path, reset_events=queue)
    results = []
    try:
        opentag = with_opentag([])[0]
        hand_to_worker_async(opentag, local(), path, on_result=lambda *r: results.append(r)).join(5)
        assert results == [("opentag", "")]
        assert queue.pending(NOW) == [local()]
        with pytest.raises(ipc.IpcError, match="invalid_event"):
            WorkerClient(path).reset_event(local(window="daily"))
    finally:
        stop()


def _hand(path):
    results, sleeps = [], []
    hand_to_worker_async(with_opentag([])[0], local(), path, on_result=lambda *r: results.append(r),
                         sleep=sleeps.append).join(5)
    return results, sleeps


def test_a_handoff_is_retried_then_says_no_worker_is_running(tmp_path):
    assert _hand(tmp_path / "none.sock") == ([("opentag", "the local worker isn't running")], [30, 60])


@posix_ipc
def test_a_handoff_a_worker_refuses_says_why(tmp_path):
    path, stop = _serve(tmp_path)  # a worker without the queue
    try:
        results, _ = _hand(path)
    finally:
        stop()
    assert results == [("opentag", "the local worker refused it: unsupported_request")]


# --- sent to the service --------------------------------------------------------------------


class Setup:
    def __init__(self, tmp_path, transport_class=StoreTransport):
        self.now = [datetime.now(timezone.utc).timestamp()]
        self.store = ControlStore(tmp_path / "service" / "db", clock=lambda: self.now[0])
        self.paired = self.store.request("pair", {"code": self.store.issue_code()})
        self.root = tmp_path / "local"
        update_worker_settings(self.root, enabled=True)
        configure_worker_service(self.root, URL)
        self.ref = "0" * 32
        entry = AllowlistedAccount(self.ref, stable_account_identity("claude", "a@example.com", "org-1"), "Work")
        update_worker_account_allowlist(self.root, lambda pin, _: (pin, [entry]))
        self.on = True
        self.runtime = WorkerRuntime(self.root, adapter=FakeAdapter(),
                                     account_identity=stable_account_identity("codex", "synthetic"))
        self.queue = self.runtime.reset_events = ResetEventQueue(lambda: self.on)
        self.transport = transport_class(self.store, self.paired["device_key"])
        self.remote = RemoteClient(self.runtime, URL, self.paired["device_key"], worker_id=self.paired["worker_id"],
                                   transport=self.transport)

    def event(self, **changes):
        return local(datetime.fromtimestamp(int(self.now[0]), timezone.utc), **changes)

    def received(self):
        return self.store.reset_events(self.paired["worker_id"])

    def sent(self):
        return [data for op, data in self.transport.requests if op == "reset_events"]


@pytest.fixture
def setup(tmp_path):
    return Setup(tmp_path)


def test_an_event_reaches_the_service_once_with_the_accounts_reference(setup):
    event = setup.event()
    setup.queue.add(event)
    setup.remote.tick()
    ops = setup.transport.calls
    assert ops.index("capabilities") < ops.index("accounts") < ops.index("readiness") < ops.index("reset_events")
    identity, local_id = event.pop("identity"), event.pop("id")
    [received] = setup.received()
    wire_id = received.pop("id")
    assert received == {**event, "account_ref": setup.ref}
    assert local_id not in str(setup.sent()) and identity not in str(setup.sent()) and "example.com" not in str(setup.sent())
    setup.remote.tick()
    assert len(setup.sent()) == 1
    # Derived only from what the event already says.
    raw = f"{setup.ref}|{event['window']}|{event['resets_at']}|{event['type']}"
    assert wire_id == "evt_" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def test_the_feature_is_advertised_only_while_the_owner_sends_events(setup):
    setup.on = False
    setup.remote.tick()
    worker = setup.paired["worker_id"]
    assert setup.store.capabilities(worker) == list(WORKER_FEATURES)
    setup.on = True
    setup.remote.tick()
    assert setup.store.capabilities(worker) == [*WORKER_FEATURES, "reset_events"]
    setup.queue.add(setup.event())
    setup.on = False
    setup.remote.tick()
    assert setup.store.capabilities(worker) == list(WORKER_FEATURES)
    assert setup.sent() == []


def test_an_account_not_allowed_for_tasks_is_never_sent(setup):
    setup.queue.add(setup.event(email="private@example.com"))
    setup.remote.tick()
    assert setup.sent() == [] and setup.queue.pending(setup.remote._server_now()) == []


def test_an_event_waits_out_a_failure_and_a_lost_answer(setup):
    setup.remote.tick()
    setup.queue.add(setup.event())
    setup.transport.reject["reset_events"] = ProtocolError("offline_worker", 409)
    setup.remote.tick()
    assert setup.received() == []
    setup.transport.drop_response = "reset_events"
    for _ in range(3):
        setup.remote.tick()
    assert len(setup.received()) == 1 and len(setup.sent()) == 3


def test_a_refused_event_is_dropped_not_repeated(setup):
    setup.remote.tick()
    setup.queue.add(setup.event())
    setup.transport.reject["reset_events"] = ProtocolError("invalid_request", 400)
    setup.remote.tick()
    setup.remote.tick()
    assert len(setup.sent()) == 1 and setup.received() == []


def test_a_service_without_the_extension_never_gets_one(tmp_path):
    class Older(StoreTransport):
        def request(self, operation, data):
            if operation == "capabilities":
                data = {**data, "features": [f for f in data["features"] if f != "reset_events"]}
            return super().request(operation, data)

    setup = Setup(tmp_path, Older)
    setup.queue.add(setup.event())
    setup.remote.tick()
    setup.remote.tick()
    assert setup.sent() == []


def test_the_reference_service_checks_the_registration_and_its_features(setup):
    setup.on = False
    setup.remote.tick()
    key, epoch = setup.paired["device_key"], setup.remote.worker_epoch
    for body, code in (({"worker_epoch": epoch, "events": [wire()]}, "invalid_request"),
                       ({"worker_epoch": epoch + 1, "events": [wire()]}, "stale_epoch")):
        with pytest.raises(ProtocolError, match=code):
            setup.store.request("reset_events", body, key)
    setup.on = True
    setup.remote.tick()
    setup.now[0] += 60
    with pytest.raises(ProtocolError, match="offline_worker"):
        setup.store.request("reset_events", {"worker_epoch": epoch, "events": [wire()]}, key)
