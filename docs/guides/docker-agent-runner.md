# Docker para AgentRunner

El backend Docker ejecuta un workflow Jira o Linear completo en un contenedor Linux efímero. El servidor envía un `AgentExecutionSpec` serializado; el worker clona el remoto, comprueba el `base_commit_sha`, ejecuta agentes y tests, publica los cambios y devuelve estado y resultado. El repositorio, el workflow y la configuración local del servidor no se montan dentro del contenedor.

## Requisitos

- Docker Engine accesible desde el proceso servidor, con imágenes Linux habilitadas.
- El remoto Git debe ser accesible desde el contenedor y tener una URL portable, preferiblemente HTTPS.
- Credenciales de agentes, Git y tracker disponibles como variables en el entorno del servidor cuando la tarea las necesite.
- El control plane conserva el historial en SQLite local o en una base de datos de red. El contenedor no recibe acceso a esa base.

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
    "environment": [],
    "ticket_environment": [],
    "git_author_name": "Frog Agent",
    "git_author_email": "frog-agent@users.noreply.github.com",
    "timeout_seconds": 7200
  }
}
```

El daemon debe poder obtener esa imagen. Si el servidor usa un daemon remoto, publícala en un registry accesible por ese daemon.

## Credenciales y repositorios

El contenedor importa por nombre las credenciales necesarias, sin guardar valores en `AgentExecutionSpec` ni en el JSON enviado al worker:

- Codex CLI con OpenAI: `OPENAI_API_KEY`.
- Codex CLI con Azure OpenAI: `AZURE_OPENAI_API_KEY`, seleccionando Azure y el deployment en el asistente.
- Claude Code: `ANTHROPIC_API_KEY`.
- Jira: `JIRA_URL` y `JIRA_TOKEN`.
- Linear: el nombre definido en `linear.token_env` (por defecto `LINEAR_API_KEY`).
- Git: las referencias de `repositories.<nombre>.credentials`, o las variables Bitbucket que utilice la configuración.
- Integraciones extra: declara nombres adicionales en `agent_runner.environment`.

Para Azure, Codex usa el deployment como modelo y el endpoint Responses v1 del recurso (`/openai/v1`). La URL y el nombre del deployment se serializan como configuración; el valor de la clave solo se importa al contenedor como variable de entorno.

`agent_runner.ticket_environment` selecciona variables del servidor que se escriben en un `.env.agent` temporal dentro de `/workspace`. Úsalo solo para valores que necesite el workflow del ticket; no se serializan en el input.

Un repositorio configurado solo por ruta local se rechaza antes de persistir el intento. El contenedor no comparte llaves SSH ni el agente SSH del host: configura una URL HTTPS y credenciales Git inyectadas en runtime. Las ejecuciones que dependan de un workspace retenido para continuar también se rechazan en este backend.

Los commits usan `git_author_name` y `git_author_email` de `agent_runner`, que por defecto identifican al bot como Frog Agent. Configura esos campos para asignar otra identidad; no se lee ni monta el `.gitconfig` global del servidor.

## Persistencia y eventos

El runner mantiene un SQLite temporal en `/tmp`, dentro del tmpfs del contenedor. Al terminar envía el historial de workflows mediante eventos JSON versionados por `execution_id` y secuencia. El proceso servidor deduplica los eventos e importa el historial. La imagen no monta `/frog-data` ni recibe `database_url`, `DATABASE_URL` o credenciales de base de datos.

`LocalAgentRunner` usa el mismo almacén temporal para el historial de workflow y lo devuelve por el mismo canal. En modo local todavía pasa el `RunStore` del servidor a la política de retención de workspaces: esa política consulta el workspace retenido antes del trabajo y guarda su registro/outcome al terminar. Es la única escritura de estado del servidor que permanece en el proceso hijo local; Docker usa retención efímera y no hace esas operaciones.

La importación del historial se envía en fragmentos para mantener acotado cada frame stdout. Mientras el workflow corre, el proceso servidor recibe también los eventos de estado existentes. Si el runtime termina sin entregar el historial, la finalización atómica de la ejecución cierra cualquier workflow o step que hubiese quedado en `RUNNING` y conserva el error en la base del control plane.

El canal semántico es independiente de stdout; stdout es el transporte actual de los runners local y Docker. Un runner remoto podrá enviar los mismos eventos por HTTP sin cambiar su formato.

### Fiabilidad del historial ante una caída abrupta

El historial durable completo se exporta al final del runner, desde `finally`. Una terminación abrupta —por ejemplo OOM, `kill -9` o pérdida del nodo— puede saltarse ese bloque. En ese caso el control plane aún puede cerrar la ejecución y reconciliar workflows y steps que sigan en `RUNNING`, pero no puede reconstruir los detalles de steps y agentes que no llegaron a importarse. Esta limitación es aceptable para el backend Docker local actual; antes de Kubernetes, el historial debe avanzar mediante eventos semánticos durables incrementales o un transporte con confirmación y reintentos, para no depender de la exportación final.

## Aislamiento y comportamiento

El contenedor se ejecuta como usuario sin privilegios, con raíz de solo lectura y `/workspace`, `/tmp` y home temporales. No se monta el socket Docker. `/workspace` desaparece al terminar; Git push, el tracker y el store compartido conservan los resultados duraderos. Docker recibe los logs de salida, y el control plane actualiza estados y cancela eliminando el contenedor.

El runner todavía publica directamente comentarios y estados de Linear/Jira, por lo que sigue recibiendo credenciales de esos trackers. Antes de Kubernetes, mover ese reporting al control plane: el runner devolverá resultados semánticos y el control plane actualizará el tracker mediante `TaskReporter`/`TrackerLifecycle`. Así se podrán retirar las credenciales de Linear/Jira del contenedor que ejecuta código de agente. Tampoco se implementan reintentos automáticos, retención del checkout, Kubernetes, PVC, Helm, KEDA ni autoscaling.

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

La prueba de integración opt-in crea un remoto Git temporal, ejecuta el workflow real dentro de la imagen y verifica clone desde el SHA, tests, push, reporte al tracker, estado compartido y que el servidor no recibe checkout:

```powershell
$env:FROG_AGENT_RUNNER_IMAGE = 'frog-agent-runner:latest'
python -m pytest -q tests/runtime/test_docker_runner_integration.py
Remove-Item Env:FROG_AGENT_RUNNER_IMAGE
```

Necesita un daemon Docker Linux, `git` en el host y que el contenedor pueda alcanzar el host mediante `host.docker.internal`.
