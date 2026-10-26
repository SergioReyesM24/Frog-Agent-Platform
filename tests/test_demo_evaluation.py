import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app.demo_evaluation import compare_demo_results, evaluate_demo
from app.environments import DemoEnvironmentObserver, DemoEnvironmentRequest
from app.run_registry import RunRegistry
from app.storage.persistence import RunStore
from app.web.server import create_app

SHA = "a" * 40


@pytest.fixture
def evaluation(tmp_path):
    store = RunStore(tmp_path / "runs.db")
    request = DemoEnvironmentRequest(repository="demo", expected_sha=SHA,
                                     endpoint="http://127.0.0.1:8765/deployment", cleanup_owner="operator")
    DemoEnvironmentObserver(store).ensure("environment", request)

    def response(url, timeout):
        query = parse_qs(urlsplit(url).query)
        oracle = {("2", "3"): 5, ("0", "0"): 0, ("-2", "-3"): -5, ("-2", "3"): 1}
        return {"ready": True, "commit_sha": SHA,
                "total": oracle[(query["left"][0], query["right"][0])]}

    with (
        patch.object(DemoEnvironmentObserver, "_probe", return_value=("READY", None, SHA)),
        patch("app.demo_evaluation.read_demo_json", side_effect=response) as probe,
    ):
        yield store, probe, response
    store.close()


def test_pass_is_durable_idempotent_and_informational(evaluation):
    store, probe, _ = evaluation
    row = evaluate_demo(store, "acceptance", "environment")
    assert row["result"]["status"] == "PASS"
    assert row["result"]["passed"] == row["result"]["total"] == 4
    assert row["request"]["policy"] == "informational"
    assert evaluate_demo(store, "acceptance", "environment") == row
    assert probe.call_count == 4
    assert store.list_demo_evaluations() == [row]


@pytest.mark.parametrize("exception,status", [
    (httpx.ReadTimeout("private exception detail"), "TIMEOUT"),
    (httpx.ConnectError("private exception detail"), "INFRASTRUCTURE_FAILURE"),
    (ValueError("private exception detail"), "INCONCLUSIVE"),
])
def test_failures_are_distinct_redacted_and_never_pass(evaluation, exception, status):
    store, probe, _ = evaluation
    probe.side_effect = exception
    row = evaluate_demo(store, "failed", "environment")
    assert row["result"]["status"] == status
    assert "private exception detail" not in json.dumps(row)


@pytest.mark.parametrize("payload", [
    {"ready": True, "commit_sha": "b" * 40, "total": 5},
    {"ready": False, "commit_sha": SHA, "total": 5},
    {"ready": True, "commit_sha": SHA, "total": True},
    {"ready": True, "commit_sha": SHA, "total": "secret response"},
    [],
])
def test_untrusted_response_never_accredits(evaluation, payload):
    store, probe, _ = evaluation
    probe.side_effect = None
    probe.return_value = payload
    row = evaluate_demo(store, "untrusted", "environment")
    assert row["result"]["status"] == "INCONCLUSIVE"
    assert "secret response" not in json.dumps(row)


def test_functional_failure_and_comparisons(evaluation):
    store, probe, _ = evaluation
    candidate = evaluate_demo(store, "candidate", "environment")
    probe.side_effect = None
    probe.return_value = {"ready": True, "commit_sha": SHA, "total": 0}
    baseline = evaluate_demo(store, "baseline", "environment")
    assert baseline["result"]["status"] == "FUNCTIONAL_FAILURE"
    assert compare_demo_results(baseline, candidate)["verdict"] == "IMPROVEMENT"
    assert compare_demo_results(candidate, baseline)["verdict"] == "REGRESSION"
    probe.side_effect = httpx.ReadTimeout("timeout")
    unknown = evaluate_demo(store, "unknown", "environment")
    assert compare_demo_results(baseline, unknown)["verdict"] == "INCONCLUSIVE"
    candidate["request"]["suite_hash"] = "other configuration"
    with pytest.raises(ValueError, match="differs"):
        compare_demo_results(baseline, candidate)


def test_environment_must_be_verified_before_and_after(evaluation):
    store, _, _ = evaluation
    with patch.object(DemoEnvironmentObserver, "_probe", side_effect=[("READY", None, SHA), ("FAILED", "SHA_MISMATCH", "b" * 40)]):
        row = evaluate_demo(store, "revision-moved", "environment")
    assert row["result"]["status"] == "INCONCLUSIVE"


def test_persistence_failure_retries_only_same_reads(evaluation):
    store, probe, _ = evaluation
    with (
        patch.object(store, "finish_demo_evaluation", side_effect=RuntimeError("DB failed")),
        pytest.raises(RuntimeError),
    ):
        evaluate_demo(store, "same-attempt", "environment")
    assert store.get_demo_evaluation("same-attempt")["result"] is None
    assert evaluate_demo(store, "same-attempt", "environment")["result"]["status"] == "PASS"
    assert len(store.list_demo_evaluations()) == 1
    assert probe.call_count == 8


def test_expired_admission_budget_cannot_be_renewed(evaluation):
    store, probe, _ = evaluation
    with patch("app.storage.persistence._now", return_value="2000-01-01T00:00:00+00:00"):
        row = evaluate_demo(store, "expired-budget", "environment")
    assert row["result"]["status"] == "TIMEOUT"
    assert probe.call_count == 0
    assert evaluate_demo(store, "expired-budget", "environment") == row


def test_unready_environment_cannot_run_acceptance(evaluation):
    store, probe, _ = evaluation
    with patch.object(DemoEnvironmentObserver, "_probe", return_value=("FAILED", "SHA_MISMATCH", "b" * 40)):
        row = evaluate_demo(store, "unready", "environment")
    assert row["result"]["status"] == "INCONCLUSIVE"
    assert probe.call_count == 0


def test_local_dashboard_returns_historical_evidence_without_granting_approval(evaluation):
    store, _, _ = evaluation
    evaluate_demo(store, "accepted", "environment")
    with TestClient(create_app(RunRegistry(), store), client=("127.0.0.1", 50000)) as client:
        assert client.get("/evaluations").status_code == 200
        result = client.get("/api/evaluations/accepted").json()
        assert result["result"]["status"] == "PASS"
        assert result["historical"] is True
        assert result["approval_granted"] is False
        assert client.get("/api/evaluations/missing").status_code == 404
    with TestClient(create_app(RunRegistry(), store), client=("203.0.113.1", 50000)) as remote:
        assert remote.get("/api/evaluations").status_code == 403
