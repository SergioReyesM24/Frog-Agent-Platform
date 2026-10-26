# Changelog

## 0.1.0-alpha.1 — candidate, unpublished

- Native task admission, idempotency, execution inspection, cancellation and retries using the existing Docker runtime.
- Tracker/forge integrations, workflow execution, repository tests and review capabilities; consult the support matrix for evidence and limits.
- Controlled local demo environment observation and deterministic HTTP evaluation tied to immutable Git SHAs. Informational results, no automatic merge approval.
- Persistent UI configuration in SQLite/PostgreSQL, encrypted credentials, explicit legacy import, administrator login and activation on restart.
- Compose installation with versioned local images and a Codex-only alpha runner target. Kubernetes manifests retain one replica and external bootstrap Secrets.

Versioning uses `MAJOR.MINOR.PATCH` with an `alpha.N` prerelease suffix. Alpha APIs/configuration can evolve; document compatibility and migration before a new candidate. A versioned local build is not a published release. External onboarding, content/rights review, registry/repository destination and publication remain release gates.
