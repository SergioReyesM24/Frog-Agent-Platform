"""All platform pages share the React entry point and built assets."""

import re

from fastapi.testclient import TestClient

from app.web.server import create_app


def test_monitor_setup_and_repositories_serve_the_same_react_application(tmp_path):
    with TestClient(create_app(setup_path=tmp_path / "config.json")) as client:
        pages = {
            "/runs": "runs",
            "/setup": "setup",
            "/repositories": "repositories",
        }
        bundles = set()
        for path, section in pages.items():
            response = client.get(path)
            assert response.status_code == 200
            assert 'id="root"' in response.text
            assert f'data-section="{section}"' in response.text
            assert 'data-setup-available="true"' in response.text
            assert 'href="/ui-assets/frog-agent-mark.png"' in response.text
            bundles.update(re.findall(r'src="(/assets/[^\"]+\.js)"', response.text))
        assert len(bundles) == 1
        for bundle in bundles:
            response = client.get(bundle)
            assert response.status_code == 200
            assert "text/javascript" in response.headers["content-type"]


def test_setup_mode_preserves_deep_links_and_renders_setup_at_root(tmp_path):
    with TestClient(create_app(setup_path=tmp_path / "config.json", setup_mode=True)) as client:
        root = client.get("/")
        deep_link = client.get("/?source=linear&connection_id=linear-workspace&issue=SER-10&run_id=1")
        assert 'data-section="setup"' in root.text
        assert 'data-section="runs"' in deep_link.text
        assert 'id="root"' in deep_link.text


def test_monitor_hides_setup_navigation_when_no_setup_path_exists():
    with TestClient(create_app()) as client:
        page = client.get("/runs").text
        assert 'data-setup-available="false"' in page
        assert 'data-section="runs"' in page
