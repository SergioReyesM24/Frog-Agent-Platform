from unittest.mock import patch

from app.integrations.forges.bitbucket.repository_discovery import (
    BitbucketRepositoryDiscovery,
)
from app.integrations.forges.github.repository_discovery import (
    GitHubRepositoryDiscovery,
)


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def test_github_discovery_returns_neutral_repository():
    response = Response(
        [
            {
                "id": 123,
                "node_id": "R_123",
                "name": "api",
                "owner": {"login": "acme"},
                "clone_url": "https://github.com/acme/api.git",
                "default_branch": "develop",
                "private": True,
            }
        ]
    )
    with patch("app.integrations.forges.github.repository_discovery.httpx.Client") as factory:
        factory.return_value.__enter__.return_value.get.return_value = response
        discovery = GitHubRepositoryDiscovery("https://api.github.com", "token")
        result = discovery.discover()

    assert len(result) == 1
    assert result[0].provider == "github"
    assert result[0].external_id == "R_123"
    assert result[0].owner == "acme"
    assert result[0].name == "api"
    assert result[0].clone_url.endswith("/acme/api.git")
    assert result[0].default_branch == "develop"
    assert result[0].visibility == "private"


def test_bitbucket_discovery_returns_neutral_repository():
    response = Response(
        {
            "values": [
                {
                    "id": 89,
                    "name": "Payments API",
                    "slug": "payments-api",
                    "project": {"key": "PAY"},
                    "public": False,
                    "defaultBranch": {"id": "refs/heads/release"},
                    "links": {
                        "clone": [
                            {
                                "name": "https",
                                "href": "https://git.example.test/scm/pay/payments-api.git",
                            }
                        ]
                    },
                }
            ],
            "isLastPage": True,
        }
    )
    with patch("app.integrations.forges.bitbucket.repository_discovery.httpx.Client") as factory:
        factory.return_value.__enter__.return_value.get.return_value = response
        result = BitbucketRepositoryDiscovery(
            "https://git.example.test", "user", "token"
        ).discover()

    assert len(result) == 1
    assert result[0].provider == "bitbucket"
    assert result[0].external_id == "89"
    assert result[0].owner == "PAY"
    assert result[0].name == "payments-api"
    assert result[0].display_name == "Payments API"
    assert result[0].default_branch == "release"
    assert result[0].visibility == "private"


def test_bitbucket_clone_url_credentials_are_removed():
    payload = {
        "values": [
            {
                "name": "Payments",
                "slug": "payments",
                "project": {"key": "PAY"},
                "public": True,
                "links": {
                    "clone": [
                        {"name": "https", "href": "https://user:secret@git.example.test/scm/pay/payments.git"}
                    ]
                },
            }
        ],
        "isLastPage": True,
    }
    with patch("app.integrations.forges.bitbucket.repository_discovery.httpx.Client") as factory:
        factory.return_value.__enter__.return_value.get.return_value = Response(payload)
        result = BitbucketRepositoryDiscovery("https://git.example.test", "u", "t").discover()
    assert result[0].clone_url == "https://git.example.test/scm/pay/payments.git"


def test_github_invalid_default_branch_falls_back_to_main():
    payload = [
        {
            "name": "api",
            "owner": {"login": "acme"},
            "clone_url": "https://github.com/acme/api.git",
            "default_branch": 42,
        }
    ]
    with patch("app.integrations.forges.github.repository_discovery.httpx.Client") as factory:
        factory.return_value.__enter__.return_value.get.return_value = Response(payload)
        result = GitHubRepositoryDiscovery("https://api.github.com", "token").discover()
    assert result[0].default_branch == "main"


def test_bitbucket_invalid_branch_and_empty_ref_fall_back_to_main():
    for default_branch in (
        {"displayId": 42, "id": None},
        {"displayId": "refs/heads/", "id": None},
    ):
        payload = {
            "values": [
                {
                    "name": "API",
                    "slug": "api",
                    "project": {"key": "ENG"},
                    "defaultBranch": default_branch,
                    "links": {
                        "clone": [
                            {"name": "https", "href": "https://git.example/scm/eng/api.git"}
                        ]
                    },
                }
            ],
            "isLastPage": True,
        }
        with patch("app.integrations.forges.bitbucket.repository_discovery.httpx.Client") as factory:
            factory.return_value.__enter__.return_value.get.return_value = Response(payload)
            result = BitbucketRepositoryDiscovery(
                "https://git.example", "user", "token"
            ).discover()
        assert result[0].default_branch == "main"
