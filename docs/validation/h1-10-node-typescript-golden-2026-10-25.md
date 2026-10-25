# H1-10 — Golden real Node/TypeScript

Fecha: 25/10/2026. **PASS.** El usuario autoriza ambos pilotos en `Prueba-codex`, con agente real, commit/push, PR y review. Código Frog ejecutado: `f9eef615472848388e090b2eb40e9249bb88c5fa`.

## En qué consistía el hito

Demostrar API nativa → tarea durable → agente remoto → cambio TypeScript → dependencias/tests/build reales → commit/push → PR GitHub → review remota. No se modifica el motor para el lenguaje. Node ya está en el runner común; este hito no acredita por sí solo independencia de toolchain.

## Resultado trazable

| Dato | Valor |
|---|---|
| Repositorio / base | `SergioReyesM24/Prueba-codex`, `main` en `9888fa87e2606f96e8f43b4121425d2555e1d161` |
| Origen / scope | `native_api` / `polyglot-node-20261025` |
| Tarea | `nt_ca361f2728dc4f5eb85494b9d3dae27c` |
| Ejecución / intento | `bf4f8283-9f7d-4f2b-bc73-13d4880a0218` / 1 |
| Runtime Docker | `c39e33f56817efd6565e0ad37b60933f4e4230344440571d7824f44501cc0d4f` |
| Imagen guardada en spec | `frog-agent-runner:polyglot-base-20261025` |
| Image ID | `sha256:a01e02abfc49dea50d93e7675990c8b924dc6a0a132bb4162f4cafb2b647ff4b` |
| CLI / proveedor | Codex CLI `0.162.1`, Azure deployment `gpt-6-luna` |
| Stack efectivo | Node `20.20.2`, npm `10.8.2`, TypeScript `5.7.3`, Vitest `2.1.8` |
| Commit publicado | [`54317d3d8fed7258ce95c95de4a38dddca8f3bb3`](https://github.com/SergioReyesM24/Prueba-codex/commit/54317d3d8fed7258ce95c95de4a38dddca8f3bb3) |
| PR | [Prueba-codex #6](https://github.com/SergioReyesM24/Prueba-codex/pull/6), abierta y no draft |
| Resultado durable | `SUCCESS`, validación `PASS`, publicación `PUSHED`, runtime limpiado |

El agente crea siete archivos, todos bajo `pilots/node-ts/`: normalizador de etiquetas ASCII, tres tests Vitest, manifiesto/lockfile, configuración TypeScript, wrapper JUnit y `.gitignore` local. No cambia la aplicación Python, sus tests ni los manifiestos de la raíz. No se fusiona la PR ni se cambia `main`.

El control plane usa configuración temporal, SQLite y puerto 8094 aislados. No inicia pollers ni recibe tickets Jira/Linear. La primera preparación es un no-op explícito mientras no existe el manifiesto; después de la implementación ejecuta `npm ci`. El wrapper compila con TypeScript antes de ejecutar Vitest y recibe los placeholders del perfil `junit_command`. `setup`, `implement`, `setup-after-agent` y `tests` terminan correctamente. La plataforma, no un commit manual del coordinador, realiza commit, push y creación de PR.

## Aceptación independiente

Se clona el commit publicado en otro checkout detached y se verifica que su diff frente al baseline solo contiene `pilots/node-ts/`. Un contenedor nuevo sin credenciales recibe ese checkout en solo lectura y copia su contenido a tmpfs. Reinstala dependencias con `npm ci`, ejecuta build y tests: **3 tests JUnit PASS**, sin errores ni omitidos. Conserva la regresión del proyecto original: **81 tests Python PASS**. El checkout fuente termina limpio.

En esa copia efímera se hacen además dos probes, sin modificar GitHub:

- Normalizador sustituido por una implementación incorrecta: el wrapper devuelve exit 1, con **2 fallos `AssertionError`** de los 3 casos.
- Error sintáctico TypeScript: el build devuelve exit 2 y no deja un reporte JUnit que pudiera aceptarse como RED.

Se usan usuario 10001, raíz de solo lectura, tmpfs del runner y límites 2 CPU/4 GiB/256 procesos. El contenedor de aceptación tiene acceso a la red pública para descargar las dependencias fijadas; no es una prueba offline. El wrapper se invoca también con el archivo de tests seleccionado por ruta.

## Review y replay reales

`GitHubReviewProcessor` procesa solo la PR #6, sin arrancar descubrimiento/polling de otras PRs. La review usa otro contenedor Docker y Codex/Azure reales, con SHA base/head fijados. Ejecución `review-0164f0d5e88a2b4dbbd9f632-1`: `SUCCESS`, cleanup confirmado. La publicación queda como [comentario automático de review](https://github.com/SergioReyesM24/Prueba-codex/pull/6#issuecomment-6399351899), sin hallazgos. No se presenta como aprobación formal de GitHub; el reviewer declara lectura de código y no ejecuta tests.

El replay terminal de `POST /api/tasks` con la misma clave conserva tarea, execution e intento. Se vuelve a publicar la misma submission de review usando un snapshot fresco, sin invocar el modelo: los IDs de comentarios permanecen `6399351899` y `6399352027`, sin duplicados.

## Reproducción y límites

Harnesses locales ignorados: `docs_local/polyglot_20261025/run_pilot.py`, `review_pilot.py` y `accept_pilot.py`; estado, tokens y DB no se versionan. Artefactos de este ensayo bajo su subdirectorio `node/`: `result.json`, `workflow-summary.json`, `review.json`, `review-replay.json`, `acceptance-report.json` y log de aceptación. Preparación acotada de harnesses por GPT-6 Luna con razonamiento alto, con revisión y ejecución supervisadas por el coordinador.

Esta evidencia cubre el workflow simple de cambios, no un bug completo RED/GREEN con tracker real ni restart durante esta ejecución. El probe de aserción es independiente del workflow. No se acredita Kubernetes/EKS, otros proveedores, versiones arbitrarias de Node o aislamiento entre agente y tests. Go queda pendiente de H1-11; se comprobó que no está instalado en esta imagen común. No hay cambios de Protocols ni código de producción en H1-10.
