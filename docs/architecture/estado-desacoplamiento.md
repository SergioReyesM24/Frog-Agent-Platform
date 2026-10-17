# Estado de implementación del desacoplamiento

Revisión de cierre del 11 de octubre de 2026. La [auditoría original](auditoria-arquitectura-2026-10-09.md) describe el estado anterior. La revisión de sus criterios encontró y corrigió garantías incompletas: ejecución común de revisión GitHub, JSON validado de CLI sin MCP, disponibilidad real de terminal y aislamiento físico/recuperación por conexión. Las suites actuales de Windows y Linux pasan. También pasan las comprobaciones reales de Docker y PostgreSQL sobre el código actual, completando la validación del primer hito y de los criterios de desacoplamiento descritos aquí.

Decisiones confirmadas: CodeRabbit sirve como referencia, sin integración. Se conserva la política actual de PR. Docker se prioriza para dependencias y tests, dejando agentes y orquestador fuera de este primer hito.

La reorganización posterior por familias de interfaces está descrita en [estructura-proyecto.md](estructura-proyecto.md), con su validación específica. Las ejecuciones que siguen documentan el cierre funcional previo a esa reorganización.

## Seguimiento de los 18 hallazgos

| Hallazgo | Frontera implementada | Evidencia y límites |
|---|---|---|
| A01 Motor conoce proveedor | Planners inyectan políticas, prompts y resultados | Motor independiente de Jira/Bitbucket; pruebas de planners y motor |
| A02 CLI/MCP deducen permisos | AgentPolicy explícita, registro y CommandCliBackend configurable | JSON sin MCP validado por los mismos esquemas; CLI real de prueba y sesiones configurables por rol |
| A03 Jira exige Bitbucket | Jira exige `jira_projects` y resuelve claves mediante RepositoryCatalog | Repositorios Git de cualquier host; no queda resolución implícita Jira→Bitbucket |
| A04 Python obligatorio | RepositoryTestProfile explícito; Python/JUnit y Docker en implementación/composición | Linear y Node real prueban RED/GREEN en ambos sistemas |
| A05 Corrección exige Jira | Política de commit inyectable | Opción neutral probada; Bitbucket conserva su política por defecto |
| A06 Contratos de PR | Identidad, snapshot, anclas, executor y publisher neutrales | GitHub usa WorkflowEngine con CLI real de prueba y JSON validado; Bitbucket consume la misma operación, preservando publicación |
| A07 Formatos remotos en storage | NormalizedFixRequest y cola por RunIdentity | Parsing fuera de storage; fuentes/conexiones aisladas y migración histórica |
| A08 Orquestador monolítico | execute_task con reporter, planner y factories | Jira/Linear comparten caso de uso; Git y Node reales |
| A09 Retención/reanudación | Registro, entorno y validación inyectados | Disponibilidad usa el mismo resolver que launch y exige CLI, terminal y sesión gráfica Linux; pruebas de ambos hosts |
| A10 Git conoce proveedores | Credenciales, autenticación y ejecución Git neutrales | Git Windows real y helper POSIX; metacaracteres tratados como datos |
| A11 Evidencias Elastic/Jira | EvidenceQuery neutral; Elastic/JSON; resolver Jira en su adaptador | Linear con JSON real y contexto de proyecto de la issue |
| A12 Persistencia SQLite | SQLAlchemy SQLite/PostgreSQL; transacción física SQLite | Rollback DDL y claim exclusivo probados; PostgreSQL 16 real verifica migración legacy, adopción de conexión, claim y recuperación COMMITTED tras reinicio |
| A13 Servidor/dashboard | Acciones, presentadores, workers y routers inyectados | JS real conserva fuente/conexión; admite resume de un tercer CLI |
| A14 Convenciones implícitas | WorkKind/config y pasos semánticos | Follow-up independiente del nombre del workflow y de tipos Jira |
| A15 Procesos/deadlines | Presupuesto total y cancelación/timeout Git | Setup agotado impide tests; limpieza de árbol real en ambos sistemas |
| A16 Secretos/identidad | Autenticación explícita y conexiones por identidad | Claims, clones, ramas y worktrees aislados por fuente/conexión; recuperación de SHA legacy tras reinicio probada sin repetir agente |
| A17 Snapshot/anclas PR | Refs/comentarios revalidados; líneas añadidas; snapshot Git completo | HEAD, código y archivos nuevos protegidos; GitHub detecta edit/touch/delete/add |
| A18 Redacción/documentación | Redacción compartida sin dependencia Git ni sustitución global de nombres | Guías de CLI, perfiles, Docker y Linear actualizadas |

## Validación actual

Dependencias fijadas con requirements-docker.lock. Windows usa la .venv del proyecto; Linux usa un entorno temporal Ubuntu/WSL. El Python global permanece sin modificaciones.

| Comprobación | Resultado | Informe |
|---|---|---|
| Suite Linux, Python 3.12.3 y Node temporal | **569 passed, 5 skipped**, 204 subtests; 125,09 s | [Linux](../validation/validacion-suite-linux-final-2026-10-11.txt) |
| Recuperación COMMITTED legacy tras reinicio, Linux | **1 passed**, 1,20 s; test añadido después de recoger la suite completa | [Recuperación Linux](../validation/validacion-recuperacion-linux-2026-10-11.txt) |
| Recuperación COMMITTED legacy tras reinicio, Windows | **1 passed**, 2,88 s; test añadido después de recoger la suite completa | [Recuperación Windows](../validation/validacion-recuperacion-windows-2026-10-11.txt) |
| Suite Windows, Python 3.12.10 | **571 passed, 3 skipped**, 204 subtests; 502,14 s | [Windows](../validation/validacion-suite-windows-final-2026-10-11.txt) |
| Docker Linux 29.1.2, cliente Windows | **1 passed**, 7,58 s; dependencias, RED/GREEN, JUnit externo y retirada de contenedores propios | [Docker actual](../validation/validacion-docker-final-2026-10-11.txt) |
| PostgreSQL 16 Alpine en Docker | **1 passed**, 1,13 s; migración y recuperación persistida | [PostgreSQL actual](../validation/validacion-postgres-final-2026-10-11.txt) |
| Mypy app | Sin errores, 89 archivos | python -m mypy app --follow-imports=silent |
| Ruff app | Sin errores | python -m ruff check app |

Las cinco omisiones Linux son tres comprobaciones específicas de Windows y Docker/PostgreSQL opt-in. Node está incluido en esta suite mediante un runtime temporal cuya SHA256 se contrastó con la distribución oficial de [Node 22.18.0](https://nodejs.org/en/blog/release/v22.18.0), la misma versión de Windows. Los entornos temporales de esta validación se eliminan al terminar. La comprobación adicional de recuperación se mantiene separada; no se suma como si perteneciera a la suite recogida anteriormente.

Las tres omisiones de Windows son el helper POSIX y las integraciones opt-in Docker/PostgreSQL. Las suites emiten un aviso de deprecación Starlette/httpx. No se debilitaron pruebas, tipos, validaciones ni linters. Los diagnósticos del 11 de octubre se conservan como históricos: revelaron asserts de rutas antiguas, identidad Git local de fixtures y la regresión de la fuente `.env.agent`, ya corregidos. Las pruebas actuales conservan esa fuente local explícita, y el dashboard muestra el nombre lógico del repositorio en lugar del digest del clone.

Las integraciones opt-in se ejecutaron después, separadas de las suites completas. Docker construyó la imagen temporal, instaló pytest, ejecutó RED y GREEN con un workspace cuyo path contiene espacios y verificó JUnit y limpieza. PostgreSQL usó un contenedor temporal con puerto vinculado a localhost y un esquema único: conservó el payload legacy al migrarlo y recuperó el claim COMMITTED con su SHA al reabrir RunStore. El primer intento reveló que el test consultaba la columna antigua `comment` después de renombrarla a `payload`; se corrigió la assertion para exigir el esquema neutral actual y el ID textual, conservando el contenido. Se conserva el [diagnóstico](../validation/validacion-postgres-diagnostico-2026-10-11.txt). Se eliminaron únicamente los contenedores y recursos temporales de estas pruebas.

## Decisiones y revisión

Se comparó un flag prepared coordinado por callers con una operación autónoma del perfil. Se eligió que validate_repository prepare y valide dentro del mismo presupuesto: puede repetir setup, pero evita una caché obsoleta si el agente cambia manifiestos o lockfiles. Un script Python ordinario puede validar una tarea; no acredita RED sin la evidencia JUnit exigida.

GitWorkspace.snapshot concentra HEAD, paths, diff y hashes de contenido. Comparar solo nombres y diff no detectaba cambios en archivos nuevos sin seguimiento. El verificador añade la protección de tests RED; la publicación ordinaria usa el mismo snapshot antes de commit. Bitbucket y GitHub comparten comparación de comentarios independiente del orden HTTP.

La revisión común usa ese mismo snapshot antes y después del agente, incluido HEAD detached. Una mutación o submission inválida convierte tanto el resultado como el registro persistido en FAILED. El CLI configurable puede entregar JSON sin MCP; los esquemas y validaciones son compartidos. La persistencia de sesión se configura por rol, sin inferirla del ejecutable ni alterar permisos.

Se comparó aislar solo los worktrees con aislar también los clones. Se eligieron clones en `.connections/<connection-digest>/repos/<repository-digest>` y ramas generadas `agent/<connection-digest>/<task-id>`, porque Git comparte refs entre worktrees de un mismo repositorio. Los nombres compactos evitan sobrepasar límites de ruta en las refs de Windows; Git for Windows recibe `core.longpaths=true` por invocación para checkout de archivos anidados. Esto no garantiza raíces de instalación arbitrariamente largas. El prefijo de ramas pertenece a GitWorkspace; distinguir una rama generada de una explícita evita publicar antes de los gates. La recuperación usa registros de la identidad exacta y verifica repositorio, origin, paths y base branch. Una corrección COMMITTED puede conservar su SHA desde el mirror legacy validado, sin borrar el original.

SQLite inicia una transacción física antes del DDL. Un fallo inyectado tras rename/create/copy revierte esquema, PK y filas; el reintento conserva el estado y completa la migración. Sigue la [documentación transaccional SQLAlchemy/SQLite](https://docs.sqlalchemy.org/en/21/dialects/sqlite.html#enabling-non-legacy-sqlite-transactional-modes-with-the-sqlite3-or-aiosqlite-driver).

La revisión de agentes y coordinador comprobó contratos, consumidores, aislamiento, publicación y portabilidad. El código estaba inicialmente sin seguimiento en Git: no existe una versión anterior rastreada para certificar un diff. No se incorporaron secretos ni se hicieron commits masivos.

## Contraste de los criterios originales

Se inspeccionaron las implementaciones y los cuerpos de tests, además de comprobar sus resultados en los informes actuales. Las referencias siguientes son evidencia de cada frontera, no una afirmación de integración con cuentas externas reales. Los transportes HTTP de proveedores se simulan; Git, procesos CLI y Node se ejecutan realmente.

| Criterio original | Evidencia concreta actual |
|---|---|
| GitHub comparte revisión y esquemas | `test_github_snapshot_uses_shared_workflow_and_fake_cli_before_publishing`: invoca `execute_pr_review`, WorkflowEngine, un proceso CLI y publisher neutral; verifica identidad y prompt sin Bitbucket. `test_pr_review.py` comprueba integridad y estados FAILED persistidos. |
| Linear comparte el flujo de bugs protegido | `test_linear_bug_uses_node_profile_and_requires_real_red_before_implementation`, con RED de aserción y RED inválido: verifica ejecución/bloqueo de implementer y reviewer, gates y contenido. |
| Corregir una PR sin tracker | `test_neutral_commit_policy_fixes_and_pushes_branch_without_tracker_key`: rama `feature/free-form`, commit, push y respuesta con SHA. La política Bitbucket por defecto sigue exigiendo Jira. |
| Python y otro ecosistema | Las suites de orquestación usan Python y `test_linear_node_bug.py` usa Node/JUnit a través del mismo motor y perfiles distintos. Node estuvo incluido en la suite Linux actual. |
| CLI sin MCP y permisos explícitos | `test_configured_cli_returns_schema_validated_json_submission` cubre cinco modos con procesos reales; tests de salida inválida y `test_command_cli_uses_explicit_argv_and_rejects_unenforced_read_only` comprueban rechazo. La sesión transient se configura explícitamente por rol. |
| Git/procesos reales y acciones por host | Suites completas Windows/Ubuntu, limpieza de árboles de procesos y helper de credenciales; test Windows de checkout/commit/push con archivos largos. `test_launcher_availability_uses_same_cli_and_terminal_resolution_as_launch` verifica CLI, shell/terminal y sesión gráfica. |
| IDs coincidentes aislados | Tests de cursores y fix requests por conexión en `test_persistence.py`, recovery de claims scoped en `test_bitbucket_fix.py`, y `test_same_external_id_uses_isolated_repositories_and_branches`, que publica contenido diferente para conexiones/fuentes distintas. |
| Reinicio idempotente tras commit/push/comentario | `test_committed_legacy_sha_survives_restart_without_rerunning_agent` verifica store y processor nuevos, mismo SHA, push y reply sin repetir backend; se ejecutó aparte en ambos sistemas. También pasan los casos de push fallido y fallo de respuesta tras reinicio. |
| Nuevos proveedores sin parsing remoto en storage | `NormalizedFixRequest`/`RunIdentity` delimitan persistencia; el parsing está en adaptadores. `engine.py` y `task_execution.py` no importan trackers ni forjas. Los tests de composición Jira/Linear con URL GitHub verifican clone, push y reporte sin API Bitbucket ni credenciales del tracker en Git. |

Tras iniciar Docker Desktop, `docker info` confirmó el motor Linux 29.1.2. Las dos pruebas opt-in pendientes se ejecutaron y pasaron; los informes anteriores de ausencia del daemon quedan como históricos.

## Límites del primer hito

- Linear tiene ejecución manual, sin poller ni dashboard propio. GitHub aporta revisión/publicación por adaptador, sin poller ni GitHub Issues. Son ampliaciones de producto sobre las fronteras disponibles.
- Docker ejecuta un contenedor por repositorio. Compose y servicios auxiliares no están modelados. Sin Dockerfile se proponen imagen preparada, Dockerfile de tests o setup local explícito, sin instalaciones silenciosas. BuildKit secrets no está implementado.
- Las APIs de PR no dan una transacción para todos los comentarios: revalidar antes de escribir reduce la ventana de concurrencia, pero un cambio posterior puede causar publicación parcial.

Guías: [Docker](../guides/docker-repositories.md), [perfiles](../guides/repository-test-profiles.md), [CLI](../guides/adaptadores-cli.md), [Linear](../guides/linear.md). La [validación Docker inicial](../validation/validacion-runtime-docker-2026-10-10.md) y el [checkpoint de 499 pruebas](../validation/validacion-suite-2026-10-10.txt) se conservan como evidencia histórica.
