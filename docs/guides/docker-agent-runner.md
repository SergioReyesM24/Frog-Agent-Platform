# Docker para AgentRunner

Para continuar una tarea Codex después de eliminar su contenedor, usa [conversaciones de agentes](agent-conversations.md). Cada mensaje crea una ejecución y un contenedor nuevos; el historial del proveedor se restaura desde un checkpoint de RunStore y el código desde Git. El rechazo de workspaces retenidos descrito en esta guía corresponde al mecanismo legacy local.

El backend Docker de `AgentRunner` ejecuta un workflow Jira o Linear completo en un contenedor Linux efímero. También puedes ejecutar la review de PR en Docker con `review_runner.backend: "docker"`; ese recorrido usa `ReviewExecutionSpec`, clona los SHA base/head, ejecuta el reviewer en modo read-only y devuelve una `ReviewSubmission`. GitHub o Bitbucket vuelven a validar la PR y publican desde el control plane.

## Requisitos

- Docker Engine accesible desde el proceso servidor, con imágenes Linux habilitadas.
- El remoto Git debe ser accesible desde el contenedor y tener una URL portable, preferiblemente HTTPS.
- Credenciales de agentes y Git disponibles para el container. Las credenciales de tracker permanecen en el servidor.
- El control plane conserva el historial en SQLite local o en una base de datos de red. El contenedor no recibe acceso a esa base.
- El contenedor debe alcanzar el listener HTTP del control plane para descargar su input al arrancar.

Construye la imagen desde la raíz del repositorio:

```powershell
docker build -f Dockerfile.runner -t frog-agent-runner:latest .
```

Activa el backend en `config.json`:

```json
{
  "agent_runner": {
    "backend": "docker",
    "image": "frog-agent-runner:latest",
    "control_plane_url": "http://host.docker.internal:8000",
    "environment": [],
    "ticket_environment": [],
    "git_author_name": "Frog Agent",
    "git_author_email": "frog-agent@users.noreply.github.com",
    "timeout_seconds": 7200
  },
  "review_runner": {
    "backend": "docker",
    "git_credentials": {
      "username_env": "GIT_READ_USERNAME",
      "password_env": "GIT_READ_TOKEN"
    }
  }
}
```

Si omites `review_runner.backend`, hereda `agent_runner.backend`. Puedes seleccionar `local`, `docker` o `kubernetes` explícitamente. Para repositorios privados configura `git_credentials` separadas de solo lectura. No uses tokens de publicación GitHub/Bitbucket para clonar: permanecen en el control plane.

El worker recibe únicamente los nombres de las credenciales de Git y del backend del agente configurado para `reviewer`; los valores los importa el runtime. El contenedor no recibe tokens de GitHub/Bitbucket para publicar, credenciales de tracker o de DB, ni monta el checkout local. El control plane conserva la lectura y publicación de datos de forge.

El backend Docker de reviews exige una URL Git HTTPS sin usuario, contraseña, query ni fragmento. La autenticación para clonar se inyecta por las dos variables de `review_runner.git_credentials` y se retira del entorno antes de lanzar el agente.

Codex 0.162.1 usa Bubblewrap para sus comandos de solo lectura, pero Docker sin privilegios puede denegar los namespaces necesarios. En runners remotos Frog aplica Landlock al proceso Codex completo y sus descendientes antes de invocarlo sin el sandbox anidado. Solo su home temporal, el directorio temporal y `/dev/null` admiten escritura; el repositorio y sus metadatos Git siguen protegidos. Se exige Linux con Landlock ABI 3 o posterior y separación entre workspace y home/tmp; si falta esa protección, el proceso falla sin ejecutar el agente. No requiere privilegios adicionales, socket Docker ni cambios en seccomp. La comprobación posterior del snapshot Git se mantiene como protección adicional.

El daemon debe poder obtener esa imagen. Si el servidor usa un daemon remoto, publícala en un registry accesible por ese daemon.

`control_plane_url` es la URL accesible desde el contenedor. Si se omite al iniciar Frog, se usa `http://host.docker.internal:<puerto del servidor>`; para un daemon remoto configura una dirección que alcance al control plane. El listener predeterminado de Frog es `127.0.0.1`: configura `ORCHESTRATOR_HOST` con una interfaz accesible desde Docker, por ejemplo `0.0.0.0`, y permite ese puerto en la red utilizada. En una ejecución manual con Docker también debe estar activo un servidor Frog con acceso a la misma DB. Reconstruye la imagen al actualizar este protocolo de bootstrap.

## Credenciales y repositorios

El contenedor importa por nombre las credenciales necesarias, sin guardar valores en `AgentExecutionSpec` ni en el JSON enviado al worker:

- Codex CLI con OpenAI: `OPENAI_API_KEY`.
- Codex CLI con Azure OpenAI: `AZURE_OPENAI_API_KEY`, seleccionando Azure y el deployment en el asistente.
- Claude Code: `ANTHROPIC_API_KEY`.
- Git: las referencias de `repositories.<nombre>.credentials`, o las variables Bitbucket que utilice la configuración.
- Integraciones extra: declara nombres adicionales en `agent_runner.environment`.

`JIRA_URL`, `JIRA_TOKEN`, la variable de token configurada para Linear y la variable de conexión de la DB no se reenvían al container. Tampoco pueden añadirse mediante `environment` o `ticket_environment`: la validación rechaza esas referencias. La configuración enviada al worker omite las secciones de conexión de Linear/Jira.

Para Azure, Codex usa el deployment como modelo y el endpoint Responses v1 del recurso (`/openai/v1`). La URL y el nombre del deployment se serializan como configuración; el valor de la clave solo se importa al contenedor como variable de entorno.

`agent_runner.ticket_environment` selecciona variables del servidor que se escriben en un `.env.agent` temporal dentro de `/workspace`. Úsalo solo para valores que necesite el workflow del ticket; no se serializan en el input.

Un repositorio configurado solo por ruta local se rechaza antes de persistir el intento. El contenedor no comparte llaves SSH ni el agente SSH del host: configura una URL HTTPS y credenciales Git inyectadas en runtime. Las ejecuciones que dependan de un workspace retenido para continuar también se rechazan en este backend.

Los commits usan `git_author_name` y `git_author_email` de `agent_runner`, que por defecto identifican al bot como Frog Agent. Configura esos campos para asignar otra identidad; no se lee ni monta el `.gitconfig` global del servidor.

## Persistencia y eventos

El runner mantiene un SQLite temporal en `/tmp`, dentro del tmpfs del contenedor. Cada evento relevante de workflow, paso, resultado de agente, commit o push envía las filas de historial afectadas mediante eventos JSON versionados por `execution_id` y secuencia. El proceso servidor deduplica e importa esas filas inmediatamente. Un mapa durable de IDs por ejecución permite actualizar las mismas filas cuando llegan nuevos cambios o el historial final. La imagen no monta `/frog-data` ni recibe `database_url`, `DATABASE_URL` o credenciales de base de datos.

`LocalAgentRunner` usa el mismo almacén temporal para el historial de workflow y lo devuelve por el mismo canal. En modo local todavía pasa el `RunStore` del servidor a la política de retención de workspaces: esa política consulta el workspace retenido antes del trabajo y guarda su registro/outcome al terminar. Es la única escritura de estado del servidor que permanece en el proceso hijo local; Docker usa retención efímera y no hace esas operaciones.

El historial se envía en fragmentos para mantener acotado cada frame stdout. Los fragmentos también se guardan en la DB; el frame final los valida e importa en una transacción. El receptor avanza su cursor después de procesar el evento y conserva en orden los pendientes si falla la persistencia. Reintenta al recibir más salida y hasta tres veces al cerrar el canal. Mientras el workflow corre, el proceso servidor recibe también los eventos de estado existentes. Si el runtime termina sin entregar el historial final, la finalización atómica cierra los workflows y pasos recibidos que sigan en `RUNNING`.

La ejecución conserva `validation_status` y `publication_status` independientes de su estado global, además de la rama y commit resultantes. La API y el dashboard exponen los estados, el backend, runtime ID y SHA base disponibles. Así, una ejecución puede estar `FAILED`, con validación `FAILED` y publicación `PUSHED`.

Cada container nuevo clona el repositorio; no reutiliza el filesystem del intento anterior. El control plane resuelve antes del lanzamiento la rama de trabajo y su HEAD remoto, y persiste el `start_commit_sha` exacto en `AgentExecutionSpec`. Una rama remota existente continúa desde su HEAD; si aún no existe, la ejecución parte de `base_commit_sha`. El worker comprueba ese SHA al reconstruir el checkout y antes de publicar. Si la rama cambió mientras trabajaba, la ejecución falla con `REMOTE_BRANCH_MOVED`; no hace pull, merge, rebase ni force push. Las ejecuciones locales siguen usando sus workspaces retenidos. Kubernetes aplica la misma semántica con Jobs y `emptyDir`; consulta [su guía](kubernetes.md).

El worker Docker emite solicitudes semánticas de reporting (`completed`, `failed`, investigación y etapas de bugs). El control plane las persiste, valida y ejecuta con su propio `TaskReporter` y la identidad original del ticket. Guarda la confirmación de publicación para deduplicar reenvíos confirmados. El modo local conserva su reporting directo y sus capacidades de retención de workspaces.

El canal semántico es independiente de stdout; stdout es el transporte actual de los runners local y Docker. Un runner remoto podrá enviar los mismos eventos por HTTP sin cambiar su formato.

### Fiabilidad del historial ante una caída abrupta

El `finally` todavía envía un historial final como comprobación adicional, pero los inicios de workflow/paso y los resultados de pasos/agentes ya recibidos no dependen de él. Si muere el container, se conserva lo recibido y se cierran los pasos incompletos. Si muere el servidor, Docker conserva los logs; la nueva supervisión los reproduce desde el principio y la DB deduplica los eventos ya confirmados. Todavía no hay ACK al worker ni transporte HTTP de eventos.

Cada comentario remoto lleva una marca estable por ejecución y secuencia. Antes de publicar, el adaptador consulta las páginas de comentarios y adopta uno que ya contenga la marca. Esto cubre la caída entre publicar y guardar la confirmación. El modo local conserva su reporting directo; la reconciliación de comentarios se aplica al protocolo del worker Docker.

## Identidad y recuperación del runtime

`TaskRuntimeBackend` representa el workflow completo y está separado de `ExecutionBackend`, que ejecuta una invocación CLI. Docker implementa `launch`, `find`, `status`, `observe`, `cancel` y `cleanup`.

El servidor persiste primero la ejecución `QUEUED` y el backend. El spec queda en `task_executions` y la configuración portable del worker en `runtime_inputs`. Después hace `docker create`, guarda el ID y los metadatos del canal, y pasa la ejecución a `RUNNING` antes de hacer `docker start`. Docker recibe solo el `execution_id`, la URL del control plane y un token de bootstrap en `FROG_RUNTIME_TOKEN`; no recibe el JSON en una variable de entorno ni por argumentos.

Al arrancar, el worker hace `GET /runtime/executions/<execution_id>/spec` con el token como Bearer. La DB conserva únicamente su hash, vinculado a esa ejecución, con caducidad de 15 minutos. Solo permite descargar el input de una ejecución `QUEUED` o `RUNNING`; una ejecución terminal ya no lo entrega y la limpieza elimina la configuración de bootstrap. La respuesta lleva `Cache-Control: no-store`. El worker reintenta errores de transporte y respuestas 5xx durante cinco minutos, no sigue redirecciones y elimina el token del entorno antes de ejecutar agentes. El endpoint no entrega credenciales de DB ni del tracker. `docker logs --follow` sigue transportando los eventos de ejecución.

`runtime_metadata` conserva únicamente datos del runtime, como token del canal de eventos, fecha de creación y timeout. No guarda `LocalRunnerContext`, rutas de instalación, checkout o configuración del host. El recovery usa la identidad persistida y el spec; no necesita reconstruir archivos de la máquina anterior. Al abrir una DB existente se elimina el antiguo campo `local_context` de las ejecuciones Docker. El backend local mantiene su contexto de filesystem.

Los containers tienen nombre determinista y etiquetas con `execution_id`, intento y token del canal. Si Frog cae después de crear el container pero antes de guardar su ID, el recovery lo encuentra y adopta por esa identidad. No crea otro intento ni otro container.

El recovery de arranque conserva las ejecuciones Docker: `CREATED` se inicia, `RUNNING` se vuelve a observar, `SUCCEEDED`/`FAILED` reproducen el historial y finalizan, y `MISSING` pasa a `INTERRUPTED`. Un fallo al consultar Docker conserva el estado para reintentar. Una parada del servidor desconecta la supervisión sin cancelar el container; la cancelación explícita del usuario sí lo detiene.

No se usa `--rm`. Se elimina el container después de confirmar los eventos, el reporting, la PR que corresponda y el resultado. Las confirmaciones pendientes del lifecycle del tracker también se recuperan al arrancar. Esta implementación presupone una sola réplica del control plane; claims, leases y ownership distribuido siguen pendientes.

## Pull requests automáticas

La política del core usa el resultado durable: sin push no abre PR; con tests `PASS` solicita una PR normal; con cambios publicados y validación fallida solicita draft. Un flujo de bugs sin validación aprobada no abre PR. Las validaciones desconocidas se tratan de forma conservadora como draft.

`PullRequestPublisherPort.ensure_pull_request` devuelve una identidad común y URL. Si falta una identidad persistida, busca una PR abierta del mismo repositorio y par head/base antes de crearla. Así puede adoptar una PR creada justo antes de perder la confirmación de DB. Si una nueva validación pasa y la PR existente es draft, la promueve a Ready y confirma ese estado en DB, conservando identidad y URL. Los reintentos adoptan una promoción ya realizada. Una PR Ready se conserva como tal aunque una validación posterior falle.

Puedes vincular explícitamente cada repositorio:

```json
{
  "repositories": {
    "backend": {
      "pull_request": {
        "provider": "github",
        "owner": "empresa",
        "repository": "backend",
        "token_env": "GITHUB_TOKEN",
        "api_url": "https://api.github.com"
      }
    }
  }
}
```

Para Bitbucket Data Center, usa `provider: "bitbucket"`, `base_url`, `project` y `repository`; sus credenciales se leen de las variables Bitbucket existentes. Draft requiere una versión de API verificada 8.19 o posterior; se rechazan versiones anteriores antes de crear una PR draft. Los contratos se contrastan con [GitHub REST](https://docs.github.com/en/rest/pulls/pulls) y [Bitbucket Data Center REST](https://developer.atlassian.com/server/bitbucket/rest/v819/api-group-pull-requests/).

Sin vínculo explícito, Frog usa la conexión GitHub configurada si host, owner y repositorio coinciden con el remoto; para Bitbucket obtiene proyecto/repositorio de un remoto del host configurado. Sin conexión compatible mantiene el flujo de push y reporting existente. La URL de PR se expone en la API y el dashboard. El poller GitHub existente descubre PRs del usuario autenticado o con review solicitada a él; usa la misma identidad de bot para el recorrido automático.

## Aislamiento y comportamiento

El contenedor se ejecuta como usuario sin privilegios, con raíz de solo lectura y `/workspace`, `/tmp` y home temporales. No se monta el socket Docker. Git push, el tracker y la DB del control plane conservan los resultados duraderos. La cancelación detiene el runtime y la limpieza lo elimina después de finalizar su estado.

Los comentarios de Docker se publican desde el control plane mediante `TaskReporter`; el lifecycle del tracker permanece en el control plane mediante `TrackerLifecycle`. No se implementan reintentos automáticos, retención del checkout Docker, PVC, Helm, KEDA ni autoscaling. Kubernetes se documenta en [su guía](kubernetes.md). Las reviews remotas no necesitan checkout ni Git diff en el control plane.

## Smoke test Codex + Azure

Esta prueba usa solo la imagen, Codex CLI y Azure; crea `smoke.txt` dentro del tmpfs del contenedor y no llama a Linear ni a GitHub. Por defecto usa el deployment `gpt-6-luna` y el endpoint configurado en este proyecto. El nombre de modelo de Azure debe coincidir con un deployment creado en ese recurso.

```powershell
docker build -f Dockerfile.runner -t frog-agent-runner:latest .
.\scripts\smoke_azure_codex.ps1
```

El script toma `AZURE_OPENAI_API_KEY` del entorno del proceso o de `.env`; nunca la imprime. Si Azure responde que no existe el deployment, configura o despliega `gpt-6-luna` en el recurso y vuelve a ejecutar la prueba.

## Validación

Las pruebas unitarias del adaptador y el worker:

```powershell
python -m pytest -q tests/runtime/test_agent_runner.py tests/runtime/test_docker_agent_runner.py tests/storage/test_persistence.py tests/configuration/test_config_example.py
```

Las siete pruebas de integración opt-in usan Docker, Git y procesos de servidor reales, con agentes sintéticos y APIs locales que simulan Linear y GitHub. Comprueban un input de unos 400 KB descargado por HTTP, container eliminado, reinicio con container vivo, finalización mientras el servidor está caído, caída antes de la primera descarga del input y pérdida de confirmación después de publicar una PR o un comentario. El recorrido satisfactorio continúa por discovery y review automática; verifica una sola PR, un solo reporte al tracker, ningún workflow/step pendiente y limpieza del container. Estas pruebas no consumen Codex ni proveedores externos:

```powershell
$env:FROG_AGENT_RUNNER_IMAGE = 'frog-agent-runner:latest'
python -m pytest -q tests/runtime/test_docker_runner_integration.py
Remove-Item Env:FROG_AGENT_RUNNER_IMAGE
```

Necesita un daemon Docker Linux, `git` en el host y que el contenedor pueda alcanzar el host mediante `host.docker.internal`.

## Índices Python privados

`python_package_indexes` admite una lista global y overrides completos por repositorio. Las URLs HTTPS no contienen autenticación; usuario y contraseña se guardan por separado en el panel cifrado y se referencian mediante nombres `PIP_`, `UV_`, `JFROG_` o `ARTIFACTORY_`. Docker selecciona automáticamente las referencias declaradas para tareas y correcciones; no agregarlas a `agent_runner.environment` ni a `ticket_environment`. Solo la preparación recibe esas credenciales: los agentes y tests conservan su entorno filtrado. Una referencia ausente impide lanzar el trabajo. Consulta [perfiles de pruebas](repository-test-profiles.md#private-python-indexes) para herencia, índices sin autenticación y comandos personalizados de pip.
