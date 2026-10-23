import httpx
import pytest

from app.repositories.action_publication import (
    CorrectionPublisher,
    repository_coordinates,
)


@pytest.mark.parametrize(
    "remote,expected",
    [
        ("https://github.com/acme/service.git", ("github.com", "acme", "service")),
        ("git@github.com:acme/service.git", ("github.com", "acme", "service")),
        (
            "https://git.example/context/scm/PROJ/service.git",
            ("git.example", "PROJ", "service"),
        ),
        (
            "ssh://git@git.example:7999/PROJ/service.git",
            ("git.example", "PROJ", "service"),
        ),
    ],
)
def test_repository_coordinates(remote, expected):
    assert repository_coordinates(remote) == expected


@pytest.mark.parametrize("provider", ["github", "bitbucket"])
def test_publication_reuses_existing_pr_and_sends_correct_payload(
    provider, monkeypatch
):
    monkeypatch.setenv("GITHUB_TOKEN", "test-secret")
    monkeypatch.setenv("BITBUCKET_USERNAME", "tester")
    monkeypatch.setenv("BITBUCKET_API_TOKEN", "test-secret")
    configuration = {
        "repositories": {
            "service": {
                "url": "https://github.com/acme/service.git",
                "pull_request": {
                    "provider": provider,
                    "api_url": "https://forge.example/context",
                },
            }
        }
    }
    requests = []
    published = []
    payload = (
        {"html_url": "https://forge.example/pull/1"}
        if provider == "github"
        else {"links": {"self": [{"href": "https://forge.example/pull/1"}]}}
    )

    def handle(request):
        import json

        requests.append(request)
        if request.method == "GET":
            data = published if provider == "github" else {"values": published}
            return httpx.Response(200, json=data)
        body = json.loads(request.content)
        if provider == "github":
            assert body["draft"] is True
            assert body["head"] == "codex/fixes"
            assert body["base"] == "main"
        else:
            assert body["fromRef"]["id"] == "refs/heads/codex/fixes"
            assert body["toRef"]["id"] == "refs/heads/main"
        published.append(payload)
        return httpx.Response(201, json=payload)

    publisher = CorrectionPublisher(
        configuration, "service", transport=httpx.MockTransport(handle)
    )
    assert (
        publisher.publish("codex/fixes", "main", "Fix", "Report")
        == "https://forge.example/pull/1"
    )
    assert (
        publisher.publish("codex/fixes", "main", "Fix", "Report")
        == "https://forge.example/pull/1"
    )
    assert [request.method for request in requests] == ["GET", "POST", "GET"]
    assert all(request.url.path.startswith("/context/") for request in requests)
    assert "test-secret" not in str(requests[0].url)


def test_github_publication_uses_api_token_separate_from_git_credentials(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "api-secret")
    monkeypatch.setenv("TEST_GIT_USER", "user")
    monkeypatch.setenv("TEST_GIT_TOKEN", "git-secret")
    configuration = {
        "repositories": {
            "service": {
                "url": "https://github.com/acme/service.git",
                "credentials": {
                    "username_env": "TEST_GIT_USER",
                    "password_env": "TEST_GIT_TOKEN",
                },
            }
        }
    }
    publisher = CorrectionPublisher(configuration, "service")
    assert publisher.headers["Authorization"] == "Bearer api-secret"


def test_github_publication_does_not_treat_git_password_as_api_token(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("TEST_GIT_USER", "user")
    monkeypatch.setenv("TEST_GIT_TOKEN", "git-secret")
    with pytest.raises(ValueError, match="API de GitHub"):
        CorrectionPublisher(
            {
                "repositories": {
                    "service": {
                        "url": "https://github.com/acme/service.git",
                        "credentials": {
                            "username_env": "TEST_GIT_USER",
                            "password_env": "TEST_GIT_TOKEN",
                        },
                    }
                }
            },
            "service",
        )


def test_unknown_forge_requires_explicit_target():
    with pytest.raises(ValueError, match="pull_request"):
        CorrectionPublisher(
            {
                "repositories": {
                    "service": {"url": "https://custom.example/acme/service.git"}
                }
            },
            "service",
        )


@pytest.mark.parametrize(
    "provider,existing_pull_request",
    [
        ("github", {"html_url": ["invalid"]}),
        ("bitbucket", {"links": {"self": [{"href": ["invalid"]}]}}),
    ],
)
def test_publication_rejects_non_text_url_in_existing_pull_request(
    provider, existing_pull_request, monkeypatch
):
    monkeypatch.setenv("GITHUB_TOKEN", "test-secret")
    monkeypatch.setenv("BITBUCKET_USERNAME", "tester")
    monkeypatch.setenv("BITBUCKET_API_TOKEN", "test-secret")
    requests = []

    def handle(request):
        requests.append(request.method)
        payload = (
            [existing_pull_request]
            if provider == "github"
            else {"values": [existing_pull_request]}
        )
        return httpx.Response(200, json=payload)

    publisher = CorrectionPublisher(
        {
            "repositories": {
                "service": {
                    "url": "https://github.com/acme/service.git",
                    "pull_request": {
                        "provider": provider,
                        "api_url": "https://forge.example",
                    },
                }
            }
        },
        "service",
        transport=httpx.MockTransport(handle),
    )

    with pytest.raises(ValueError, match="URL de PR inválida"):
        publisher.publish("codex/fixes", "main", "Fix", "Report")
    assert requests == ["GET"]
