import asyncio
import json
from types import SimpleNamespace

import pytest

from app.runtime.environment import agent_environment, repository_command_environment
from app.runtime.process_runner import ProcessResult
from app.runtime.redaction import redactions
from app.runtime.task_input import _worker_configuration
from app.testing.package_indexes import (
    configured_python_package_indexes,
    python_package_index_credentials,
    python_package_index_environment,
)
from app.testing.profiles import create_repository_test_profile

INDEX = {
    "url": "https://packages.example.test/api/pypi/python/simple",
    "username_env": "ARTIFACTORY_USERNAME",
    "password_env": "ARTIFACTORY_PASSWORD",
}
CONFIG = {"python_package_indexes": [INDEX]}


@pytest.mark.parametrize(
    "url",
    [
        "https://bad_host/simple",
        "https://-bad.test/simple",
        "https://host\\path/simple",
        "https://host\x00.test/simple",
    ],
)
def test_rejects_invalid_index_hosts(url):
    with pytest.raises(ValueError):
        configured_python_package_indexes({"python_package_indexes": [{"url": url}]})


def test_repository_list_overrides_global_including_empty_list():
    config = dict(CONFIG, repositories={"public": {"python_package_indexes": []}})
    assert configured_python_package_indexes(config, "private") == [INDEX]
    assert configured_python_package_indexes(config, "public") == []
    assert python_package_index_credentials(config, "private") == {
        "ARTIFACTORY_USERNAME",
        "ARTIFACTORY_PASSWORD",
    }
    assert python_package_index_credentials(config, "public") == set()


@pytest.mark.parametrize(
    "indexes",
    [
        {},
        [None],
        [{"url": "http://packages.example.test/simple"}],
        [{"url": "https://user:secret@packages.example.test/simple"}],
        [{"url": "https://@packages.example.test/simple"}],
        [{"url": "https://packages.example.test/simple?token=secret"}],
        [{"url": "https://packages.example.test/simple#fragment"}],
        [{"url": "https://packages.example.test:bad/simple"}],
        [{"url": "https://packages.example.test/ simple"}],
        [{"url": "https://packages.example.test/simple", "password": "secret"}],
        [dict(INDEX, username_env="OPENAI_API_KEY")],
        [dict(INDEX, username_env="ARTIFACTORY_USER invalid")],
        [{"url": INDEX["url"], "username_env": "ARTIFACTORY_USERNAME"}],
    ],
)
def test_invalid_configuration_is_rejected_without_echoing_values(indexes):
    with pytest.raises((ValueError, TypeError)) as error:
        configured_python_package_indexes({"python_package_indexes": indexes})
    assert "secret" not in str(error.value)


def test_encoded_credentials_and_extra_indexes_only_reach_setup():
    source = {
        "ARTIFACTORY_USERNAME": "package-user@domain",
        "ARTIFACTORY_PASSWORD": "package-password:/%",
        "PIP_INDEX_URL": "https://public.example.test/simple",
        "PIP_EXTRA_INDEX_URL": "https://pip-extra.example.test/simple",
        "UV_EXTRA_INDEX_URL": "https://uv-extra.example.test/simple",
    }
    setup = python_package_index_environment(CONFIG, "private", source)
    url = "https://package-user%40domain:package-password%3A%2F%25@packages.example.test/api/pypi/python/simple"
    assert setup["PIP_EXTRA_INDEX_URL"] == url + " " + source["PIP_EXTRA_INDEX_URL"]
    assert setup["UV_EXTRA_INDEX_URL"] == url + " " + source["UV_EXTRA_INDEX_URL"]
    assert setup["UV_DEFAULT_INDEX"] == source["PIP_INDEX_URL"]
    assert setup["PIP_INDEX_URL"] == source["PIP_INDEX_URL"]
    assert source["PIP_EXTRA_INDEX_URL"] == "https://pip-extra.example.test/simple"
    assert redactions.redact(url) != url
    for filtered in (agent_environment(setup), repository_command_environment(setup)):
        assert not any(
            name.startswith(("ARTIFACTORY_", "PIP_", "UV_")) for name in filtered
        )


@pytest.mark.parametrize("password", [None, "", "invalid\nvalue", "invalid\0value"])
def test_missing_or_invalid_credentials_fail_before_installation(password):
    source = {"ARTIFACTORY_USERNAME": "package-user"}
    if password is not None:
        source["ARTIFACTORY_PASSWORD"] = password
    with pytest.raises(ValueError, match="ARTIFACTORY_PASSWORD is missing or invalid"):
        python_package_index_environment(CONFIG, "private", source)


def test_worker_configuration_contains_references_and_repository_override():
    config = dict(CONFIG, repositories={"public": {"python_package_indexes": []}})
    worker = _worker_configuration(config, "public", {})
    assert worker["python_package_indexes"] == [INDEX]
    assert worker["repositories"]["public"]["python_package_indexes"] == []
    assert python_package_index_credentials(worker, "public") == set()
    assert "password_env" in json.dumps(worker)


def test_custom_pip_prepare_receives_index_but_test_command_does_not(tmp_path):
    requests = []

    async def run(request):
        requests.append(request)
        return ProcessResult(0, "", "", 0.1)

    config = dict(
        CONFIG,
        repository_profile={
            "name": "junit_command",
            "prepare_command": [
                "python",
                "-m",
                "pip",
                "install",
                "-r",
                "requirements.txt",
            ],
        },
    )
    source = {
        "ARTIFACTORY_USERNAME": "package-user",
        "ARTIFACTORY_PASSWORD": "package-password",
    }
    profile = create_repository_test_profile(
        config,
        "private",
        SimpleNamespace(run=run),
        source,
        source,
        configured_command=["python", "tests.py", "{test_paths}", "{junit_report}"],
    )
    asyncio.run(profile.prepare(tmp_path, timeout_seconds=30, cancel_event=None))
    asyncio.run(
        profile.run_tests(
            tmp_path,
            None,
            tmp_path / "report.xml",
            timeout_seconds=30,
            cancel_event=None,
        )
    )
    assert "packages.example.test" in requests[0].env["PIP_EXTRA_INDEX_URL"]
    assert not any(
        name.startswith(("ARTIFACTORY_", "PIP_", "UV_")) for name in requests[1].env
    )
