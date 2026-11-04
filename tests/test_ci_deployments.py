from datetime import UTC, datetime, timedelta
from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.evaluations.deployments import DeploymentNotification, validate_ci_credentials
from app.evaluations.models import EvaluationEnvironment, EvaluationInput, check_deployment
from app.evaluations.service import ChangeEvaluations
from app.web.change_evaluations import change_evaluations_router
from tests.test_change_evaluations import service, request, SHA, report

TOKEN = "test-ci-credential-exclusive-0123456789"


def setup_ci(instance):
    instance.actions.configuration["repositories"]["app"]["evaluation"]["environments"]["candidate"] = {
        "ci": {"token_env": "FROG_DEPLOYMENT_TEST_TOKEN", "url_templates": ["https://pr-{pull_request}.example.test"]}}
    instance._environment["FROG_DEPLOYMENT_TEST_TOKEN"] = TOKEN


def notification(**updates):
    now = datetime.now(UTC)
    return DeploymentNotification.model_validate({"repository": "app", "environment": "candidate",
        "pull_request": 3, "head_sha": SHA, "deployment_id": "pipeline-1",
        "url": "https://pr-3.example.test", "image_digest": "sha256:" + "a" * 64,
        "deployed_at": now.isoformat(), "expires_at": (now + timedelta(minutes=15)).isoformat(), **updates})


def test_ci_waits_durably_then_binds_once_without_changing_admission(service):
    instance, jobs, snapshot, check = service
    setup_ci(instance)
    body = request()
    first = instance.request(body)
    assert first["status"] == "WAITING_FOR_DEPLOYMENT"
    original = instance.store.get(body.id)
    instance.advance(body.id)
    assert not jobs
    callback = notification()
    result = instance.notify_deployment(callback, TOKEN)
    assert instance.notify_deployment(callback, TOKEN) == result
    instance.advance(body.id)
    bound = instance.detail(body.id)
    assert bound["status"] == "WAITING_FOR_ENVIRONMENT"
    assert bound["input"]["environment"]["url"] == callback.url
    assert bound["input"]["environment"]["ci"] is None
    assert bound["deadline"] == first["deadline"]
    assert instance.store.get(body.id)["snapshot"] == original["snapshot"]
    instance.advance(body.id)
    assert len(jobs) == 1
    assert "FROG_DEPLOYMENT_TEST_TOKEN" not in jobs[body.id]["evaluation"].__str__()
    jobs[body.id].update(status="SUCCESS", report=report())
    instance.advance(body.id)
    assert instance.detail(body.id)["outcome"] == "PASS"


def test_ci_identity_does_not_probe_application_metadata(service, monkeypatch):
    instance, *_ = service
    setup_ci(instance)
    body = request()
    instance.request(body)
    instance.notify_deployment(notification(), TOKEN)
    instance.advance(body.id)
    resolved = EvaluationInput.model_validate(instance.detail(body.id)["input"])
    monkeypatch.setattr("app.evaluations.models.httpx.Client", lambda **kw: pytest.fail("CI must not require /deployment"))
    assert check_deployment(resolved)["verified_by"] == "ci"


@pytest.mark.parametrize("change", [{"url": "http://169.254.169.254"}, {"url": "https://pr-3.example.test.evil/"}, {"url": "https://pr-4.example.test"}, {"url": "https://pr-3.example.test/path"}])
def test_ci_rejects_destinations_outside_exact_template(service, change):
    instance, *_ = service
    setup_ci(instance)
    with pytest.raises(ValueError, match="plantillas"):
        instance.notify_deployment(notification(**change), TOKEN)


def test_ci_credential_is_scoped_and_replay_cannot_replace_payload(service):
    instance, *_ = service
    setup_ci(instance)
    callback = notification()
    with pytest.raises(PermissionError):
        instance.notify_deployment(callback, "administrator-or-other-token")
    with pytest.raises(PermissionError):
        instance.notify_deployment(callback.model_copy(update={"environment": "other"}), TOKEN)
    instance.notify_deployment(callback, TOKEN)
    with pytest.raises(ValueError, match="otro contenido"):
        instance.notify_deployment(callback.model_copy(update={"image_digest": "sha256:" + "b" * 64}), TOKEN)


def test_replacement_invalidates_historical_result_and_delayed_events_do_not_reactivate(service):
    instance, jobs, *_ = service
    setup_ci(instance)
    body = request()
    instance.request(body)
    callback = notification(deployed_at=(datetime.now(UTC) - timedelta(seconds=30)).isoformat())
    old = instance.notify_deployment(callback, TOKEN)
    instance.advance(body.id)
    instance.advance(body.id)
    jobs[body.id].update(status="SUCCESS", report=report())
    instance.advance(body.id)
    replacement = notification(deployment_id="pipeline-2", head_sha="b" * 40)
    new = instance.notify_deployment(replacement, TOKEN)
    assert instance.detail(body.id)["status"] == "STALE"
    assert instance.store.get_deployment(old["id"])["status"] == "SUPERSEDED"
    delayed = callback.model_copy(update={"deployment_id": "pipeline-late"})
    assert instance.notify_deployment(delayed, TOKEN)["status"] == "SUPERSEDED"
    assert instance.store.get_deployment(new["id"])["status"] == "ACTIVE"
    assert instance.notify_deployment(callback, TOKEN)["status"] == "SUPERSEDED"


def test_wrong_sha_never_starts_and_expired_wait_cannot_be_extended(service, monkeypatch):
    import app.evaluations.service as module
    instance, jobs, *_ = service
    setup_ci(instance)
    body = request()
    first = instance.request(body)
    instance.notify_deployment(notification(head_sha="b" * 40), TOKEN)
    instance.advance(body.id)
    assert not jobs
    deadline = datetime.fromisoformat(first["deadline"])
    monkeypatch.setattr(module, "_now", lambda: deadline + timedelta(seconds=1))
    instance.advance(body.id)
    assert instance.detail(body.id)["status"] == "FAILED"
    assert instance.detail(body.id)["deadline"] == first["deadline"]
    assert not jobs


def test_callback_uses_ci_bearer_without_admin_cookie_fallback(service):
    instance, *_ = service
    setup_ci(instance)
    app = FastAPI()
    app.include_router(change_evaluations_router(instance))
    with TestClient(app) as client:
        body = notification().model_dump()
        assert client.post("/api/change-evaluations/deployments", json=body).status_code == 401
        response = client.post("/api/change-evaluations/deployments", json=body, headers={"Authorization": "Bearer " + TOKEN})
        assert response.status_code == 202
        assert TOKEN not in response.text


def test_ci_keys_cannot_share_scope_or_other_secret_values(service):
    instance, *_ = service
    setup_ci(instance)
    config = instance.actions.configuration
    with pytest.raises(ValueError, match="32 caracteres"):
        validate_ci_credentials(config, {})
    with pytest.raises(ValueError, match="distinta"):
        validate_ci_credentials(config, {"FROG_DEPLOYMENT_TEST_TOKEN": TOKEN, "OPENAI_API_KEY": TOKEN})
    validate_ci_credentials(config, {"FROG_DEPLOYMENT_TEST_TOKEN": TOKEN})


@pytest.mark.parametrize("template", ["https://{head_sha.short}.test", "https://user:password@host/{pull_request}", "file:///tmp/{head_sha}"])
def test_ci_template_validation_rejects_format_access_and_credentials(template):
    with pytest.raises(ValueError):
        EvaluationEnvironment.model_validate({"ci": {"token_env": "FROG_DEPLOYMENT_TEST_TOKEN", "url_templates": [template]}})


def test_replaced_running_evaluation_still_imports_evidence_before_becoming_stale(service):
    instance, jobs, *_ = service
    setup_ci(instance)
    body = request()
    instance.request(body)
    instance.notify_deployment(notification(deployed_at=(datetime.now(UTC)-timedelta(seconds=30)).isoformat()), TOKEN)
    instance.advance(body.id)
    instance.advance(body.id)
    jobs[body.id]["status"] = "RUNNING"
    instance.notify_deployment(notification(deployment_id="newer", head_sha="b"*40), TOKEN)
    instance.advance(body.id)
    assert instance.detail(body.id)["status"] == "RUNNING"
    jobs[body.id].update(status="SUCCESS", report=report())
    instance.advance(body.id)
    result = instance.detail(body.id)
    assert result["status"] == "STALE"
    assert result["deployment_current"] is False
    assert result["report"]


def test_ci_credential_cannot_be_forwarded_to_task_analysis_or_review(tmp_path):
    from app.runtime.task_input import RemoteTaskInput, RemoteTaskSettings
    from app.repositories.remote_action import RemoteRepositoryActionRunner
    from app.reviews.remote import RemoteReviewRunner
    from tests.runtime.test_runner_protocol import execution_context
    _, spec, local = execution_context.__wrapped__(tmp_path)
    config={"repositories":{"app":{"evaluation":{"environments":{"candidate":{"ci":{"token_env":"FROG_DEPLOYMENT_TEST_TOKEN"}}}}}}}
    spec=spec.model_copy(update={"repository_url":"https://example.test/repo.git", "agent_provider":{"implementer":"codex_cli"}})
    local=local.model_copy(update={"credential_source":"none"})
    settings=RemoteTaskSettings(environment=["FROG_DEPLOYMENT_TEST_TOKEN"])
    with pytest.raises(ValueError,match="control-plane credentials"):
        RemoteTaskInput(config,settings,{"OPENAI_API_KEY":"agent", "FROG_DEPLOYMENT_TEST_TOKEN":TOKEN}).validate(spec,local)
    for cls in [RemoteRepositoryActionRunner,RemoteReviewRunner]:
        instance=object.__new__(cls)
        instance._configuration=config
        assert "FROG_DEPLOYMENT_TEST_TOKEN" in instance._protected_credential_names()


def test_repository_form_saves_encrypted_ci_key_atomically_and_rejects_stale_edits(tmp_path, monkeypatch):
    from app.product_configuration import ProductConfiguration, initialize_product_configuration
    monkeypatch.setenv("FROG_CONFIGURATION_MODE", "database")
    path = tmp_path / "config.json"
    initialize_product_configuration(path)
    product = ProductConfiguration(path)
    configuration = {"workspace_root": str(tmp_path / "workspaces"), "agents": {"investigator": {"backend": "codex_cli"}},
        "repositories": {"app": {"url": "https://example.test/app.git", "local_path": str(tmp_path / "app"), "base_branch": "main"}}}
    try:
        product.save(configuration, {})
        app = FastAPI()
        app.state.configuration_path = path
        app.include_router(change_evaluations_router(object()))
        with TestClient(app, headers={"Authorization": "Bearer " + product.admin_token()}) as client:
            endpoint = "/api/change-evaluations/configuration"
            read = client.get(endpoint, params={"repository": "app"}).json()
            body = {"repository": "app", "environment": "preview", "automation": {"trigger": "pull_request", "environment": "preview"},
                "target": {"agent": "investigator", "ci": {"token_env": "FROG_DEPLOYMENT_TEST_TOKEN", "url_templates": ["https://pr-{pull_request}.example.test"]}},
                "credential": TOKEN}
            assert client.put(endpoint, json=body).status_code == 428
            headers = {"If-Match": str(read["revision"])}
            assert client.put(endpoint, json=body, headers=headers).status_code == 200
            assert product.secret("FROG_DEPLOYMENT_TEST_TOKEN") == TOKEN
            assert TOKEN not in str(product.store.get_product_configuration())
            assert product.editable_configuration()["repositories"]["app"]["base_branch"] == "main"
            latest = client.get(endpoint, params={"repository": "app"}).json()
            assert latest["credential_configured"] == {"preview": True}
            assert TOKEN not in str(latest)
            assert client.put(endpoint, json=body, headers=headers).status_code == 409
            body["credential"] = "short"
            assert client.put(endpoint, json=body, headers={"If-Match": str(latest["revision"])}).status_code == 400
            assert product.secret("FROG_DEPLOYMENT_TEST_TOKEN") == TOKEN
    finally:
        product.close()
