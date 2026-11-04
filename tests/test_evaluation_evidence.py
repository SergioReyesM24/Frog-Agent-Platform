import base64
import json
import struct
import zlib
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.evaluations.evidence import ScreenshotStore, checked_png, _screenshots, MAX_IMAGES
from app.evaluations.models import EvaluationInput, EvaluationEnvironment, Criterion
from app.evaluations.capture_session import capture_session
from app.evaluations import browser_capture
from app.repositories.action_runtime import RepositoryActionExecutionSpec
from app.repositories.remote_action import RepositoryActionResultChannel
from app.runtime.events import EVENT_MARKER, RunnerEvent
from app.storage.persistence import RunStore
from app.web.change_evaluations import change_evaluations_router


def png(width=2, height=2, extra=b""):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width,height,8,2,0,0,0)) + extra + chunk(b"IDAT",zlib.compress(b"\0"*(height*(width*3+1)))) + chunk(b"IEND",b"")


def spec():
    return EvaluationInput(environment=EvaluationEnvironment(url="http://application:8080", evidence={"enabled":True}),
        head_sha="a"*40, branch="feature", criteria=[Criterion(id="AC01",description="Rechaza espacios")])


def payload(label="Validación visible"):
    return {"criterion_id":"AC01","label":label,"png":base64.b64encode(png()).decode()}


def test_png_validation_bounds_inflation_and_strips_metadata():
    text=b"private-metadata"
    ancillary=struct.pack(">I",len(text))+b"tEXt"+text+struct.pack(">I",zlib.crc32(b"tEXt"+text))
    content,w,h=checked_png(png(extra=ancillary))
    assert (w,h)==(2,2) and content==png() and text not in content
    for value in [b"not an image",png()[:-2],png()+b"extra",png(width=5000),png().replace(b"IHDR",b"IHDx",1)]:
        with pytest.raises(ValueError):checked_png(value)


def test_capture_identity_replay_retention_and_criterion_scope(tmp_path):
    store=ScreenshotStore("sqlite:///"+str(tmp_path/"evidence.db"))
    try:
        first=store.save("evaluation","execution",spec(),payload())
        assert store.save("evaluation","execution",spec(),payload())==first
        assert len(store.list("evaluation"))==1
        assert store.get("other",first["id"]) is None
        with pytest.raises(ValueError):store.save("evaluation","execution",spec(),{**payload(),"criterion_id":"unknown"})
        with pytest.raises(ValueError):store.save("evaluation","execution",spec(),{**payload(),"png":"bad encoding"})
        store.require_criteria("evaluation",{"AC01"})
        with store._engine.begin() as connection:
            connection.execute(update(_screenshots).values(expires_at=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()))
        store.expire()
        assert store.list("evaluation")[0]["expired"]
        assert store.get("evaluation",first["id"])["content"] is None
        # Replay never restores expired bytes or extends their retention.
        assert store.save("evaluation","execution",spec(),payload())["expired"]
        assert store.get("evaluation",first["id"])["content"] is None
        with pytest.raises(ValueError,match="Faltan capturas"):store.require_criteria("evaluation",{"AC01"})
        store.require_criteria("evaluation",set())
    finally:store.close()


def test_capture_budget_is_per_evaluation_not_per_execution(tmp_path):
    store=ScreenshotStore("sqlite:///"+str(tmp_path/"evidence.db"))
    try:
        for i in range(MAX_IMAGES):store.save("evaluation",str(i),spec(),payload(str(i)))
        with pytest.raises(ValueError,match="presupuesto"):store.save("evaluation","next",spec(),payload("extra"))
    finally:store.close()


def test_capture_session_imports_files_even_when_agent_fails_and_keeps_git_clean(tmp_path):
    delivered=[]
    with pytest.raises(RuntimeError,match="agent failure"):
        with capture_session(spec(),delivered.append) as instructions:
            import re
            from pathlib import Path
            directory=Path(re.search(r"sys.path.insert\(0, '([^']+)'",instructions)[1])
            (directory/"image.png").write_bytes(png())
            (directory/"image.json").write_text(json.dumps({"criterion_id":"AC01","label":"Error visible"}))
            raise RuntimeError("agent failure")
    assert len(delivered)==1 and delivered[0]["criterion_id"]=="AC01"
    assert not directory.exists()


def test_browser_helper_applies_builtin_and_configured_masks(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    monkeypatch.setattr(browser_capture,"__file__",str(tmp_path/"frog_capture.py"))
    (tmp_path/"policy.json").write_text(json.dumps({"criteria":["AC01"],"mask_selectors":[".customer"]}))
    page=SimpleNamespace(locator=Mock(side_effect=lambda selector:selector),screenshot=Mock(return_value=png()))
    browser_capture.capture(page,"AC01","Error con datos sintéticos")
    masks=page.screenshot.call_args.kwargs["mask"]
    assert 'input[type="password"]' in masks and '.customer' in masks
    assert page.screenshot.call_args.kwargs["full_page"] is False


def test_runtime_import_survives_event_commit_failure_without_storing_pixels_in_events(tmp_path,monkeypatch):
    store=RunStore(tmp_path/"history.db")
    action=RepositoryActionExecutionSpec(execution_id="execution",action_id="evaluation",attempt=1,repository="app",
        repository_url="https://example.test/app.git",action="change-evaluation",prompt="Evaluate",agent="reviewer",timeout_minutes=5,
        base_branch="feature",base_sha="a"*40,test_command=["true"],agent_provider="codex_cli",evaluation=spec())
    store.create_repository_action_execution("execution","evaluation",1,action.model_dump())
    event=RunnerEvent(execution_id="execution",sequence=1,type="evaluation_screenshot",payload=payload())
    frame=EVENT_MARKER+"token:"+event.model_dump_json()+"\n"
    channel=RepositoryActionResultChannel(store,"token",action)
    original=store.persist_repository_action_event
    monkeypatch.setattr(store,"persist_repository_action_event",lambda *args: (_ for _ in ()).throw(RuntimeError("SQL write failed")))
    from app.runtime.task_runtime import ObservationPaused
    with pytest.raises(ObservationPaused):channel.receive("stdout",frame)
    monkeypatch.setattr(store,"persist_repository_action_event",original)
    recovered=RepositoryActionResultChannel(store,"token",action)
    recovered.receive("stdout",frame)
    assert len(recovered.screenshots.list("evaluation"))==1
    events=store.repository_action_execution_events("execution")
    assert "png" not in events[0]["payload"] and payload()["png"] not in json.dumps(events)
    assert events[0]["payload"]["sha256"]
    channel.screenshots.close();recovered.screenshots.close();store.close()


def test_image_routes_require_admin_and_check_expiry_and_evaluation_scope(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from app.product_configuration import ProductConfiguration,initialize_product_configuration
    monkeypatch.setenv("FROG_CONFIGURATION_MODE","database")
    path=tmp_path/"config.json";initialize_product_configuration(path);product=ProductConfiguration(path)
    screenshots=ScreenshotStore(product.store.database_url)
    image=screenshots.save("evaluation","execution",spec(),payload())
    service=SimpleNamespace(store=SimpleNamespace(get=lambda id: {} if id in ["evaluation","other"] else None),screenshots=screenshots)
    app=FastAPI();app.state.configuration_path=path;app.include_router(change_evaluations_router(service))
    try:
        with TestClient(app) as client:
            endpoint="/api/change-evaluations/evaluation/screenshots/"+image["id"]
            assert client.get(endpoint).status_code==401
            client.headers["Authorization"]="Bearer "+product.admin_token()
            response=client.get(endpoint)
            assert response.status_code==200 and response.content==png()
            assert response.headers["cache-control"]=="private, no-store"
            assert client.get(endpoint.replace("/evaluation/","/other/")).status_code==404
            with screenshots._engine.begin() as connection:
                connection.execute(update(_screenshots).values(expires_at=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()))
            assert client.get(endpoint).status_code==410
    finally:screenshots.close();product.close()
