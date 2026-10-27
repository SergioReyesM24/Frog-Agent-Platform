import os
import threading
import time
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.product_configuration import (
    ProductConfiguration,
    initialize_product_configuration,
)
from app.web.activation import ConfigurationApplication
from app.web.server import create_app


@pytest.fixture
def installation(tmp_path):
    with patch.dict(os.environ):
        path = tmp_path / "config.json"
        initialize_product_configuration(path)
        product = ProductConfiguration(path)
        configuration = {
            "workspace_root": "old",
            "agent_runner": {"backend": "local"},
            "agents": {"implementer": {"backend": "codex_cli"}},
            "repositories": {
                "demo": {
                    "url": "https://git.example/demo.git",
                    "local_path": str(tmp_path / "demo"),
                    "base_branch": "main",
                }
            },
        }
        product.save(configuration, {"OPENAI_API_KEY": "old-test-key"})
        product.activate()
        try:
            yield (
                path,
                product,
                configuration,
                {"Authorization": "Bearer " + product.admin_token()},
            )
        finally:
            product.close()


class HeldWorker:
    def __init__(self, release=None):
        self.release = release
        self.started = threading.Event()
        self.finished = threading.Event()
        self.draining = threading.Event()
        self.stopped = threading.Event()
        self.observed = []
        self.running = False

    async def run(self):
        import asyncio

        self.running = True
        try:
            self.observed.append(os.environ.get("OPENAI_API_KEY"))
            self.started.set()
            if self.release is not None:
                await asyncio.to_thread(self.release.wait, 5)
                self.observed.append(os.environ.get("OPENAI_API_KEY"))
            self.finished.set()
            while not self.draining.is_set() and not self.stopped.is_set():
                await asyncio.sleep(0.01)
        finally:
            self.running = False

    def drain(self):
        self.draining.set()

    def stop(self):
        self.stopped.set()
        if self.release is not None:
            self.release.set()


def wait_status(client, state):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get("/api/setup/activation").json()
        if result["state"] == state:
            return result
        time.sleep(0.01)
    pytest.fail(f"Activation did not reach {state}")


def factory(path, worker, deliveries=None):
    application = create_app(setup_path=path, setup_mode=True, workers=(worker,))

    @application.post("/admit")
    def admit():
        return {"accepted": True}

    @application.put("/runtime/executions/sample/checkpoint")
    def checkpoint():
        if deliveries is not None:
            deliveries.append(True)
        return {"accepted": True}

    return application


def test_apply_drains_without_cancelling_and_retains_http_credentials_and_checkpoint_delivery(
    installation,
):
    path, product, configuration, headers = installation
    release = threading.Event()
    old_worker, new_worker = HeldWorker(release), HeldWorker()
    deliveries = []
    old = factory(path, old_worker, deliveries)
    builds = []

    def build():
        builds.append(True)
        return factory(path, new_worker)

    old.state.build_configuration = build
    host = ConfigurationApplication(old)
    try:
        with TestClient(host.application, headers=headers) as client:
            assert old_worker.started.wait(2)
            product.save(
                {**configuration, "workspace_root": "new"},
                {"OPENAI_API_KEY": "new-test-key"},
            )
            before = client.get("/api/setup/activation").json()["instance"]
            assert client.post("/api/setup/apply").status_code == 200
            assert client.post("/api/setup/apply").status_code == 200  # safe retry
            assert wait_status(client, "waiting")["instance"] == before
            assert client.get("/setup").status_code == 200
            blocked = client.post("/admit")
            assert blocked.status_code == 503
            assert blocked.headers["Retry-After"] == "2"
            assert (
                client.put(
                    "/api/setup/configuration", json={}, headers={"Authorization": ""}
                ).status_code
                == 401
            )
            assert (
                client.put(
                    "/api/setup/configuration",
                    json=configuration,
                    headers={"If-Match": "2"},
                ).status_code
                == 409
            )
            assert (
                client.put("/runtime/executions/sample/checkpoint", json={}).status_code
                == 200
            )
            assert deliveries == [True]
            assert product.configuration()["workspace_root"] == "old"
            assert os.environ["OPENAI_API_KEY"] == "old-test-key"
            assert not old_worker.stopped.is_set()
            release.set()
            assert wait_status(client, "active")["instance"] != before
            assert old_worker.observed == ["old-test-key", "old-test-key"]
            assert new_worker.started.wait(2)
            assert new_worker.observed == ["new-test-key"]
            assert product.configuration()["workspace_root"] == "new"
            assert product.describe()["activation_required"] is False
            assert client.post("/admit").status_code == 200
            assert len(builds) == 1
    finally:
        release.set()


@pytest.mark.parametrize("failure", ["build", "startup"])
def test_failed_composition_restores_active_sql_credentials_and_retains_draft_for_retry(
    installation, failure
):
    path, product, configuration, headers = installation
    old = factory(path, HeldWorker())
    builds = []

    def build():
        active = product.configuration()["workspace_root"]
        builds.append(active)
        if active == "bad":
            if failure == "build":
                raise ValueError("upstream-sensitive-key-should-not-appear")

            @asynccontextmanager
            async def broken_lifespan(_app):
                raise ValueError("upstream-sensitive-key-should-not-appear")
                yield

            application = factory(path, HeldWorker())
            application.router.lifespan_context = broken_lifespan
            return application
        return factory(path, HeldWorker())

    old.state.build_configuration = build
    host = ConfigurationApplication(old)
    with TestClient(host.application, headers=headers) as client:
        product.save(
            {**configuration, "workspace_root": "bad"},
            {"OPENAI_API_KEY": "bad-test-key"},
        )
        assert client.post("/api/setup/apply").status_code == 200
        status = wait_status(client, "failed")
        assert "upstream-sensitive" not in str(status)
        assert product.configuration()["workspace_root"] == "old"
        assert product.editable_configuration()["workspace_root"] == "bad"
        assert os.environ["OPENAI_API_KEY"] == "old-test-key"
        assert product.describe()["activation_required"] is True
        assert client.post("/admit").status_code == 200
        product.save(
            {**configuration, "workspace_root": "fixed"},
            {"OPENAI_API_KEY": "fixed-test-key"},
        )
        assert client.post("/api/setup/apply").status_code == 200
        wait_status(client, "active")
        assert os.environ["OPENAI_API_KEY"] == "fixed-test-key"
        assert builds == ["bad", "old", "fixed"]


def test_unrecovered_runtime_preserves_old_credentials_and_pending_draft(installation):
    path, product, configuration, headers = installation
    old = factory(path, HeldWorker())

    def validate():
        raise RuntimeError("Existing runtime still needs recovery")

    old.state.validate_drained_configuration = validate
    old.state.build_configuration = lambda: factory(path, HeldWorker())
    host = ConfigurationApplication(old)
    with TestClient(host.application, headers=headers) as client:
        product.save(
            {**configuration, "workspace_root": "pending"},
            {"OPENAI_API_KEY": "pending-test-key"},
        )
        client.post("/api/setup/apply")
        wait_status(client, "failed")
        assert product.configuration()["workspace_root"] == "old"
        assert product.editable_configuration()["workspace_root"] == "pending"
        assert os.environ["OPENAI_API_KEY"] == "old-test-key"
        assert client.post("/admit").status_code == 200


def test_revision_changed_outside_http_gate_is_not_silently_activated(installation):
    path, product, configuration, headers = installation
    release = threading.Event()
    old = factory(path, HeldWorker(release))
    old.state.build_configuration = lambda: factory(path, HeldWorker())
    host = ConfigurationApplication(old)
    try:
        with TestClient(host.application, headers=headers) as client:
            product.save({**configuration, "workspace_root": "requested"}, {})
            client.post("/api/setup/apply")
            wait_status(client, "waiting")
            product.save({**configuration, "workspace_root": "concurrent"}, {})
            release.set()
            wait_status(client, "failed")
            assert product.configuration()["workspace_root"] == "old"
            assert product.editable_configuration()["workspace_root"] == "concurrent"
    finally:
        release.set()


def test_shutdown_while_waiting_keeps_saved_revision_pending_and_stops_old_work_normally(
    installation,
):
    path, product, configuration, headers = installation
    old_worker = HeldWorker(threading.Event())
    old = factory(path, old_worker)
    builds = []
    old.state.build_configuration = lambda: builds.append(True)
    host = ConfigurationApplication(old)
    with TestClient(host.application, headers=headers) as client:
        assert old_worker.started.wait(2)
        product.save(
            {**configuration, "workspace_root": "new"},
            {"OPENAI_API_KEY": "new-test-key"},
        )
        client.post("/api/setup/apply")
        wait_status(client, "waiting")
    assert builds == []
    assert old_worker.stopped.is_set()
    assert old_worker.observed == ["old-test-key", "old-test-key"]
    assert product.configuration()["workspace_root"] == "old"
    assert product.describe()["activation_required"] is True
    # A process restart restores the active revision, not the pending draft.
    initialize_product_configuration(path)
    assert product.configuration()["workspace_root"] == "old"
    assert os.environ["OPENAI_API_KEY"] == "old-test-key"


def test_boot_uses_previous_active_composition_when_a_new_draft_is_saved(installation):
    from app.__main__ import run_application

    path, product, configuration, _ = installation
    product.save(
        {**configuration, "workspace_root": "new"}, {"OPENAI_API_KEY": "new-test-key"}
    )
    with (
        patch("app.__main__.run_server") as serve,
        patch("app.__main__.run_setup") as setup,
    ):
        run_application(path)
    serve.assert_called_once_with(path, None)
    setup.assert_not_called()
    assert product.configuration()["workspace_root"] == "old"
    assert product.describe()["activation_required"] is True
    assert os.environ["OPENAI_API_KEY"] == "old-test-key"


def test_inflight_read_keeps_old_resources_alive_until_response_finishes(installation):
    import asyncio

    path, product, configuration, headers = installation
    old = factory(path, HeldWorker())
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    old.state.close_configuration_resources = closed.set
    old.state.build_configuration = lambda: factory(path, HeldWorker())

    @old.get("/slow-read")
    async def slow_read():
        entered.set()
        await asyncio.to_thread(release.wait, 5)
        assert not closed.is_set()
        return {"generation": "old"}

    host = ConfigurationApplication(old)
    responses = []
    try:
        with TestClient(host.application, headers=headers) as client:
            reader = threading.Thread(
                target=lambda: responses.append(client.get("/slow-read"))
            )
            reader.start()
            assert entered.wait(2)
            product.save({**configuration, "workspace_root": "new"}, {})
            assert client.post("/api/setup/apply").status_code == 200
            wait_status(client, "applying")
            assert client.get("/setup").status_code == 200
            assert not closed.is_set()
            release.set()
            reader.join(2)
            wait_status(client, "active")
            assert responses[0].json() == {"generation": "old"}
            assert closed.is_set()
    finally:
        release.set()


def test_apply_waits_for_retained_interactive_sessions_as_well_as_workers(installation):
    path, product, configuration, headers = installation
    closed = threading.Event()

    class Sessions:
        async def cleanup_expired(self):
            pass

        def list_snapshots(self):
            return [{"active": not closed.is_set()}]

    old = create_app(
        setup_path=path,
        setup_mode=True,
        workspace_actions={("jira", "test"): Sessions()},
    )
    old.state.build_configuration = lambda: factory(path, HeldWorker())
    host = ConfigurationApplication(old)
    with TestClient(host.application, headers=headers) as client:
        product.save({**configuration, "workspace_root": "new"}, {})
        client.post("/api/setup/apply")
        wait_status(client, "waiting")
        assert client.get("/setup").status_code == 200
        assert product.configuration()["workspace_root"] == "old"
        closed.set()
        wait_status(client, "active")
        assert product.configuration()["workspace_root"] == "new"


def test_conversation_event_stream_yields_its_snapshot_then_retires_for_reconnection():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from app.web.conversations import conversation_router

    service = Mock()
    service.store.get_agent_conversation.return_value = {"executions": []}
    service.store.conversation_revision.return_value = 1
    service.snapshot.return_value = {"id": "session", "messages": []}
    router = conversation_router(service)
    endpoint = next(
        route.endpoint for route in router.routes if route.path.endswith("/events")
    )
    application = create_app()
    request = SimpleNamespace(
        app=application, is_disconnected=AsyncMock(return_value=False)
    )

    async def exercise():
        response = await endpoint("session", request)
        iterator = response.body_iterator
        assert "event: conversation" in await anext(iterator)
        application.state.configuration_retiring = True
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)
        service.store.conversation_revision.assert_called_once()

    asyncio.run(exercise())


def test_failed_sql_rollback_restores_process_credentials_and_keeps_only_administration(
    installation,
):
    from sqlalchemy.exc import SQLAlchemyError

    path, product, configuration, headers = installation
    old = factory(path, HeldWorker())
    builds = []

    def broken_build():
        builds.append(True)
        raise ValueError("invalid candidate")

    old.state.build_configuration = broken_build
    host = ConfigurationApplication(old)
    with TestClient(host.application, headers=headers) as client:
        product.save(
            {**configuration, "workspace_root": "bad"},
            {"OPENAI_API_KEY": "bad-test-key"},
        )
        with patch(
            "app.storage.persistence.RunStore.restore_active_product_configuration",
            side_effect=SQLAlchemyError("sensitive-db-connection"),
        ):
            client.post("/api/setup/apply")
            status = wait_status(client, "failed")
        assert len(builds) == 1
        assert os.environ["OPENAI_API_KEY"] == "old-test-key"
        assert "sensitive-db" not in str(status)
        assert client.get("/health").status_code == 200
        assert client.get("/api/setup/configuration").status_code == 200
        assert client.post("/admit").status_code == 404
