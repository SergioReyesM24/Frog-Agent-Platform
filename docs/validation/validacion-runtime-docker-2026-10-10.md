# Validación del primer hito Docker — 10 de octubre de 2026

> Registro histórico del primer hito. El cierre actual está en [estado-desacoplamiento.md](../architecture/estado-desacoplamiento.md), con suites Windows/Linux y comprobaciones reales Docker/PostgreSQL del 11 de octubre. Los fallos y límites descritos más abajo corresponden a esta ejecución inicial.

## Alcance implementado

`RepositoryRuntime` permite preparar dependencias y ejecutar tests sin que el motor de workflows conozca el cliente Docker, sus argumentos o sus montajes. El adaptador Docker construye desde un Dockerfile o usa una imagen preparada. La selección es global o por repositorio y explícita; sin configuración Docker se conserva el setup local Python actual.

Se integró en los workflows de Jira y las validaciones de correcciones de PR. Se conserva la lógica de PR, incluidos sus disparadores, reintentos y publicación. CodeRabbit sigue siendo exclusivamente una referencia funcional. RED/GREEN de Jira conserva sus reglas pytest, JUnit y protección de archivos por hash.

Se consideraron dos soluciones al fallo real de montaje bajo un bind de solo lectura: copiar el repo completo a un snapshot temporal, o crear puntos de montaje vacíos y retirarlos al terminar. Se eligió la segunda para evitar copiar el repositorio en cada ejecución. El adaptador solo retira directorios vacíos que ha creado, con `rmdir`; conserva los directorios y archivos existentes. Las dependencias y las salidas escribibles permanecen en volúmenes Docker.

## Comprobaciones

- Suite específica: configuración, integración del workflow, RED/GREEN, errores de colección, hashes protegidos, cancelación, presupuesto de tiempo y limpieza. Incluye una junction real de Windows para verificar que el contexto de build no copia datos externos.
- Prueba Docker real: build sobre `python:3.12-slim`, instalación de pytest en una `.venv` de la imagen, restauración de dependencias mediante volumen, RED y GREEN con informes JUnit fuera del worktree y comprobación de que no quedan sus contenedores. El test elimina su propia imagen; no elimina imágenes o contenedores ajenos.
- Ejecución conjunta final: **21 passed** con `FROG_DOCKER_TESTS=1` y los archivos `test_repository_runtime.py`, `test_runtime_integration.py`, `test_config_example.py` y `test_repository_runtime_docker.py`.
- Compilación de los cinco módulos Python afectados: correcta. `mypy` del módulo nuevo: correcto.
- Suite general: **388 passed, 12 failed**, una advertencia, 532,57 segundos. Esta ejecución precede al último ajuste de puntos de montaje y limpieza; esos ajustes se verifican con la suite específica y Docker real final. No se presenta la suite general como correcta.

## Fallos pendientes de la suite general

| Grupo | Casos | Evidencia |
| --- | --- | --- |
| Formato de commit | 1 | `test_app` espera `ABC-1: Change value`; `GitWorkspace` genera `[ABC-1] Change value`. La implementación de commits no cambió en este hito. |
| Redacción de fase | 1 | `test_app` espera `Phase: Codex`; la redacción actual devuelve `Phase: agent`. La regla de redacción no cambió en este hito. |
| Fixture de investigación | 9 | `run_investigation` en `test_bug_investigation.py` ejecuta `workflow.steps[0]` esperando un agente. El workflow actual empieza con `repository_setup`, por lo que no hay llamada al backend y el fixture produce `IndexError`. El YAML y ese fixture no cambiaron en este hito. |
| Texto del prompt de PR | 1 | `test_workflow_engine` busca la frase literal «todo el texto visible»; el prompt actual dice «todo el texto que leerá una persona». El prompt de PR no cambió en este hito. |

El chequeo `mypy` ampliado también señala un retorno `AgentResult | None` donde se declara `AgentResult`, dentro de `_run_agent` en `WorkflowEngine`. Ese retorno no fue modificado por la integración Docker.

Se mantienen estos fallos visibles: no se han eliminado tests ni relajado aserciones para obtener un resultado favorable. El resultado histórico de la auditoría original era otro estado del repositorio y no sustituye esta ejecución.

## Límites

La prueba real se ejecutó desde Windows con contenedores Linux; no certifica una ejecución del host nativo Linux. El primer hito cubre un contenedor de tests, no Compose, servicios auxiliares, agentes CLI u orquestador dentro de Docker. El setup local sigue siendo Python; los otros ecosistemas pueden usar Docker con una imagen y comando adecuados. No se implementaron todavía los otros adaptadores de la auditoría, como GitHub o Linear.

La configuración de ejemplo conserva `mode: "local"`; Docker se activa según la [guía de repositorios](../guides/docker-repositories.md). No se cambió la configuración operativa del usuario.
