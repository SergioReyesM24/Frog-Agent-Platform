import json

from fastapi.testclient import TestClient

from app.web import documentation
from app.web.server import create_app
from tests.web.test_native_task_api import _NativeTasks


def test_bundled_documentation_available_without_native_or_credentials():
    client = TestClient(create_app())
    assert client.get("/docs").status_code == 200
    value = client.get("/api/documentation/native-tasks").json()
    assert value["native_enabled"] is False
    assert value["contract_version"] == "1"
    assert len(value["document_sha256"]) == 64
    assert "Idempotency-Key" in value["markdown"]
    assert value["request_schema"]["additionalProperties"] is False
    assert client.get("/api/documentation/native-tasks/openapi.json").status_code == 409


def test_openapi_only_describes_installed_public_native_routes():
    client = TestClient(create_app(native_tasks=_NativeTasks()))
    value = client.get("/api/documentation/native-tasks/openapi.json").json()
    assert value["security"] == [{"NativeBearer": []}, {"FrogSession": []}]
    assert "/frog/tasks" in value["paths"]
    assert "/frog/tasks/options" in value["paths"]
    assert "/frog/executions/{execution_id}/cancel" in value["paths"]
    assert not any(path.startswith("/runtime/") for path in value["paths"])
    post = value["paths"]["/frog/tasks"]["post"]
    assert post["parameters"][0]["name"] == "Idempotency-Key"
    assert post["requestBody"]["content"]["application/json"]["schema"]["required"] == ["title", "instructions", "repository", "workflow"]
    assert "client-secret" not in json.dumps(value)


def test_documentation_reports_the_selected_runtime_without_enabling_native_admission():
    client = TestClient(create_app(task_runtime_backend="kubernetes"))
    value = client.get("/api/documentation/native-tasks").json()
    assert value["task_runtime_backend"] == "kubernetes"
    assert value["native_enabled"] is False
    assert "Credenciales y configuración avanzada" in value["markdown"]
    assert "Kubernetes/EKS" in value["markdown"]


def test_export_identity_survives_without_git_and_unknown_is_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(documentation, "PROJECT_ROOT", tmp_path)
    documentation.repository_version.cache_clear()
    try:
        assert documentation.repository_version()["revision"] is None
        (tmp_path / "app").mkdir()
        (tmp_path / "app/build-info.json").write_text(json.dumps({"source_revision": "a" * 40}))
        documentation.repository_version.cache_clear()
        assert documentation.repository_version() == {"revision": "a" * 40, "source": "export", "modified": False}
    finally:
        documentation.repository_version.cache_clear()
