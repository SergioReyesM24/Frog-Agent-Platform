# Estructura del proyecto

La aplicación separa los contratos y servicios compartidos de los adaptadores externos. La carpeta `tests/` sigue las mismas áreas para que cada cambio tenga cerca sus pruebas de comportamiento.

```text
app/
  __main__.py                 CLI y composición para ejecución manual o polling
  runner.py                   proceso hijo para workflows Jira/Linear completos
  paths.py                    raíz de recursos empaquetados (PROJECT_ROOT)
  domain.py                   identidad de ejecución y modelos de trabajo
  configuration.py            carga de configuración de la plataforma
  agents/                      políticas, backends CLI, sesiones y MCP de agentes
  workflows/                   modelos, rutas, planes y motor de ejecución
  reviews/                     snapshot, ejecución y contratos comunes de review
  repositories/                catálogo, retención, namespaces y Git
    runtime.py                 preparación y ejecución local o Docker del repo
    git/                       workspace, autenticación y ejecución Git
  testing/                     perfiles de tests, setup y verificación RED
  runtime/                     AgentRunner, procesos, entornos y puente async
  integrations/
    trackers/lifecycle.py      estados y coordinación común del ciclo de ejecución
    trackers/{jira,linear}/    clientes, adaptadores, fuentes y reporting de tareas
    forges/{bitbucket,github}/ clientes, workspaces, review y publicación PR
  storage/                     persistencia y recuperación
  evidence/                    configuración, extracción y coleccionistas
  web/                         API, contratos HTTP, composición y dashboard
  run_registry.py              estado y eventos de ejecuciones en vivo

tests/                          pruebas organizadas en áreas equivalentes
prompts/                        prompts empaquetados por flujo o adaptador
workflows/                      flujos YAML empaquetados
sql/                             scripts de persistencia y migración
desktop-launcher/               lanzador de escritorio
docs/{architecture,guides,validation}/ arquitectura, uso e informes
```

## Dónde añadir una capacidad

- **Tracker:** añade su cliente y adaptador bajo `app/integrations/trackers/<nombre>/`. Ahí viven el protocolo remoto y su traducción a los contratos de trabajo comunes. Añade sus pruebas en `tests/integrations/trackers/<nombre>/`.
- **Forge o revisión de PR:** añade el cliente, lectura de snapshots y publicación en `app/integrations/forges/<nombre>/`; consume los contratos compartidos de `app/reviews/`. Añade pruebas en `tests/integrations/forges/<nombre>/`. La política y ejecución de review compartida pertenece a `app/reviews/`, no al protocolo del proveedor.
- **Backend o CLI de agente:** implementa el adaptador en `app/agents/` y registra su configuración allí. Las políticas de acceso y submission son contratos de agentes; no deben depender de un tracker.
- **Perfil o setup de tests del repositorio:** añade comportamiento común en `app/testing/` e integra su selección mediante configuración explícita. Sus pruebas van en `tests/testing/`.
- **Flujo de trabajo:** define modelos/rutas y pasos compartidos en `app/workflows/`; coloca en el adaptador únicamente la conversión desde el modelo remoto.
- **Proceso Git o workspace:** usa `app/repositories/git/`; el resto de la aplicación solicita operaciones de repositorio mediante ese límite.

## Organización y dependencias

Se organiza primero por familia de integración (`trackers` y `forges`) y después por proveedor. Una organización solo por proveedor agruparía en el mismo sitio capacidades distintas —por ejemplo, un tracker y una forge— y haría menos visible qué reglas son comunes. Dentro de cada adaptador, el código que depende de su API permanece junto; los contratos y políticas compartidos viven en sus áreas neutrales.

Como guía de dependencias, el dominio y los servicios compartidos no necesitan conocer clientes HTTP, SDKs ni convenciones de un proveedor. Los adaptadores traducen sus datos y aplican sus reglas; la composición selecciona e inyecta adaptadores y servicios. Esto describe la estructura actual del código, no una restricción automatizada por lint.

El ciclo de issues usa `TrackerLifecycleService` para reclamar una issue lista, ejecutar su operación y publicar el estado terminal. `TrackerLifecycle` define la transición semántica; cada adaptador la traduce a su mecanismo remoto, como etiquetas en Jira y Linear. La selección del resultado puede aportar estados de dominio adicionales, como evidencia pendiente, sin duplicar la secuencia común.

Las pruebas reflejan estas áreas en `tests/`: por ejemplo, `tests/workflows/`, `tests/repositories/`, `tests/agents/` y `tests/integrations/{trackers,forges}/`. Las pruebas de composición pueden cruzar límites cuando comprueban un recorrido completo con Git real y transportes externos simulados.

## Entrypoints y recursos

- `python -m app <issue-id>` ejecuta una tarea manual; `--source linear` selecciona Linear y `--repository` selecciona el repositorio. `python -m app run` inicia los workers configurados para Jira, Linear, Bitbucket y GitHub. La configuración predeterminada es `config.json` en el directorio de trabajo; `--config` permite indicar otra ruta.
- `python -m app.runner` recibe por stdin un `AgentExecutionSpec` portable junto a un contexto local y ejecuta `execute_task` en un proceso hijo. El servidor añade los argumentos privados de estado y cancelación; el worker no abre una segunda recuperación global del store.
- `python -m app.agents.mcp.launcher --mode <modo> --result-file <ruta>` inicia el servidor MCP de submissions usado por backends de agentes. El launcher limpia el entorno antes de cargar el servidor.
- `python -m app.integrations.trackers.jira.comment_server --issue-key <id> --endpoint <url> --capability <token>` inicia el servidor MCP de comentarios y acciones de sesión Jira.

`PROJECT_ROOT` en `app/paths.py` apunta a la raíz del proyecto, independientemente del directorio de trabajo. Se usa para recursos incluidos, como `prompts/` y `workflows/`; las rutas de configuración y estado pueden seguir siendo relativas al directorio elegido al lanzar la aplicación.

## Migración de rutas

Las rutas de módulos Python internos han cambiado: por ejemplo, `app.jira.client` pasa a `app.integrations.trackers.jira.client` y `app.agent_backend` a `app.agents.backend`. Los imports, mocks, loggers y comandos MCP del proyecto usan las rutas nuevas. Scripts externos que importen directamente esos módulos deben actualizar sus imports; no se conservan paquetes duplicados de compatibilidad. El entrypoint `python -m app`, las claves de configuración y los YAML de workflows conservan su uso.

## Validación de la reorganización

- Se recogen 575 tests bajo las carpetas nuevas.
- [Suite Linux](../validation/validacion-estructura-linux-2026-10-11.txt): **570 passed, 5 skipped**, 204 subtests, en una imagen reconstruida desde el Dockerfile, con Node 22.18.0 temporal y SHA256 verificada. Las omisiones son tres pruebas específicas de Windows y las dos integraciones opt-in ejecutadas aparte.
- Windows: la [ejecución completa inicial](../validation/validacion-estructura-windows-diagnostico-2026-10-11.txt) obtuvo **567 passed, 5 failed, 3 skipped**, 204 subtests. Los cinco fallos eran referencias a YAML basadas en la profundidad antigua de los tests, ya recogidos por ese proceso antes de corregirlas. Tras usar `PROJECT_ROOT`, la [revalidación de todo el grupo workflows](../validation/validacion-estructura-workflows-windows-2026-10-11.txt) obtuvo **56 passed**, 67 subtests, incluidos los cinco casos afectados. No se presenta esta revalidación parcial como una nueva suite completa. Las tres omisiones de la suite son el helper POSIX y las integraciones opt-in, que pasan por separado.
- [Smoke Docker](../validation/validacion-estructura-docker-smoke-2026-10-11.txt): **1 passed**; dependencias, RED/GREEN e informes externos.
- [PostgreSQL](../validation/validacion-estructura-postgres-2026-10-11.txt): **1 passed**; migración y recuperación de estado.
- Ruff pasa para `app`; imports y símbolos sin uso pasan en `app` y `tests`. Mypy pasa para los 98 archivos de `app`. El lint completo de tests conserva 13 avisos anteriores de estilo, variables de closures y atributos de fixtures; no se desactivaron reglas.
- Los comandos `--help` del entrypoint y ambos servidores MCP terminan correctamente. Los enlaces Markdown locales se comprobaron tras mover la documentación.

La imagen de pruebas pasa la opción de pip `--disable-pip-version-check` durante la instalación en lugar de exportar `PIP_DISABLE_PIP_VERSION_CHECK=1`: esa variable persistente se trataba como configuración sensible y redactaba el dígito `1` de los SHA durante las pruebas. Se conserva la redacción de configuración del runtime; la opción de instalación no se propaga a los procesos de tests. Se retiraron solo contenedores e imágenes temporales creados para validar esta reorganización.
