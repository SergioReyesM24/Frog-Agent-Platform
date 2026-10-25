# H1-09 — Fallos y continuidad del entorno por proyecto

Fecha: 25/10/2026. Base de implementación: `b88a58b` (H1-08).

## En qué consistía el hito

Verificar que añadir una imagen por repositorio conserva el lifecycle existente de timeout, cancelación, fallo de preparación/validación, reintento, recovery y limpieza tras guardar resultados. Proteger específicamente la elección de imagen durable cuando cambia la configuración del servidor.

Se amplían pruebas de servicios existentes, implementadas por GPT-6 Luna con razonamiento alto y revisadas por el agente principal. Se corrige además un fallo concreto de construcción de argumentos Docker. No se añade un segundo lifecycle, Protocol ni acceso a Docker/Kubernetes desde el agente.

## Comprobaciones de imagen durable

| Recorrido | Evidencia |
|---|---|
| Admisión nativa | El spec guardado en SQLite conserva la imagen seleccionada |
| Fallo de dispatch, reinicio lógico y replay idempotente | Se cambia la configuración de v1 a v2; el replay conserva ejecución e imagen v1, sin otra fila de tarea/ejecución |
| Retry explícito tras un intento terminal | El nuevo intento elige v2 y el spec del intento v1 queda idéntico |
| Continuación de conversación | Tras cambiar la configuración a otra imagen, el turno nuevo conserva la imagen del spec inicial |

Archivos: [servicio nativo](../../tests/runtime/test_native_tasks_service.py) y [conversaciones](../../tests/runtime/test_conversations.py). Se amplían casos existentes y se añade un caso de retry; no se presentan como cuatro tests nuevos independientes. La preparación del servicio nativo está simulada en su fixture: estas pruebas acreditan persistencia/replay, mientras que la selección real de configuración se prueba en `AgentExecutionSpec.from_task` en H1-08. El reinicio aquí recrea el servicio, no reinicia un contenedor real.

## Regresiones del lifecycle conservadas

La revisión encontró que insertar el checkpoint con `args.index(image)` podía localizar un argumento anterior igual al nombre de imagen. Con la imagen válida `create`, el flag se colocaba antes de `docker create` y el lanzamiento fallaba. Se añade ahora el flag antes de incorporar imagen/argumentos del worker, sin buscar por valor. La nueva regresión usa `create`, un spec consistente persistido en SQLite y Codex/checkpoint; comprueba orden del comando y spec descargado en bootstrap. No necesita una llamada real a Azure.

- Timeout de preparación comparte presupuesto con tests; no arranca la validación si se agotó el presupuesto (`test_validation_does_not_start_tests_after_setup_consumes_deadline`).
- Setup fallido no continúa instalación, y el clasificador JUnit separa aserciones de errores de infraestructura. No se acepta un error de runtime, compilación o reporte ausente como prueba RED (`test_junit_reports_distinguish_green_assertion_red_and_infrastructure`, `test_runtime_configuration_failure_is_not_accepted_as_red`). Esto no acredita todavía un build Go fallido con conversión JUnit real.
- Docker preserva contenedores si no puede leer logs y realiza cancelación explícita; no limpia por una mera desconexión de observación (`test_log_read_failure_preserves_exited_container_for_recovery`, `test_paused_observation_preserves_runtime_for_recovery`).
- Kubernetes simula OOMKilled, DeadlineExceeded y Job ausente: resultado FAILED/INTERRUPTED durable y cleanup idempotente. Recovery adopta Jobs/containers creados antes de guardar su runtime ID; no crea reemplazos. Las API Kubernetes son simuladas, no un cluster real en este hito.
- El runtime de prueba comprueba que la ejecución está terminal antes de cleanup (`test_runtime_identity_is_committed_before_observation`); fallos de logs/API conservan runtime para retry. La cancelación que gana tras launch limpia el runtime que quedó sin adjuntar (`test_cancellation_winning_after_launch_cleans_unattached_runtime`).

## Validación

Las dos suites de servicio/conversación pasan **36 tests**, con Ruff aprobado. La ejecución conjunta de `tests/runtime`, `tests/testing` y `tests/architecture` pasa **273 tests y 37 subtests**, con 46 omitidos opt-in; detalles y comando en [H1-08](h1-08-project-runner-images-2026-10-25.md). Esa ejecución precede a la corrección puntual del orden de argumentos. Tras corregirla, `test_docker_agent_runner.py` y `test_runtime_input.py` pasan **30 tests y 16 subtests**, con Ruff y diff aprobados. Mypy de H1-08: 153 archivos sin errores; la corrección posterior solo cambia el orden de construcción de la lista.

También se ejecuta `tests/integrations/trackers` y `tests/storage/test_recovery.py`: **141 tests y 24 subtests aprobados**, 373,57 s. Cubre regresiones de los consumidores Jira/Linear de la preparación común y recuperación de storage. Log local: `docs_local/pytest-h109-trackers-2026-10-25.txt`. No se amplía ni repite la suite global después de estas comprobaciones dirigidas.

## Límites restantes

No se repite el golden externo ni se anuncia toolchain independiente validada de extremo a extremo: corresponden a H1-10/11. El smoke Go de H1-08 prueba compilador, RED/GREEN y build dentro de Docker, con dependencia solo de biblioteca estándar; no prueba JUnit Go ni agente real. La desaparición del runtime pierde cambios sin commit, y los tags mutables siguen pudiendo cambiar de contenido. No se implementan snapshots portables ni aislamiento entre agente y tests.
