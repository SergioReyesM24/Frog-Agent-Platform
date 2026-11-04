# Real execution acceptance

Use the [quickstart](alpha-quickstart.md), [configuration guide](product-configuration.md)
and [Kubernetes guide](kubernetes.md) for your chosen installation. Keep test
configuration, data, repository and model credentials isolated from operational
workloads. Do not run two control planes on the same SQLite database.

Unit tests and mocks are regression checks. Acceptance uses the actual Git
repository/SHA, configured model/CLI, persistence and runtime. For UI changes,
exercise the real service in desktop/mobile, including loading/errors, reports,
downloads and logs. Record versions, run IDs, source revision/dirty state and
immutable image identities. Rebuild control plane and runner before remote tests.

For Compose, use a dedicated project name and persistent volume:

```sh
docker compose -p frog-acceptance up --build -d
docker compose -p frog-acceptance ps
docker compose -p frog-acceptance stop
```

Obtain the generated administrative token from the protected data directory or
container volume without printing it in logs. Preserve the original database,
encryption key and bootstrap token together. Apply product configuration through
the administration UI. Disable unrelated pollers in the test installation.

For Kubernetes, use an explicit dedicated kubeconfig/context and the operator's
authorized cluster, registry and database. Preserve the global context and clean
up only resources created for the test after durable results are imported.
Infrastructure access alone does not validate agent/browser execution.

If credentials, infrastructure or browser tooling blocks an environment, record
the exact unverified path. Do not replace it with a fake and label it accepted.
Capture private evidence outside the source tree; publish only sanitized findings.
See [PR evaluation and evidence](change-evaluations.md) for its current limits.
