"""Navigation remains usable during setup as well as normal operation."""

from fastapi.testclient import TestClient

from app.web.server import create_app


def test_monitor_and_setup_use_the_same_shell_and_assets(tmp_path):
    with TestClient(create_app(setup_path=tmp_path / "config.json")) as client:
        monitor = client.get("/runs")
        setup = client.get("/setup")
        repositories = client.get("/repositories")
        assert monitor.status_code == setup.status_code == 200
        for page in (monitor.text, setup.text, repositories.text):
            assert 'class="platform-header"' in page
            assert 'aria-label="Navegación principal"' in page
            assert 'href="/runs"' in page
            assert 'href="/setup"' in page
            assert 'href="/repositories"' in page
            assert 'href="/ui-assets/platform.css"' in page
        assert 'href="/runs" aria-current="page"' in monitor.text
        assert 'href="/setup" aria-current="page"' in setup.text
        assert 'href="/repositories" aria-current="page"' in repositories.text
        for asset in ("platform.css", "dashboard.css"):
            response = client.get("/ui-assets/" + asset)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/css")


def test_setup_mode_keeps_monitor_and_existing_deep_links_accessible(tmp_path):
    with TestClient(create_app(setup_path=tmp_path / "config.json", setup_mode=True)) as client:
        assert 'id="root"' in client.get("/").text
        assert 'id="overview"' in client.get("/runs").text
        detail = client.get("/?source=linear&connection_id=linear-workspace&issue=SER-10&run_id=1")
        assert 'id="detail"' in detail.text
        assert 'href="/runs" aria-current="page"' in detail.text


def test_monitor_without_setup_does_not_link_to_a_missing_wizard():
    with TestClient(create_app()) as client:
        page = client.get("/runs").text
        assert 'aria-disabled="true"' in page
        assert 'href="/setup"' not in page
