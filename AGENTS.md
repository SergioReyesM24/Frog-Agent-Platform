# AGENTS.md

## Read repository docs first

Before changing architecture, integrations, runtime contracts, repository routing, tracker lifecycle, review behavior, or persistence:

- Read the relevant files under `docs/architecture/` and `docs/guides/`.
- Prefer documented boundaries over introducing new ones.
- If the requested change conflicts with documented architecture, stop and explain it to the user before modifying code.

## Protocol rule

Do not introduce a new interface, abstract base class, generic client, service contract, or abstraction boundary unless it is justified as a Python `Protocol`.

Create a new `Protocol` only when all of these are true:

1. There are at least two real implementations.
2. They represent the same semantic capability.
3. At least one consumer can depend on the protocol without knowing the provider.
4. The protocol stays small and provider-neutral.
5. No existing protocol already represents the capability.

If any of these conditions is unclear, stop and ask the user before implementing the abstraction.

Before adding a protocol, search the repository for existing protocols and reuse them when the semantics match.

## Do not over-generalize providers

Do not create:

- universal tracker clients;
- universal forge clients;
- universal pollers;
- generic plugin frameworks;
- contracts that combine provider-specific APIs.

GitHub, Bitbucket, Jira, and Linear may have different semantics. Keep provider-specific behavior inside their adapters.

Do not unify Jira/Linear pollers or GitHub/Bitbucket pollers unless a future requirement proves they share the same stable semantics.

## Prefer concrete code when no abstraction is needed

Duplicated code does not automatically justify a protocol.

For shared formatting, mapping, validation, normalization, or transformation logic, prefer:

- pure functions;
- concrete classes;
- cohesive modules.

Do not generalize for hypothetical future providers.

## Domain boundaries

Trackers interpret tracker-specific metadata.

Forges implement forge-specific API behavior.

The domain should own neutral concepts such as:

- repository identity;
- repository binding;
- review policy;
- tracker lifecycle;
- runtime lifecycle.

Avoid direct dependencies between tracker domain logic and a specific forge when the repository can be resolved through neutral configuration.

## Composition

Provider selection is allowed in composition roots and provider factories.

Avoid `if provider == ...` branches in domain logic when an existing protocol can represent the capability.

Do not introduce a plugin system merely to remove explicit composition.

## Runtime boundaries

Keep CLI execution separate from task runtime lifecycle.

Examples:

- Codex/Claude/shell execution = command execution.
- Local process/Docker/Kubernetes Job = task runtime.

Durable runtime state must not depend on machine-local paths when the runtime is remote.

## Control plane

The control plane owns durable state and tracker reporting.

Remote runners should not receive unnecessary credentials such as:

- database credentials;
- Linear tokens;
- Jira tokens;
- Kubernetes admin credentials.

Treat runtime events as untrusted input and validate them before changing durable state.

## External side effects

External operations must be safe to retry.

Prefer idempotent `ensure_*` behavior for things such as:

- comments;
- lifecycle transitions;
- pull requests;
- reviews.

Always consider this failure case:

external operation succeeds
→ local persistence fails
→ server retries

The retry must not create duplicates.

## Scope discipline

Do not perform unrelated architecture refactors.

Do not create abstractions for future requirements that do not exist yet.

Prefer the smallest design that supports the current real implementations.

## If there is architectural doubt

Stop before coding and tell the user:

- what is ambiguous;
- the concrete alternatives;
- your recommended option and why.

Do not silently choose the more generic design.

## Final report

If you add or modify a `Protocol`, include:

- protocol name;
- consumers;
- concrete implementations;
- why the semantics are genuinely shared;
- why an existing protocol or concrete implementation was insufficient.

Also report tests executed and remaining risks.

## Real execution and user acceptance

- Before starting or validating local, Docker, Kubernetes or AWS/EKS, read [the environment runbook](docs/guides/real-environments.md) and the relevant architecture/operating guide linked there.
- Validate every behavioral change through the affected real execution path. Use the actual application, persistence, Git repository, configured agent/model and selected runtime. For UI changes, exercise the real service in a browser as an external user, including desktop/mobile, loading/errors, report readability and log access.
- Unit tests, mocks, fake agents, intercepted HTTP responses and synthetic fixtures remain useful regression checks, but do not satisfy real acceptance. Never present them as real agent, provider or deployment validation.
- For runtime or deployment changes, validate each affected supported backend (local, Docker, Kubernetes/EKS). If access, credentials, network or infrastructure prevents a run, state exactly which environment/path remains unverified; do not mark the work fully validated or silently substitute a fake.
- Rebuild affected runner/control-plane images before testing remote execution. Record the source commit plus dirty-tree status and immutable image identity, so an old image cannot appear to validate new code.
- Reuse authorized test repositories and configured credentials. Keep test configuration/state isolated from the operator installation; disable unrelated pollers in the test installation. Never print credential values or commit operational configuration, databases, keys, kubeconfigs or raw private logs.
- Honor environment/deployment authorization already given in the conversation; do not request it again. Confirm the intended AWS profile, region and cluster from current state before mutating resources. Use a dedicated kubeconfig and explicit context; preserve the global Kubernetes context.
- Do not delete shared data/infrastructure or stop unrelated workloads to make a test pass. Clean up only resources created for the test, after durable results have been imported. Preserve diagnostic evidence on failure.
- Keep a dated acceptance record in `docs/validation/`: actual commands/versions, backend, repository/SHA, run IDs, image identity, observed result, user-visible friction, cleanup and remaining gaps. Keep sensitive evidence under ignored `docs_local/` and publish only sanitized findings.

## AWS region

All AWS operations for this repository must use `eu-west-1`. Pass the region explicitly (and use the authorized `frog-dev` profile for the dev environment). Do not deploy or create test resources in another region unless the user explicitly changes this instruction.
