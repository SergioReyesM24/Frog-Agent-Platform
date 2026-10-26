import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx
import pytest
from pydantic import ValidationError

from app.environments import DemoEnvironmentObserver, DemoEnvironmentRequest
from app.storage.persistence import RunStore

SHA = "a" * 40
OTHER_SHA = "b" * 40


@pytest.fixture
def demo():
    state = {"payload": {"ready": True, "commit_sha": SHA}, "code": 200, "requests": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"] += 1
            self.send_response(state["code"])
            self.send_header("Location", "http://example.invalid/forbidden")
            self.end_headers()
            payload = state["payload"]
            self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_port}/deployment"
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def context(tmp_path, demo):
    state, endpoint = demo
    store = RunStore(tmp_path / "runs.db")
    now = [1000.0]
    observer = DemoEnvironmentObserver(store, clock=lambda: now[0])
    request = DemoEnvironmentRequest(repository="controlled-demo", expected_sha=SHA,
                                     endpoint=endpoint, cleanup_owner="demo-operator")
    observer.ensure("attempt-1", request)
    yield observer, store, now, request, state
    store.close()


def test_readiness_and_revision_are_durable_and_expire(context):
    observer, store, now, request, state = context
    state["payload"]["ready"] = False
    assert observer.check("attempt-1")["snapshot"]["status"] == "PREPARING"
    state["payload"]["ready"] = True
    row = observer.check("attempt-1")
    assert row["snapshot"]["status"] == "READY"
    assert row["snapshot"]["deployed_sha"] == request.expected_sha
    assert row["request"]["cleanup_owner"] == "demo-operator"
    now[0] += 300
    row = observer.check("attempt-1")
    assert row["snapshot"]["status"] == "EXPIRED"
    assert observer.check("attempt-1") == row
    assert store.get_environment_observation("attempt-1") == row


@pytest.mark.parametrize("payload,reason", [
    ({"ready": True, "commit_sha": OTHER_SHA}, "SHA_MISMATCH"),
    ({"ready": True}, "UNVERIFIABLE_REVISION"),
    ({"ready": True, "commit_sha": "main"}, "UNVERIFIABLE_REVISION"),
    ({"ready": True, "commit_sha": SHA[:12]}, "UNVERIFIABLE_REVISION"),
    ({"ready": "true", "commit_sha": SHA}, "UNVERIFIABLE_READINESS"),
    ([], "UNVERIFIABLE_REVISION"),
    (b"not json", "UNVERIFIABLE_REVISION"),
    (b"x" * 4097, "UNVERIFIABLE_REVISION"),
])
def test_untrusted_or_discordant_response_cannot_accredit(context, payload, reason):
    observer, _, _, _, state = context
    state["payload"] = payload
    row = observer.check("attempt-1")
    assert row["snapshot"]["status"] == "FAILED"
    assert row["snapshot"]["reason"] == reason
    state["payload"] = {"ready": True, "commit_sha": SHA}
    assert observer.check("attempt-1") == row


def test_moved_branch_at_same_url_invalidates_ready(context):
    observer, _, _, _, state = context
    assert observer.check("attempt-1")["snapshot"]["status"] == "READY"
    state["payload"]["commit_sha"] = OTHER_SHA
    assert observer.check("attempt-1")["snapshot"]["reason"] == "SHA_MISMATCH"


@pytest.mark.parametrize("code", [301, 302, 401, 404])
def test_redirects_and_unverifiable_http_status_fail_closed(context, code):
    observer, _, _, _, state = context
    state["code"] = code
    assert observer.check("attempt-1")["snapshot"]["status"] == "FAILED"
    assert state["requests"] == 1


def test_transient_unavailability_and_absolute_timeout(context):
    observer, _, now, _, state = context
    state["code"] = 503
    assert observer.check("attempt-1")["snapshot"]["status"] == "PREPARING"
    now[0] += 30
    row = observer.check("attempt-1")
    assert row["snapshot"]["status"] == "TIMED_OUT"
    assert state["requests"] == 1
    state["code"] = 200
    assert observer.check("attempt-1") == row


def test_expiry_without_ever_becoming_ready(context):
    observer, _, now, _, state = context
    now[0] += 301
    assert observer.check("attempt-1")["snapshot"]["status"] == "EXPIRED"
    assert state["requests"] == 0


def test_lost_readiness_invalidates_ready(context):
    observer, _, _, _, state = context
    observer.check("attempt-1")
    state["payload"]["ready"] = False
    assert observer.check("attempt-1")["snapshot"]["reason"] == "AVAILABILITY_LOST"


@pytest.mark.parametrize("elapsed,status", [(30, "TIMED_OUT"), (300, "EXPIRED")])
def test_success_received_after_deadline_cannot_become_ready(context, elapsed, status):
    observer, _, now, _, _ = context

    def late_probe(*args):
        now[0] += elapsed
        return "READY", None, SHA

    with patch.object(observer, "_probe", side_effect=late_probe):
        assert observer.check("attempt-1")["snapshot"]["status"] == status


def test_success_then_persistence_failure_restarts_without_duplicate(tmp_path, context):
    observer, store, now, request, state = context
    original = store.get_environment_observation("attempt-1")
    with (
        patch.object(store, "advance_environment_observation", side_effect=RuntimeError("DB unavailable")),
        pytest.raises(RuntimeError, match="DB unavailable"),
    ):
        observer.check("attempt-1")
    assert store.get_environment_observation("attempt-1") == original
    store.close()
    reopened = RunStore(tmp_path / "runs.db")
    try:
        recovered = DemoEnvironmentObserver(reopened, clock=lambda: now[0])
        assert recovered.ensure("attempt-1", request) == original
        row = recovered.check("attempt-1")
        assert row["snapshot"]["status"] == "READY"
        assert row["snapshot"]["deadline_at"] == original["snapshot"]["deadline_at"]
        assert state["requests"] == 2  # two reads of the same server, no deployment operations
        assert recovered.ensure("attempt-1", request) == row
        with pytest.raises(ValueError, match="another request"):
            recovered.ensure("attempt-1", request.model_copy(update={"expected_sha": OTHER_SHA}))
        with reopened._engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT count(*) FROM environment_observations").scalar_one() == 1
    finally:
        reopened.close()


def test_stale_poll_cannot_overwrite_expiry(context):
    observer, store, now, _, _ = context
    stale = store.get_environment_observation("attempt-1")
    now[0] += 300
    expired = observer.check("attempt-1")
    store.advance_environment_observation("attempt-1", stale["version"], {"status": "READY"})
    assert store.get_environment_observation("attempt-1") == expired


def test_concurrent_admission_keeps_one_attempt_and_original_deadline(context):
    observer, store, _, request, _ = context
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(lambda _: observer.ensure("simultaneous", request), range(2)))
    assert rows[0] == rows[1] == store.get_environment_observation("simultaneous")


def test_transport_timeout_cannot_accredit_and_eventually_times_out(context):
    observer, _, now, _, _ = context
    with patch("app.environments.httpx.Client.stream", side_effect=httpx.ReadTimeout("timeout")):
        assert observer.check("attempt-1")["snapshot"]["status"] == "PREPARING"
        now[0] += 30
        assert observer.check("attempt-1")["snapshot"]["status"] == "TIMED_OUT"


@pytest.mark.parametrize("endpoint", [
    "https://127.0.0.1:80/deployment", "http://localhost:80/deployment",
    "http://example.com:80/deployment", "http://169.254.169.254:80/deployment",
    "http://127.0.0.1:80/other", "http://127.0.0.1:80/deployment?url=x",
    "http://user:secret@127.0.0.1:80/deployment", "http://127.0.0.1/deployment",
])
def test_endpoint_allowlist(endpoint):
    with pytest.raises(ValidationError):
        DemoEnvironmentRequest(repository="demo", expected_sha=SHA, endpoint=endpoint, cleanup_owner="operator")


@pytest.mark.parametrize("sha", ["main", "v1", "a" * 12, "A" * 40, "z" * 40])
def test_expected_revision_is_immutable(sha):
    with pytest.raises(ValidationError):
        DemoEnvironmentRequest(repository="demo", expected_sha=sha,
                               endpoint="http://127.0.0.1:8765/deployment", cleanup_owner="operator")
