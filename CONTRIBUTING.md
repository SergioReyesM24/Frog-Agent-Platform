# Contributing

Read `AGENTS.md` and the architecture/guide relevant to the change before editing. Keep domain rules in their owner, reuse existing semantic capabilities, and avoid speculative provider abstractions. A new Protocol requires the criteria in `AGENTS.md` and two real implementations.

Use a focused branch and explain the concrete problem, changed behavior, tests and limitations in the pull request. Add behavioral regression tests; never weaken validation or assertions to pass them. Do not include credentials, operational config, customer logs or private pilot links. Contributions to Frog core are submitted under the repository's MIT license; retain third-party notices.

Development requires Python 3.12 and dependencies in `requirements.txt` (use `requirements-docker.lock` as constraints), Git, and Node for frontend changes. Run `python -m pytest tests -q`, `python -m mypy app`, and, for UI changes, `npm ci --prefix frontend`, `npm --prefix frontend test`, `npm --prefix frontend run build`. Runtime integration tests need their explicitly documented Docker/cluster fixtures. Do not run them against production or create cloud resources for a routine contribution.

Report bugs with version, supported runtime, expected/actual behavior and a minimal sanitized reproduction. The alpha is maintained on a best-effort basis, without an SLA. Release status and known limitations are recorded in `CHANGELOG.md` and the guides.
