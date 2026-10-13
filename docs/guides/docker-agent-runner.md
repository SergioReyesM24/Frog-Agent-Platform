# Docker para AgentRunner

El backend Docker ejecuta un workflow Jira o Linear completo en un contenedor Linux efímero. El servidor envía un `AgentExecutionSpec` serializado; el worker clona el remoto, comprueba el `base_commit_sha`, ejecuta agentes y tests, publica los cambios y devuelve estado y resultado. El repositorio, el workflow y la configuración local del servidor no se montan dentro del contenedor.

## Requisitos

- Docker Engine accesible desde el proceso servidor, con imágenes Linux habilitadas.
- El remoto Git debe ser accesible desde el contenedor y tener una URL portable, preferiblemente HTTPS.
- Credenciales de agentes, Git y tracker disponibles como variables en el entorno del servidor cuando la tarea las necesite.
- Para compartir historial, un SQLite local o una base de datos de red alcanzable desde el contenedor. Para despliegues concurrentes se recomienda PostgreSQL.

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

## Store compartido

Con `database_path` o una URL SQLite, el runner monta únicamente el directorio que contiene la base de datos en `/frog-data`; el checkout permanece en tmpfs. Ese bind requiere que el daemon Docker vea el path del host servidor. SQLite sirve para desarrollo y concurrencia baja, pero PostgreSQL evita depender del filesystem compartido del escritorio para varios runners.

Para una base de datos de red, guarda la URL en el entorno y referencia solo el nombre en la configuración:

```json
{
  "database_url_env": "FROG_DATABASE_URL",
  "agent_runner": { "backend": "docker" }
}
```

El valor de `FROG_DATABASE_URL` se importa al contenedor bajo el mismo nombre. No pongas credenciales de base de datos en `database_url`; usa `database_url_env` para mantenerlas fuera del JSON del worker.

## Aislamiento y comportamiento

El contenedor se ejecuta como usuario sin privilegios, con raíz de solo lectura y `/workspace`, `/tmp` y home temporales. No se monta el socket Docker. `/workspace` desaparece al terminar; Git push, el tracker y el store compartido conservan los resultados duraderos. Docker recibe los logs de salida, y el control plane actualiza estados y cancela eliminando el contenedor.

Este hito no implementa reconciliación después de un reinicio del servidor, reintentos automáticos, retención del checkout, Kubernetes, PVC, Helm, KEDA ni autoscaling. Reiniciar el control plane puede marcar una ejecución activa como `INTERRUPTED` sin comprobar si Docker sigue ejecutándola.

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
