# Repository test profiles

Bug workflows verify a new regression test before an implementation and rerun the protected test after it. `RepositoryTestProfile` owns test discovery, protected-path validation, setup, invocation, and JUnit result classification. The workflow verifier only enforces the RED/GREEN contract and protects test files from mutation.

The default profile remains `python_pytest`. It discovers `test_*.py` and `*_test.py` below `tests/`, uses the repository's pytest configuration, and accepts RED only when JUnit reports an assertion failure. It does not accept collection errors, other exceptions, an invalid/missing report, or a run with no executed tests as evidence of a bug.

Full-repository validation is a separate profile operation. The Python profile also supports explicitly configured Python scripts or `-c` checks, using the worktree interpreter and the same deadline. Those commands can validate an ordinary change; they cannot establish a regression RED without the required pytest/JUnit assertion evidence. A setup that exhausts the time budget prevents the test process from starting.

Local Python setup uses an existing `uv.lock` with `pyproject.toml` through `uv sync --locked`. Otherwise it prefers `requirements.lock`, then the existing `requirements.txt` workflow. Manifest and lock files must be regular files inside the worktree. This is an explicit local Python setup path; other ecosystems must use a selected Docker runtime or supply an explicit setup command through a test profile. Missing Docker configuration does not trigger generated Dockerfiles or automatic dependency installation.

## Private Python indexes

Set `python_package_indexes` globally or inside a repository. A repository list replaces the global list completely; `[]` disables inheritance of that list while preserving deployment-provided pip/uv indexes.

```json
{
  "python_package_indexes": [{
    "url": "https://packages.example.test/simple",
    "username_env": "PIP_PRIVATE_USERNAME",
    "password_env": "PIP_PRIVATE_PASSWORD"
  }],
  "repositories": {"public-service": {"python_package_indexes": []}}
}
```

URLs must use HTTPS with a valid host, without inline authentication, whitespace, query or fragment. Declare both Basic-auth credential references or neither. Reference names must be environment identifiers beginning with `PIP_`, `UV_`, `JFROG_` or `ARTIFACTORY_`. Store values separately in the existing encrypted credentials panel; configuration, worker specs and commands contain references only. Save and Apply remain separate. External credentials use the existing `external_credentials` mechanism and cannot also have a managed value.

Setup validates missing/empty credentials before starting the installer, URL-encodes username/password in memory, registers them for redaction, and adds the indexes to `PIP_EXTRA_INDEX_URL` and `UV_EXTRA_INDEX_URL`. Existing values are preserved. Pip keeps its original index variables; uv respects explicitly supplied UV indexes. Both `uv sync --locked` and uv pip installation use system certificates. Custom JUnit `prepare_command` receives the same setup environment, including custom pip commands. Agents and tests use their separate filtered environment and never receive package credentials or authenticated index URLs.

Docker selects declared references automatically for tasks and corrections. Do not add them to `agent_runner.environment` or `ticket_environment`. Kubernetes requires matching pre-existing `kubernetes.secrets` references in the worker namespace; the control plane never reads Secret values. Analysis/review actions do not receive these new references. See the Docker and Kubernetes guides for transport and isolation.

To use a command that emits JUnit XML, select the generic profile in `config.json`:

```json
{
  "repositories": {
    "frontend": {
      "repository_profile": {
        "name": "junit_command",
        "test_root": "spec",
        "test_patterns": ["*.test.js", "*.spec.js"],
        "assertion_failure_types": ["AssertionError", "JestAssertionError"]
      }
    }
  }
}
```

The test command comes from that repository's runtime `test_command` or the workflow's configured command. It must include `{junit_report}` in an argument and a standalone `{test_paths}` argument. The profile expands these to the report path and selected protected test paths; an empty path list runs the full configured suite. An optional `prepare_command` is an explicit argv list. No package manager or setup command is inferred from `package.json` or other manifests.

The generic profile requires valid JUnit XML, at least one executed test, and a clean report for GREEN. Only configured assertion exception types can establish RED. Commands outside a configured runtime run on the host with the configured process environment; choosing this profile does not claim container isolation. Select an explicit Docker runtime when that isolation is required.
