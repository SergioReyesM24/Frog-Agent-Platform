# Changelog

## 0.1.0-alpha.1 — candidate, unpublished

Repository analyses now discover published Git branches on demand and pin the selected SHA before admission. Create, edit and delete custom analysis types in SQL while preserving admitted execution snapshots and reports. The six included analyses remain editable and protected from deletion. A single side editor handles common settings, repository overrides and restoring inheritance; outside clicks dismiss it when idle. Corrections from reports use fixed Frog defaults and cannot be edited through the UI/template API.

Native API routes use `/frog/` with compatible legacy aliases. The versioned documentation includes copyable code blocks and expandable, color-coded endpoint references with local example inputs. Kanban filters, card scrolling, conversation navigation and responsive repository controls have been refined.

Kanban requests now reuse the authenticated Frog session without an API token prompt. Same-origin checks and native scope/repository permissions remain enforced; external clients retain native bearer authentication.

Bundled, revision-identified native API documentation at `/docs`, a generated creation schema and downloadable OpenAPI for installed native routes. Kanban task admission reuses native authentication and idempotency, with authorized repository/workflow options and execution cards. Clean exports embed their source revision so documentation identity survives container packaging without Git history.

Managed SQL configuration now activates without restarting the process or HTTP listener. Apply pauses new admissions and waits for current work and retained sessions, preserves their credentials, then replaces the composition. Failed builds/startups restore the prior active revision and retain the draft; uncertain SQL recovery leaves administration without starting workers. Normal startup restores the last active revision instead of promoting a saved draft. Product API keys remain encrypted; external bootstrap parameters still require a process restart. Legacy installations require explicit import for live activation.

Onboarding corrections: configurable Claude Code gateway/model; Jira project/component associations in setup; searchable repository lists with bounded scrolling; explicit missing-step feedback and focused save errors; Bitbucket identifiers preserved without the GitHub-style character whitelist. Manual setup without Docker is documented; the native task API still requires Docker.

Setup usability: one startup command with UI-driven coordinated activation, saved connections retained on editing, compact project/repository associations, API project discovery for Jira Data Center and Linear, automatic Jira project scope with existing custom JQL preserved, constant credential-store opens for large catalogs, bounded rendered search results and lazy advanced settings. Bitbucket workspace authentication converts provider credentials exactly once through its existing adapter.

- Native task admission, idempotency, execution inspection, cancellation and retries using the existing Docker runtime.
- Tracker/forge integrations, workflow execution, repository tests and review capabilities; consult the support matrix for evidence and limits.
- Controlled local demo environment observation and deterministic HTTP evaluation tied to immutable Git SHAs. Informational results, no automatic merge approval.
- Persistent UI configuration in SQLite/PostgreSQL, encrypted credentials, explicit legacy import, administrator login and activation on restart.
- Compose installation with versioned local images and a Codex-only alpha runner target. Kubernetes manifests retain one replica and external bootstrap Secrets.

Versioning uses `MAJOR.MINOR.PATCH` with an `alpha.N` prerelease suffix. Alpha APIs/configuration can evolve; document compatibility and migration before a new candidate. A versioned local build is not a published release. External onboarding, content/rights review, registry/repository destination and publication remain release gates.
