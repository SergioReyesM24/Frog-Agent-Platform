# PR evaluation and browser evidence — developer preview

Frog evaluates a deployed application against acceptance criteria fixed before
the implementing agent runs. The result is informational: evaluation does not
approve or merge a PR. Deployment remains the responsibility of your CI/operator.
Use a dedicated test repository, accounts and synthetic application data.

## Configure the runner and repository

Start with the [Compose quickstart](alpha-quickstart.md). Build the matching base
runner from this source, then derive a browser-capable image:

```sh
docker build -f Dockerfile.runner -t frog-runner:source .
docker build -f deploy/runners/Dockerfile.browser --build-arg RUNNER_IMAGE=frog-runner:source -t frog-runner:browser .
```

Select the browser image in the task runner configuration; use an immutable image
reference for repeatability. The derived image installs Python Playwright and
Chromium. The browser runs in the runner and must reach the deployed frontend.
The first accepted browser path is Docker/Linux. Kubernetes configuration is
supported by the runtime, but this evidence feature still needs its own
PostgreSQL/Kubernetes acceptance. Windows local browser execution can be blocked
by the read-only CLI sandbox; an unavailable browser must produce INCONCLUSIVE.

In **Repositories → Configure evaluation**, select environment, evaluator and
manual/automatic policy. The current UI labels are **Configurar evaluación**,
**Guardar configuración de evaluación** and **Aplicar configuración de evaluación**.
Save and Apply. New policies apply to new admissions; existing evaluations and
task retries retain their original criteria/policy.

Choose either:

- A fixed application URL. `GET <url>/deployment` must return
  `{"ready":true,"commit_sha":"<full Git SHA>"}` for the admitted PR revision.
  Both control plane and runner need access to it. Redirects are not followed.
- A CI-notified deployment with URL templates. Only `{pull_request}` and
  `{head_sha}` substitutions are allowed; the notified URL must match exactly.
  No credentials, query or fragment are allowed in destination URLs. In this mode
  the CI attests SHA/image identity; Frog does not independently inspect image
  content and the application does not need `/deployment`.

For Docker Desktop, localhost inside the runner is its own container. Use a
reachable service hostname or `host.docker.internal` for host-published services.

## Manual and automatic flows

**Evaluar cambio** admits a manual evaluation of an open PR from the configured
repository. Consult the PR, select an environment, supply the task context and
one acceptance criterion per line. Fork PRs are not supported in this preview.
Review the pinned SHA before launching. History retains results and logs.

For automatic evaluation, choose **Al publicar la PR de una tarea de Frog** and
an environment. New [native tasks](native-tasks-api.md) then require original
acceptance criteria. Frog publishes the implementation PR, admits its evaluation,
waits for the matching deployment and starts another evaluator. No manual
evaluation click is needed. This does not deploy the application automatically.
External PR-update webhooks and an automatic corrective loop are still pending.

Equivalent repository configuration:

```json
"evaluation": {
  "automation": {"trigger":"pull_request","environment":"preview"},
  "environments": {
    "preview": {
      "agent":"investigator",
      "timeout_minutes":15,
      "readiness_timeout_seconds":900,
      "ci": {
        "token_env":"FROG_DEPLOYMENT_APP_PREVIEW_TOKEN",
        "url_templates":["https://pr-{pull_request}.preview.example.test"],
        "max_age_seconds":3600
      },
      "evidence":{"enabled":true,"retention_days":7,"mask_selectors":["[data-customer-details]"]}
    }
  }
}
```

Store a distinct random CI token of at least 32 characters through the evaluation
form and in your pipeline secrets. Each repository/environment needs an exclusive
reference and value. Frog encrypts it and does not send it to agents.

After deployment is ready, send `POST /api/change-evaluations/deployments` using
`Authorization: Bearer <CI token>` and JSON with `repository` (configured alias),
`environment`, `deployment_id`, `pull_request`, `head_sha`, `url`, `image_digest`
(`sha256:` plus 64 hex characters), `deployed_at` and `expires_at`. Use a full
40/64-character Git SHA and timezone-aware ISO timestamps. Expiry must be future
and within `max_age_seconds` of deployment (60–86400; default 3600).

A 202 receipt means the identity was stored, not that connectivity was probed.
Replaying the same deployment ID/body is idempotent; changed content returns 400.
Use the same ID/body on transport retries or temporary 503/Retry-After during
configuration activation. Receipts may arrive before or after evaluation
admission. A newer deployment on the same URL supersedes the previous receipt;
delayed older notifications do not reactivate it.

## Results and screenshots

PASS requires all criteria to pass. Any failed criterion determines FAIL;
otherwise missing observations produce INCONCLUSIVE. A successful agent process
does not imply a passing application. PR/base/head changes or an expired/replaced
CI deployment make the historical result noncurrent. Recovery retains admission
identity/deadline; it does not create another evaluator for an uncertain retry.
This preview uses one control-plane replica.

Enable **Conservar capturas por criterio** to retain PNG evidence. The evaluator
receives a synchronous Playwright capture helper and collects screenshots outside
Git. It masks password fields, `[data-frog-private]`, `[data-sensitive]` and
configured CSS selectors. Masks are a precaution, not proof of complete redaction
or authentic pixels. Use synthetic data and review evidence before trusting it.

Each PASS/FAIL criterion needs a screenshot when enabled. An unavailable browser
may report INCONCLUSIVE without fabricated images. Valid images produced before
a workflow failure are imported where possible; loss/OOM of a runtime before
collection can lose its unimported files.

The authenticated report gallery offers thumbnails, criterion, description,
dimensions, expiry, SHA256, enlargement and PNG download. The same gallery appears
in task details. There are no public image links. Limits per evaluation: 30 PNGs,
512 KiB each, 8 MiB total, 4096 pixels per side/eight million pixels. Only
nonanimated 8-bit RGB/RGBA PNGs are accepted; ancillary metadata is stripped.

PNG bytes are retained in Frog SQL storage for 1–30 days (default 7), survive
runner cleanup/restart, and are removed by the expiry sweep while historical
metadata remains. Reads reject expired content immediately with 410; retries do
not extend retention. Backups, downloaded copies and infrastructure logs need
their own retention. Object storage and full Playwright ZIP/HAR traces are pending.

Administrative API: `GET /api/change-evaluations/{id}/screenshots` lists metadata;
`GET /api/change-evaluations/{id}/screenshots/{image_id}` returns PNG, with
`?download=true` for attachment. Authentication is required; images outside the
evaluation return 404, expired images 410. Image responses use private/no-store.
