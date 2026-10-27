# Changelog

## 0.1.0-alpha.1 — candidate, unpublished

Onboarding corrections: configurable Claude Code gateway/model; Jira project/component associations in setup; searchable repository lists with bounded scrolling; explicit missing-step feedback and focused save errors; Bitbucket identifiers preserved without the GitHub-style character whitelist. Manual setup without Docker is documented; the native task API still requires Docker.

Setup usability: one startup command with UI-driven coordinated activation, saved connections retained on editing, compact project/repository associations, API project discovery for Jira Data Center and Linear, automatic Jira project scope with existing custom JQL preserved, constant credential-store opens for large catalogs, bounded rendered search results and lazy advanced settings. Bitbucket workspace authentication converts provider credentials exactly once through its existing adapter.

- Native task admission, idempotency, execution inspection, cancellation and retries using the existing Docker runtime.
- Tracker/forge integrations, workflow execution, repository tests and review capabilities; consult the support matrix for evidence and limits.
- Controlled local demo environment observation and deterministic HTTP evaluation tied to immutable Git SHAs. Informational results, no automatic merge approval.
- Persistent UI configuration in SQLite/PostgreSQL, encrypted credentials, explicit legacy import, administrator login and activation on restart.
- Compose installation with versioned local images and a Codex-only alpha runner target. Kubernetes manifests retain one replica and external bootstrap Secrets.

Versioning uses `MAJOR.MINOR.PATCH` with an `alpha.N` prerelease suffix. Alpha APIs/configuration can evolve; document compatibility and migration before a new candidate. A versioned local build is not a published release. External onboarding, content/rights review, registry/repository destination and publication remain release gates.
