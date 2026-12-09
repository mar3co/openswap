"""Real loopback HTTP roundtrip, with mocked login Keychain and inert adapter."""
import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading

import pytest

from tests.test_worker_remote import WAIT, FakeAdapter, StoreTransport
from tests.test_worker_pairing_status import PairTransport, keychain
from openswap.settings import update_worker_settings
from openswap.worker import cli, pairing
from openswap.worker import remote as remote_module
from openswap.worker import submit_test as submit_test_module
from openswap.worker.leases import stable_account_identity
from openswap.worker.models import JobState, JobSubmission, Origin
from openswap.worker.pairing import load_enrollment
from openswap.worker.protocol import Artifact, ProtocolError, Submission, stamp
from openswap.worker.refserver import ControlStore, make_server
from openswap.worker.refserver import store as store_module
from openswap.worker.refserver.http import Handler
from openswap.worker.remote import WORKER_FEATURES, RemoteClient, Transport
from openswap.worker.remote_state import ConfiguredRemote
from openswap.worker.runtime import WorkerRuntime
from openswap.worker.submit_test import resolve_expiry, submit_test


@pytest.fixture
def patient_loopback(monkeypatch):
    """Moves past WAIT every wall-clock bound a stalled runner could trip in these tests.

    These tests check the protocol end to end, not its timing. Left as they are, a
    runner stalled for seconds makes the store refuse a request still queued after
    2.5 s, a client or the service give up on a socket step after 5 s, or the
    service call a live worker unseen after 15 s or a claim's lease lapsed after
    20 s; the worker then fails or interrupts the job, as designed. The client's
    own unseen checks stay: they only shape its attention reports and the
    connectivity the Mac shows, which these tests never read.
    """
    monkeypatch.setattr(remote_module, "REQUEST_TIMEOUT_SECONDS", 2 * WAIT)
    monkeypatch.setattr(Handler, "timeout", 2 * WAIT)
    monkeypatch.setattr(ControlStore, "request_wait_seconds", WAIT)  # still under the client's timeout
    monkeypatch.setattr(store_module, "MISSED_HEARTBEATS", WAIT)
    monkeypatch.setattr(store_module, "LEASE_SECONDS", 5 * WAIT)


def test_loopback_pair_cli_submit_fake_run_events_and_artifact(tmp_path, keychain, capsys, patient_loopback):
    store = ControlStore(tmp_path / "service" / "db")
    with make_server(store, port=0) as server:
        # make_server has bound/listened before return; no sleep for readiness.
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        serving.start()
        url = f"http://127.0.0.1:{server.server_port}"
        root = tmp_path / "worker-home"
        try:
            assert cli.main(["pair", url, store.issue_code()], backup_root=root) == 0
            enrollment = load_enrollment(url)
            update_worker_settings(root, enabled=True)
            adapter = FakeAdapter()
            runtime = WorkerRuntime(root, adapter=adapter,
                                    account_identity=stable_account_identity("codex", "synthetic-e2e"))
            remote = RemoteClient(runtime, url, enrollment.device_key, worker_id=enrollment.worker_id)
            remote.tick()
            assert remote.state == "online"
            capsys.readouterr()
            arguments = ["submit-test", "--url", url, "--task", "Research this synthetic topic",
                         "--workspace-id", "research", "--runtime-limit", "60", "--expires-in", "600",
                         "--i-understand-this-is-a-test-tool"]
            assert cli.main(arguments, backup_root=root) == 0
            job_id = json.loads(capsys.readouterr().out)["job_id"]
            remote.tick()
            result = runtime.reconcile_once()
            assert result.state == JobState.SUCCEEDED
            # Unknown files in the output root must never be exported.
            result_dir = runtime.backup_root / "worker" / "research" / result.job_id
            (result_dir / "not-an-artifact.txt").write_text("must stay local")
            remote.tick()
            transport = Transport(url, enrollment.device_key)
            assert transport.request("job", {"job_id": job_id})["state"] == "succeeded"
            page = transport.request("events", {"job_id": job_id, "after_cursor": 0})
            assert page["next_cursor"] >= 4
            assert any(event["execution_stopped"] is True for event in page["events"])
            metadata = transport.request("artifacts", {"job_id": job_id})["artifacts"]
            assert [item["name"] for item in metadata] == ["result.md"]
            artifact = transport.request("artifacts", {"job_id": job_id, "name": "result.md"})["artifact"]
            content = Artifact.from_dict(artifact).content
            assert b"Synthetic cited result" in content
            assert metadata[0]["sha256"] == artifact["sha256"] == hashlib.sha256(content).hexdigest()
            # Tampered bytes or digest from the service are refused by the client's verification.
            with pytest.raises(ProtocolError, match="hash_mismatch"):
                Artifact.from_dict({**artifact, "sha256": hashlib.sha256(content + b"x").hexdigest()})
            with pytest.raises(ProtocolError, match="hash_mismatch"):
                Artifact.from_dict({**artifact, "content_base64": base64.b64encode(content[:-1] + b"?").decode()})
            assert adapter.starts == 1
            # The worker advertised `origin` at registration, so a job may say where it came
            # from; the claim carries it unchanged and the local record keeps it.
            assert store.capabilities(enrollment.worker_id) == list(WORKER_FEATURES)
            assert cli.main([*arguments, "--origin-kind", "assistant", "--origin-label", "ChatGPT"],
                            backup_root=root) == 0
            origin_job = json.loads(capsys.readouterr().out)["job_id"]
            remote.tick()
            result = runtime.reconcile_once()
            assert result.state == JobState.SUCCEEDED
            assert result.origin == Origin("assistant", "ChatGPT")
            remote.tick()
            assert transport.request("job", {"job_id": origin_job})["state"] == "succeeded"
            assert adapter.starts == 2
            assert cli.main(["unpair"], backup_root=root) == 0
            assert not keychain
        finally:
            server.shutdown()
            serving.join(WAIT)
            assert not serving.is_alive()


@pytest.mark.parametrize("acknowledged", [False, True])
def test_submit_test_requires_guard_and_enrollment(tmp_path, capsys, acknowledged):
    arguments = ["submit-test", "--url", "http://localhost", "--task", "test",
                 "--workspace-id", "research", "--runtime-limit", "60", "--expires-in", "60"]
    if acknowledged:
        arguments.append("--i-understand-this-is-a-test-tool")
    assert cli.main(arguments, backup_root=tmp_path) == 1
    assert ("device_not_paired" if acknowledged else "test_tool_acknowledgement_required") in capsys.readouterr().err


@pytest.mark.parametrize("option,value", [("--expires-in", "nan"), ("--expires-in", "-1"),
                                         ("--runtime-limit", "inf"), ("--runtime-limit", "0")])
def test_submit_test_rejects_invalid_limits(tmp_path, keychain, monkeypatch, capsys, option, value):
    from tests.test_worker_pairing_status import PairTransport
    from openswap.worker import pairing
    monkeypatch.setattr(pairing, "Transport", lambda *_: PairTransport())
    assert cli.main(["pair", "http://localhost", "one-use"], backup_root=tmp_path) == 0
    args = ["submit-test", "--url", "http://localhost", "--task", "test", "--workspace-id", "research",
            "--runtime-limit", "60", "--expires-in", "60", "--i-understand-this-is-a-test-tool"]
    args[args.index(option) + 1] = value
    assert cli.main(args, backup_root=tmp_path) == 1
    assert "invalid_request" in capsys.readouterr().err


def test_configured_background_polling_loop(tmp_path, keychain, capsys, monkeypatch, patient_loopback):
    """The polling thread binds, admits and uploads; the test waits on durable signals.

    ``admitted`` is derived from the binding write plus the renew that follows
    local admission, never from ``runtime.submit`` itself: the launch fence
    reads the binding, so signalling before it is durable would race it.
    """
    import openswap.worker.remote_state as state_module
    monkeypatch.setattr(state_module, "HEARTBEAT_SECONDS", 0.01)
    store = ControlStore(tmp_path / "service" / "db")
    ready, bound, admitted, uploaded, stop = (threading.Event() for _ in range(5))
    failures = []  # every failed request, so a failure below names its cause
    with make_server(store, port=0) as server:
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        serving.start()
        url = f"http://127.0.0.1:{server.server_port}"
        root = tmp_path / "local"
        polling = None
        try:
            assert cli.main(["pair", url, store.issue_code()], backup_root=root) == 0
            enrollment = load_enrollment(url)
            update_worker_settings(root, enabled=True)
            runtime = WorkerRuntime(root, adapter=FakeAdapter(),
                                    account_identity=stable_account_identity("codex", "synthetic-background"))
            class ObservedTransport(Transport):
                def request(self, operation, data):
                    try:
                        response = super().request(operation, data)
                    except ProtocolError as exc:
                        failures.append((operation, exc.code))
                        raise
                    if operation == "heartbeat":
                        ready.set()
                    if operation == "renew" and bound.is_set():
                        admitted.set()  # the client renews again only after local admission
                    if operation == "upload":
                        uploaded.set()
                    return response
            def factory(runtime, origin, key, *, worker_id=""):
                client = RemoteClient(runtime, origin, key, worker_id=worker_id,
                                      transport=ObservedTransport(origin, key))
                original_update = client.journal.update
                def observed_update(remote_id, **changes):
                    original_update(remote_id, **changes)
                    if "local_id" in changes:
                        bound.set()
                client.journal.update = observed_update
                return client
            configured = ConfiguredRemote(runtime, client_factory=factory)
            polling = threading.Thread(target=configured.run, args=(stop,), daemon=True)
            polling.start()
            assert ready.wait(WAIT)
            assert cli.main(["submit-test", "--url", url, "--task", "Background synthetic test",
                             "--workspace-id", "research", "--runtime-limit", "60", "--expires-in", "600",
                             "--i-understand-this-is-a-test-tool"], backup_root=root) == 0
            assert admitted.wait(WAIT), failures
            result = runtime.reconcile_once()
            assert result.state == JobState.SUCCEEDED, (result.diagnostic_code, failures)
            assert uploaded.wait(WAIT), failures
        finally:
            stop.set()
            if polling is not None:
                polling.join(WAIT)
            server.shutdown()  # even when the polling thread is still alive, which fails below
            serving.join(WAIT)
            assert polling is None or not polling.is_alive()
            assert not serving.is_alive()


def test_loopback_key_rotation_survives_a_lost_response_then_promotes(tmp_path, keychain, capsys, patient_loopback):
    """S1's exit test: over real HTTP, a rotate_key answer is dropped, the old key still
    works, the retry's key is saved and adopted in place, and its first use promotes it."""
    from openswap.worker.remote import ROTATION_BACKOFF_SECONDS

    store = ControlStore(tmp_path / "service" / "db")
    lost, delivered = [], []
    with make_server(store, port=0) as server:
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        serving.start()
        url = f"http://127.0.0.1:{server.server_port}"
        root = tmp_path / "local"
        try:
            assert cli.main(["pair", url, store.issue_code()], backup_root=root) == 0
            original = load_enrollment(url)
            # Seven days or fewer left, as the Mac saved it: rotation is due at once.
            item = ("openswap", pairing.account_name(url))
            saved = json.loads(keychain[item])
            saved["expires_at"] = (datetime.now(timezone.utc) + timedelta(days=6)).isoformat()
            keychain[item] = json.dumps(saved)
            update_worker_settings(root, enabled=True)
            runtime = WorkerRuntime(root, adapter=FakeAdapter(),
                                    account_identity=stable_account_identity("codex", "synthetic-rotation"))

            class DroppingTransport(Transport):
                calls, failures = [], []

                def request(self, operation, data):
                    self.calls.append(operation)
                    try:
                        response = super().request(operation, data)
                    except ProtocolError as exc:
                        self.failures.append((operation, exc.code))
                        raise
                    if operation == "rotate_key":
                        if not lost:
                            lost.append(response["device_key"])
                            raise ProtocolError("service_unavailable", 503)  # the answer never arrives
                        delivered.append(response["device_key"])
                    return response
            clients = []

            def factory(runtime, origin, key, *, worker_id=""):
                clients.append(RemoteClient(runtime, origin, key, worker_id=worker_id,
                                            transport=DroppingTransport(origin, key)))
                return clients[-1]
            configured = ConfiguredRemote(runtime, client_factory=factory)

            def tick_online():
                configured.tick()
                assert client.state == "online", DroppingTransport.failures

            configured.tick()
            client = configured.client
            epoch = client.worker_epoch
            assert client.state == "online" and store.capabilities(original.worker_id) == list(WORKER_FEATURES)
            assert lost and json.loads(keychain[item])["device_key"] == original.device_key
            tick_online()  # the old key still works
            client._rotation_retry_at -= ROTATION_BACKOFF_SECONDS  # an hour later
            configured.tick()
            assert delivered and load_enrollment(url).device_key == delivered[0] == client.transport.key
            with pytest.raises(ProtocolError, match="unauthorized"):
                Transport(url, lost[0]).request("heartbeat", {"worker_epoch": epoch})
            tick_online()  # the first request with the new key promotes it
            assert configured.client is client and len(clients) == 1
            assert client.worker_epoch == epoch and DroppingTransport.calls.count("register") == 1
            # A straggler with the old key is still inside the 2-minute grace.
            Transport(url, original.device_key).request("heartbeat", {"worker_epoch": epoch})
            # The new key runs jobs end to end.
            capsys.readouterr()
            assert cli.main(["submit-test", "--url", url, "--task", "After rotation", "--workspace-id", "research",
                             "--runtime-limit", "60", "--expires-in", "600",
                             "--i-understand-this-is-a-test-tool"], backup_root=root) == 0
            job_id = json.loads(capsys.readouterr().out)["job_id"]
            tick_online()
            assert runtime.reconcile_once().state == JobState.SUCCEEDED
            tick_online()
            assert Transport(url, delivered[0]).request("job", {"job_id": job_id})["state"] == "succeeded"
        finally:
            server.shutdown()
            serving.join(WAIT)
            assert not serving.is_alive()


def _paired_store(tmp_path):
    """A reference store with one paired, registered and online worker, without sockets."""
    store = ControlStore(tmp_path / "service" / "db")
    root = tmp_path / "local"
    url = "http://127.0.0.1:8765"
    pairing.pair(root, url, store.issue_code(), transport=StoreTransport(store, None))
    transport = StoreTransport(store, load_enrollment(url).device_key)
    transport.request("register", {})
    transport.request("heartbeat", {"worker_epoch": 1})
    return store, root, url, transport


def _arguments(url, **overrides):
    return {"url": url, "task": "Retry synthetic test", "workspace_id": "research",
            "runtime_limit": 60.0, "expires_in": 600.0, "acknowledged": True, **overrides}


def test_submit_test_retry_with_the_same_key_returns_the_same_job(tmp_path, keychain):
    store, root, url, transport = _paired_store(tmp_path)
    expires_at = stamp(datetime.now(timezone.utc) + timedelta(seconds=600))
    same = dict(_arguments(url, expires_in=None, expires_at=expires_at), idempotency_key="retry-me")
    transport.drop_response = "submit"  # the service committed, the response was lost
    with pytest.raises(ProtocolError, match="service_unavailable"):
        submit_test(root, **same, transport=transport)
    retried = submit_test(root, **same, transport=transport)
    assert retried["state"] == "queued"
    assert submit_test(root, **same, transport=transport) == retried
    with closing(store.connect()) as db:
        assert [row[0] for row in db.execute("SELECT id FROM jobs")] == [retried["job_id"]]
    # A changed payload under the same key is a conflict, not a second job; a
    # relative expiry is such a change, which is why the retry must be absolute.
    with pytest.raises(ProtocolError, match="idempotency_conflict"):
        submit_test(root, **{**same, "task": "Different task"}, transport=transport)
    with pytest.raises(ProtocolError, match="idempotency_conflict"):
        submit_test(root, **_arguments(url), idempotency_key="retry-me", transport=transport)
    assert submit_test(root, **_arguments(url), transport=transport)["job_id"] != retried["job_id"]


@pytest.mark.parametrize("kwargs", [{}, {"expires_in": 60, "expires_at": "2030-01-01T00:00:00Z"},
                                    {"expires_at": "yesterday"}, {"expires_at": "2000-01-01T00:00:00Z"},
                                    {"expires_at": "2999-01-01T00:00:00Z"}, {"expires_at": "2030-01-01 00:00:00Z"},
                                    {"expires_in": float("nan")}, {"expires_in": 0}, {"expires_in": 86401}])
def test_resolve_expiry_requires_exactly_one_bounded_form(kwargs):
    with pytest.raises(ProtocolError, match="invalid_request"):
        resolve_expiry(**kwargs)


def test_resolve_expiry_allows_any_past_expiry_for_a_retry_but_still_caps_the_future():
    long_ago = datetime(2000, 1, 1, tzinfo=timezone.utc)
    assert resolve_expiry(expires_at=long_ago, allow_past=True) == long_ago
    with pytest.raises(ProtocolError, match="invalid_request"):
        resolve_expiry(expires_at="2999-01-01T00:00:00Z", allow_past=True)


def test_resolve_expiry_round_trips_the_printed_stamp():
    later = resolve_expiry(expires_in=600)
    assert resolve_expiry(expires_at=stamp(later)) == later


def test_submit_test_cli_prints_the_key_to_reuse_on_failure(tmp_path, keychain, monkeypatch, capsys):
    store, root, url, transport = _paired_store(tmp_path)
    transport.unreachable = True
    monkeypatch.setattr(submit_test_module, "Transport", lambda *_: transport)
    arguments = ["submit-test", "--url", url, "--task", "test", "--workspace-id", "research",
                 "--runtime-limit", "60", "--expires-in", "600", "--i-understand-this-is-a-test-tool"]
    assert cli.main([*arguments, "--idempotency-key", "keep-this-key"], backup_root=root) == 1
    err = capsys.readouterr().err
    assert "service_unavailable" in err and "--idempotency-key=keep-this-key --expires-at=" in err
    assert cli.main(arguments, backup_root=root) == 1
    hint = capsys.readouterr().err.split("Retry with ")[1].split(" to reuse")[0].split()
    assert [h.split("=", 1)[0] for h in hint] == ["--idempotency-key", "--expires-at"]
    generated, expires_at = (h.split("=", 1)[1] for h in hint)
    assert len(generated) == 32 and int(generated, 16) >= 0  # a fresh key was generated and printed
    # Retrying with the printed hint resends the identical submission.
    transport.unreachable = False
    retry = [a for a in arguments if a not in {"--expires-in", "600"}]
    assert cli.main([*retry, "--idempotency-key", generated, "--expires-at", expires_at], backup_root=root) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["state"] == "queued"
    assert cli.main([*retry, "--idempotency-key", generated, "--expires-at", expires_at], backup_root=root) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert [op for op, _ in transport.requests if op == "submit"].count("submit") == 4


@pytest.mark.parametrize("key", ["", "key\nline", "k" * 201])
def test_submit_test_rejects_invalid_idempotency_keys(tmp_path, keychain, key):
    store, root, url, transport = _paired_store(tmp_path)
    with pytest.raises(ProtocolError, match="invalid_request"):
        submit_test(root, **_arguments(url), idempotency_key=key, transport=transport)
    assert transport.calls == ["register", "heartbeat"]  # refused before any request


@pytest.mark.parametrize("response", [{}, {"job_id": "abc"}, {"job_id": "abc", "state": "bogus"},
                                      {"job_id": "", "state": "queued"}, {"job_id": 7, "state": "queued"},
                                      {"job_id": "abc", "state": "queued", "task": "echoed"}])
def test_submit_test_cli_rejects_malformed_responses(tmp_path, keychain, monkeypatch, capsys, response):
    monkeypatch.setattr(pairing, "Transport", lambda *_: PairTransport())
    assert cli.main(["pair", "http://localhost", "one-use"], backup_root=tmp_path) == 0
    class CannedTransport:
        def request(self, operation, data):
            return response
    monkeypatch.setattr(submit_test_module, "Transport", lambda *_: CannedTransport())
    capsys.readouterr()
    assert cli.main(["submit-test", "--url", "http://localhost", "--task", "test", "--workspace-id", "research",
                     "--runtime-limit", "60", "--expires-in", "60", "--i-understand-this-is-a-test-tool"],
                    backup_root=tmp_path) == 1
    captured = capsys.readouterr()
    assert "invalid_response" in captured.err and captured.out == ""  # nothing untrusted is echoed


def test_submit_test_cli_surfaces_queue_full_over_http(tmp_path, keychain, capsys):
    store = ControlStore(tmp_path / "service" / "db")
    with make_server(store, port=0) as server:
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        serving.start()
        url = f"http://127.0.0.1:{server.server_port}"
        root = tmp_path / "local"
        try:
            assert cli.main(["pair", url, store.issue_code()], backup_root=root) == 0
            enrollment = load_enrollment(url)
            transport = Transport(url, enrollment.device_key)
            transport.request("register", {})
            expires = datetime.now(timezone.utc) + timedelta(seconds=600)
            # Heartbeat before every submit: the store runs on the real clock, and
            # a slow runner can spend the whole offline window filling the queue.
            for index in range(20):  # the reference queue limit per worker
                transport.request("heartbeat", {"worker_epoch": 1})
                job = JobSubmission(f"fill-{index}", "codex", "Fill", "research", "research", expires, 60)
                transport.request("submit", Submission(enrollment.worker_id, job).to_dict())
            transport.request("heartbeat", {"worker_epoch": 1})
            assert cli.main(["submit-test", "--url", url, "--task", "One too many", "--workspace-id", "research",
                             "--runtime-limit", "60", "--expires-in", "600", "--idempotency-key", "overflow",
                             "--i-understand-this-is-a-test-tool"], backup_root=root) == 1
            err = capsys.readouterr().err
            assert "queue_full" in err and "service_unavailable" not in err and "--idempotency-key=overflow" in err
        finally:
            server.shutdown()
            serving.join(WAIT)
            assert not serving.is_alive()


def test_https_transport_uses_truststore_even_with_uppercase_scheme(monkeypatch):
    import ssl
    import truststore
    calls = []
    def context(protocol):
        calls.append(protocol)
        return ssl.SSLContext(protocol)
    monkeypatch.setattr(truststore, "SSLContext", context)
    transport = Transport("HTTPS://control.example")
    assert transport.url == "https://control.example"
    assert calls == [ssl.PROTOCOL_TLS_CLIENT]


def test_submit_test_retry_after_the_original_expiry_returns_the_original_job(tmp_path, keychain):
    """An explicit key with an explicit expiry is a retry: the payload goes out as it was,
    and the service's idempotent replay (which precedes its expiry validation) answers."""
    ticks = [datetime.now(timezone.utc).timestamp() - 900]  # the service admitted the job 15 minutes ago
    store = ControlStore(tmp_path / "service" / "db", clock=lambda: ticks[0])
    root, url = tmp_path / "local", "http://127.0.0.1:8765"
    pairing.pair(root, url, store.issue_code(), transport=StoreTransport(store, None))
    transport = StoreTransport(store, load_enrollment(url).device_key)
    transport.request("register", {})
    transport.request("heartbeat", {"worker_epoch": 1})
    expires_at = stamp(datetime.now(timezone.utc) - timedelta(seconds=300))  # already past, locally
    same = dict(_arguments(url, expires_in=None, expires_at=expires_at), idempotency_key="late-retry")
    original = submit_test(root, **same, transport=transport)
    assert original["state"] == "queued"
    ticks[0] += 900  # the service's clock catches up: the job's expiry has passed there too
    transport.request("heartbeat", {"worker_epoch": 1})  # the worker is still live at the service
    retried = submit_test(root, **same, transport=transport)
    assert retried["job_id"] == original["job_id"]
    with closing(store.connect()) as db:
        assert [row[0] for row in db.execute("SELECT id FROM jobs")] == [original["job_id"]]
    # Without an explicit key the local check still refuses a past expiry before any request.
    before = len(transport.calls)
    with pytest.raises(ProtocolError, match="invalid_request"):
        submit_test(root, **_arguments(url, expires_in=None, expires_at=expires_at), transport=transport)
    assert len(transport.calls) == before
    # A new key with a past expiry reaches the service, which refuses it; nothing was admitted.
    with pytest.raises(ProtocolError, match="invalid_request"):
        submit_test(root, **{**same, "idempotency_key": "fresh-key"}, transport=transport)
    with closing(store.connect()) as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


def test_submit_test_cli_shell_quotes_the_retry_hint(tmp_path, keychain, monkeypatch, capsys):
    import shlex
    store, root, url, transport = _paired_store(tmp_path)
    transport.unreachable = True
    monkeypatch.setattr(submit_test_module, "Transport", lambda *_: transport)
    arguments = ["submit-test", "--url", url, "--task", "test", "--workspace-id", "research",
                 "--runtime-limit", "60", "--expires-in", "600", "--i-understand-this-is-a-test-tool",
                 "--idempotency-key", "keep this key"]
    assert cli.main(arguments, backup_root=root) == 1
    err = capsys.readouterr().err
    assert "--idempotency-key='keep this key' --expires-at=" in err
    hint = shlex.split(err.split("Retry with ")[1].split(" to reuse")[0])
    assert hint[0] == "--idempotency-key=keep this key" and hint[1].startswith("--expires-at=")
    transport.unreachable = False
    retry = [a for a in arguments if a not in {"--expires-in", "600", "--idempotency-key", "keep this key"}]
    assert cli.main([*retry, *hint], backup_root=root) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "queued"


def test_submit_test_retry_days_after_the_original_expiry_returns_the_original_job(tmp_path, keychain):
    ticks = [datetime.now(timezone.utc).timestamp() - 3 * 86400]  # accepted three days ago
    store = ControlStore(tmp_path / "service" / "db", clock=lambda: ticks[0])
    root, url = tmp_path / "local", "http://127.0.0.1:8765"
    pairing.pair(root, url, store.issue_code(), transport=StoreTransport(store, None))
    transport = StoreTransport(store, load_enrollment(url).device_key)
    transport.request("register", {})
    transport.request("heartbeat", {"worker_epoch": 1})
    expires_at = stamp(datetime.fromtimestamp(ticks[0] + 600, timezone.utc))
    same = dict(_arguments(url, expires_in=None, expires_at=expires_at), idempotency_key="old-retry")
    original = submit_test(root, **same, transport=transport)  # service time: expiry still ahead
    ticks[0] = datetime.now(timezone.utc).timestamp()
    transport.request("heartbeat", {"worker_epoch": 1})
    assert submit_test(root, **same, transport=transport)["job_id"] == original["job_id"]


def test_submit_test_retry_hint_keeps_a_dash_prefixed_key(tmp_path, keychain, monkeypatch, capsys):
    import shlex
    store, root, url, transport = _paired_store(tmp_path)
    transport.unreachable = True
    monkeypatch.setattr(submit_test_module, "Transport", lambda *_: transport)
    base = ["submit-test", "--url", url, "--task", "test", "--workspace-id", "research",
            "--runtime-limit", "60", "--i-understand-this-is-a-test-tool"]
    assert cli.main([*base, "--expires-in", "600", "--idempotency-key=-retry"], backup_root=root) == 1
    hint = shlex.split(capsys.readouterr().err.split("Retry with ")[1].split(" to reuse")[0])
    assert hint[0] == "--idempotency-key=-retry"
    transport.unreachable = False
    assert cli.main([*base, *hint], backup_root=root) == 0
