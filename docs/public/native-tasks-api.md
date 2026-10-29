# Native task API — alpha

Each installation bundles its matching API documentation at `/docs`: source revision when available, contract version, examples and the request JSON schema. Clean candidates embed their source revision under `app/`, so container images retain it without private Git history. OpenAPI is downloadable when native admission is enabled. Without source metadata the page explicitly reports an unknown revision.

The Kanban offers **Nueva tarea** using the existing authenticated Frog session, without requesting or storing an API token in the browser. If the session expires, sign in to Frog and return to the Kanban. Session writes require a matching Origin; configured scope/repository/workflow restrictions still apply. External scripts continue using the native bearer. `GET /frog/tasks/options` returns permitted aliases; `GET /frog/tasks` returns up to 100 current and 100 recent native cards. Anonymous dashboard lists still exclude them. Unchanged forms preserve their idempotency key after failed admission.

Start with the [Compose quickstart](alpha-quickstart.md). Configure a permitted demo repository and an implementer agent. Store a separate `FROG_NATIVE_API_TOKEN` in the credentials panel. In advanced configuration, add `native_api` with `token_env: "FROG_NATIVE_API_TOKEN"`, a nonempty `scope`, and a `repositories` list of configured aliases. Add the public workflow alias `change` under `routing.by_source_and_type.native_api`, pointing to `workflows/simple-change.yaml`; routing also needs its default workflow. Use Apply in the UI to activate without restarting; current work drains first. During activation, new admission/retry requests may return 503 with Retry-After; retry with the same idempotency key. The root `config.native-api.example.json` illustrates these product fields; omit bootstrap fields `database_path` and `server` when saving to managed configuration, and select the versioned runner image.

Use a separate test repository with the appropriate Git permissions. The repository's configured test command must run in the selected runner image. A model API credential and Git/forge permissions remain operator prerequisites. A task request cannot supply credentials, arbitrary remote URLs or workflow file paths.

Requests use `Authorization: Bearer <native-client-token>`. A create/retry operation also requires a stable `Idempotency-Key`. Create with `POST /frog/tasks`, JSON fields `title`, `instructions`, `repository` (permitted alias) and `workflow` (published alias). A 202 response includes `task_id` and `execution_id`. Reuse the same key and body after an uncertain response; do not generate another key for a transport retry.

- `GET /frog/tasks/{task_id}`: task and execution history.
- `GET /frog/executions/{execution_id}`: execution state and result.
- `GET /frog/executions/{execution_id}/logs`: authenticated logs.
- `POST /frog/executions/{execution_id}/cancel`: cancel queued/running work through the existing lifecycle.
- `POST /frog/tasks/{task_id}/executions`: explicit new attempt after a terminal result, with a new idempotency key and empty body or `{}`. Replaying that retry key returns the same attempt.

Terminal states are SUCCESS, FAILED, CANCELLED and INTERRUPTED. Test/publication details determine whether a successful execution actually produced a PR; publication must be configured by the workflow and forge. There is no automatic merge. HTTP 401 means missing/invalid authentication; 403 scope/repository not permitted; 409 idempotency conflict, active attempt or retryable lifecycle conflict; 422 invalid input/configuration; 413 oversized body. This preview supports one native client scope and one control-plane replica with Docker. See [configuration administration](product-configuration.md) for activation and secret boundaries.

The canonical native routes start with `/frog/`; existing `/api/tasks…` and `/api/executions…` aliases remain compatible. The bundled reference uses expandable operations with method badges, inputs and copyable examples. These inputs prepare examples without sending task requests.
