# Third-party software

Frog's core is MIT licensed. That grant does not change the licenses of its dependencies, agent CLIs, operating-system packages or hosted model services. No model weights or customer credentials are distributed.

## Browser bundle

Jira, Bitbucket, GitHub and Linear SVG marks are bundled locally from [Simple Icons 11.15.0](https://github.com/simple-icons/simple-icons/tree/11.15.0/icons), with display colors added. Its CC0-1.0 text is retained in `licenses/simple-icons-CC0-1.0.txt`. Brand names and trademarks remain with their respective owners; their use identifies the configured integrations and does not imply endorsement.

The committed frontend bundles React, React DOM and Scheduler (MIT, Meta/Facebook and contributors), and Lucide (ISC, Lucide contributors; Feather portions MIT, Cole Bemis). Their complete distributed notices are retained in `licenses/`. Versions are fixed by `frontend/package-lock.json`; rebuild with `npm ci` and `npm run build` in `frontend/`. Development tooling has its own package metadata and is not bundled as an application runtime.

## Python distributions

`requirements-docker.lock` fixes the resolved Python versions; the two requirements files select control-plane and runner dependencies. Installed wheels retain their `.dist-info` license files. Principal runtime licenses include FastAPI/Pydantic/PyYAML/SQLAlchemy/MCP (MIT), Uvicorn/HTTPX (BSD-3-Clause), Kubernetes client (Apache-2.0), Cryptography (Apache-2.0 OR BSD-3-Clause), and Psycopg (LGPL-3.0-only). These examples are not an exhaustive transitive inventory. Inspect wheel metadata for the exact selected distribution, including `psycopg-binary`'s bundled libraries.

Psycopg is installed as a separate, replaceable Python distribution, without modifications. Source and corresponding notices are available from [Psycopg](https://github.com/psycopg/psycopg), the [versioned PyPI distribution](https://pypi.org/project/psycopg/3.3.6/) and [binary distribution](https://pypi.org/project/psycopg-binary/3.3.6/). Operators may rebuild the image with a compatible replacement; no technical restriction is added. Preserve installed notices when redistributing images.

## Images and executables

- The Compose runner target contains OpenAI Codex CLI 0.162.1 (Apache-2.0), installed unmodified from its versioned npm distribution. Source: [openai/codex](https://github.com/openai/codex). The Apache license is in `licenses/Apache-2.0.txt`; upstream package notices remain installed.
- The control plane copies Docker CLI 29.1.2 (Apache-2.0) from the digest-pinned official Docker image. Source: [docker/cli, v29.1.2](https://github.com/docker/cli/tree/v29.1.2). Its license is in `licenses/Apache-2.0.txt`.
- Pinned Python and Node base images include additional software under its own terms. Node's installed notices and Debian package copyright files remain in the images. Rebuilding requires access to package registries; digest-pinned bases and locked application versions do not make every Debian transitive package byte-for-byte reproducible.
- `runner-with-claude` is an optional operator-built target. Claude Code is governed by Anthropic's own terms and is **excluded** from the Compose alpha runner target. Frog's MIT license grants no right to redistribute that CLI. No image has been published by preparing this candidate.

This inventory records the packaging decisions and retained notices; it is not a certification of rights over private contributions or all future dependencies. A release review must inspect the actual selected artifacts and notices before publishing them.
