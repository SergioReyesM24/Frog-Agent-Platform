# Tareas y ejecuciones mediante la API propia

La API nativa permite crear una tarea y admitir su primera ejecución usando los agentes, repositorios y workflows configurados en Frog. No requiere Jira ni Linear. La entrada admite local, Docker y Kubernetes, un único cliente/scope y una réplica del servidor. La configuración de agentes y el tablero de ticketing quedan fuera de esta API.

## Preparar el servidor

La instalación incluye **Documentación** en `/docs`, con ejemplos, límites, autenticación y el esquema JSON correspondiente al código instalado. Muestra revisión Git (o revisión embebida de la candidata), versión del contrato y hash del documento. No necesita un servicio de documentación externo. Con la API habilitada ofrece OpenAPI descargable.

Desde **Ejecuciones → Nueva tarea**, selecciona repositorio/workflow y envía título e instrucciones. El Kanban reutiliza la sesión autenticada de Frog, sin pedir tokens. Si falta o caduca la sesión, el acceso existente permite volver al Kanban tras identificarse. Las escrituras con cookie exigen mismo origen y conservan scope/allowlists; las herramientas externas siguen usando bearer nativo. `GET /frog/tasks` y `GET /frog/tasks/options` sirven las tarjetas y opciones autorizadas. Ante respuesta incierta, reintenta sin cambiar el formulario para conservar la clave idempotente; tras recargar, comprueba el tablero antes de crear otra tarea.

El tablero distingue la entrada de tareas desactivada de un runtime no compatible. Habilita `native_api` y las rutas nativas para usar el mismo formulario con local, Docker o Kubernetes/EKS. Local utiliza el CLI/modelo y las herramientas del host, sin imagen y sin trackers. Cada intento tiene un checkout aislado y continúa desde el SHA remoto fijado al admitirlo. Kubernetes crea un Job por intento. El enlace «Ver requisitos de activación» abre «Antes de empezar» de `/docs#native-task-setup`. La configuración se realiza en **Credenciales y configuración avanzada → Ajustes avanzados → Configuración JSON**.

Para instalaciones nuevas, usar primero el [quickstart Compose](alpha-quickstart.md): configurar agentes/repositorio en `/setup`, guardar `FROG_NATIVE_API_TOKEN` en el panel de credenciales y añadir los campos `native_api`/routing desde el JSON avanzado. Omitir los campos de arranque `database_path` y `server` del ejemplo y seleccionar la imagen versionada `frog-agent-runner:0.1.0-alpha.1`. Pulsar Aplicar en la UI para activar sin reiniciar, esperando al trabajo actual. No se necesita `.env`. El procedimiento siguiente conserva la instalación manual/legacy y sus ejemplos; no superponer sus archivos sobre una instalación administrada.

Instala las dependencias siguiendo el [README](../../README.md) y construye la imagen desde este checkout:

```powershell
docker build -f Dockerfile.runner -t frog-agent-runner:latest .
```

Para una instalación nueva, toma [config.native-api.example.json](../../config.native-api.example.json) como `config.json` en la raíz. Si ya tienes configuración, incorpora los bloques necesarios sin sustituir tus ajustes. Cambia el remoto de ejemplo y la rama base por los de tu repositorio; configura su comando de pruebas y las credenciales Git necesarias para clonar y hacer push. Usa un repositorio de prueba para la primera tarea.

El ejemplo selecciona el implementador Codex CLI ya soportado por el runner. Configura su autenticación en el servidor (`OPENAI_API_KEY` o la configuración Azure existente con `AZURE_OPENAI_API_KEY`). Las credenciales se resuelven con las referencias de entorno del proveedor; no se reciben en el body de una tarea. Consulta [Docker para AgentRunner](docker-agent-runner.md) para Git, imagen y conectividad.

En el `.env` local junto a `config.json`, define `FROG_NATIVE_API_TOKEN` con un valor aleatorio sin espacios y separado de las credenciales de agentes/Git. El archivo `.env` está excluido de Git. No añadas esta variable a `agent_runner.environment`, `ticket_environment` ni a credenciales del CLI: el bootstrap la rechaza como credencial del control plane.

La configuración de autorización está en dos sitios que representan reglas distintas:

- `native_api.repositories`: alias de repositorio accesibles para este cliente.
- `routing.by_source_and_type.native_api`: alias de workflow publicados. El ejemplo acepta `change`; una petición nunca hereda `routing.default` ni acepta una ruta de archivo.

El servidor falla al arrancar si la configuración nativa carece de token, scope o repositorios permitidos, o selecciona un backend distinto de local, Docker o Kubernetes. Omitir `native_api` deshabilita las rutas de creación. Para local basta `agent_runner: {"backend": "local"}` y Git/CLI autenticado/herramientas de pruebas en el host; no añadir imagen ni opciones de Docker al bloque local. Codex/OpenAI puede usar su sesión local cuando no hay API key guardada.

Arranca el servidor en una red controlada, con un listener accesible desde los contenedores:

```powershell
$env:ORCHESTRATOR_HOST = '0.0.0.0'
$env:ORCHESTRATOR_PORT = '8000'
python -m app run --config config.json
```

El contenedor descarga su entrada desde `agent_runner.control_plane_url`, por defecto `http://host.docker.internal:8000`. Si cambias el puerto o despliegas en Linux, ajusta esa URL y la conectividad. Conserva la base de datos entre reinicios. Los runners usan una base efímera propia y no reciben el token del cliente ni credenciales de trackers/base de datos. El despliegue público con varios clientes, tenants y réplicas sigue sujeto a los hitos de gobernanza H7.

## Crear y consultar una tarea

En otra consola PowerShell, carga tu token local en `$env:FROG_NATIVE_API_TOKEN` sin imprimirlo. El servidor carga su `.env`; esta consola cliente debe tener su propia variable. Genera la clave una sola vez para esta solicitud y consérvala si hay timeout:

```powershell
$base = 'http://127.0.0.1:8000'
$headers = @{ Authorization = "Bearer $env:FROG_NATIVE_API_TOKEN" }
$createKey = [guid]::NewGuid().ToString()
$createHeaders = $headers.Clone()
$createHeaders['Idempotency-Key'] = $createKey
$body = @{
    title = 'Añadir paginación al informe'
    instructions = 'Implementa paginación y añade pruebas. Conserva el comportamiento sin parámetros.'
    repository = 'reports-service'
    workflow = 'change'
} | ConvertTo-Json

$task = Invoke-RestMethod "$base/frog/tasks" -Method Post -Headers $createHeaders -ContentType 'application/json' -Body $body
$task
Invoke-RestMethod "$base/frog/tasks/$($task.task_id)" -Headers $headers
Invoke-RestMethod "$base/frog/executions/$($task.execution_id)" -Headers $headers
Invoke-RestMethod "$base/frog/executions/$($task.execution_id)/logs" -Headers $headers
```

El POST devuelve `202` tras resolver el spec y guardar tarea/intento atómicamente. No espera a que termine el agente. Devuelve `task_id`, `execution_id`, `attempt` y el estado durable; el dispatcher puede haber avanzado desde `QUEUED` cuando llega la respuesta. Un error de preflight no admite una tarea incompleta.

Repetir el POST con la misma clave y body normalizado devuelve la misma tarea y el mismo intento, con su estado actual. Usar esa clave para otro body devuelve `409`. No generes una clave nueva para reintentar una petición cuyo resultado desconoces.

La consulta de tarea incluye `executions` con el historial de intentos y `reports` del último intento. La consulta de ejecución conserva su estado, workflows, pasos, validación, rama/commit, publicación, PR y reportes nativos validados. Los logs se consultan por ejecución. Los estados terminales son `SUCCESS`, `FAILED`, `CANCELLED` e `INTERRUPTED`; el estado de validación/publicación aporta detalle adicional. La PR depende de la política y forge configuradas en el servidor; un resultado exitoso no implica por sí solo que se haya creado una PR.

Las consultas nativas, logs, cancelación y conversaciones asociadas exigen el mismo bearer y scope/repositorio. Las listas heredadas del monitor omiten los datos nativos. El detalle autenticado identifica el origen como `native_api` y no fabrica un enlace Jira/Linear.

## Cancelar y solicitar otro intento

```powershell
Invoke-RestMethod "$base/frog/executions/$($task.execution_id)/cancel" -Method Post -Headers $headers
```

Una ejecución en cola pasa a `CANCELLED`. Una ejecución observada devuelve `CANCELLING` y se cancela mediante el lifecycle del runtime; consulta hasta obtener el estado terminal. Una petición durante recuperación puede devolver `409`; vuelve a consultar y reinténtala. La limpieza de contenedores es recuperable tras reiniciar, incluida una cancelación que coincida con su creación.

En local, la cola SQL sobrevive a un reinicio. Un intento que estaba `RUNNING` se cierra como `INTERRUPTED`; el hijo detecta la muerte de su propietario y cancela su trabajo. No se adopta un PID ni se relanza el intento automáticamente. El reintento explícito tiene otro identificador y checkout. Una cancelación que gana antes de reclamar la fila impide arrancar el agente. Docker/Kubernetes mantienen su recuperación por identidad durable del runtime.

Si la rama base no existe, el preflight devuelve 422 con un `detail` seguro que identifica rama, repositorio y el ajuste a corregir, sin admitir una tarea. El override del workflow tiene prioridad sobre la rama del repositorio. Corrige y aplica la configuración y reintenta el mismo formulario con su clave idempotente. Guardar el catálogo conserva una rama base explícita. Un 503 también puede indicar preparación/acceso Git o runtime no disponible; solo una activación real pide esperar y conserva `Retry-After`. No se exponen stderr ni credenciales en la respuesta.

Para otro intento, espera a que el último sea terminal y genera otra clave específica de retry:

```powershell
$retryHeaders = $headers.Clone()
$retryHeaders['Idempotency-Key'] = [guid]::NewGuid().ToString()
$attempt = Invoke-RestMethod "$base/frog/tasks/$($task.task_id)/executions" -Method Post -Headers $retryHeaders
$attempt
```

Este POST no acepta cambios de título, instrucciones ni configuración: body vacío o `{}`. Crea otro `execution_id`, aumenta `attempt`, conserva la tarea y vuelve a resolver el baseline Git. Repetirlo con su misma clave devuelve ese intento incluso si ya existen otros posteriores. Un último intento activo o una carrera con otro retry devuelve `409`.

| HTTP | Significado |
|---|---|
| `202` | Creación/retry admitidos o repetición idempotente resuelta |
| `401` | Bearer ausente o inválido |
| `403` | Repositorio/scope fuera del acceso configurado |
| `404` | Tarea/ejecución no encontrada o capacidad deshabilitada |
| `409` | Clave con otra solicitud, intento activo o conflicto de cancelación/retry |
| `413` | Body superior a 128 KiB |
| `422` | Body, clave o workflow no permitido |
| `503` | Admisión detenida o preflight no disponible |

Consulta la [matriz de soporte](support-matrix.md) para distinguir pruebas sintéticas, Docker real y evidencia de proveedores reales. El [contrato de arquitectura](../architecture/native-tasks-api.md) documenta persistencia, idempotencia y recuperación.


## Instalaciones Kubernetes/EKS

Mantén el bloque `agent_runner` Kubernetes existente; no lo sustituyas por el bloque Docker del ejemplo. Consulta [Kubernetes](kubernetes.md) para namespace, conectividad, imagen y referencias a Secrets. Añade `native_api` y `routing.by_source_and_type.native_api`, guarda el token nativo en las credenciales del control plane y aplica. Git y el agente reciben solo sus Secrets del namespace de runners. El token nativo permanece en el control plane.

Desde Ejecuciones, «Nueva tarea» admite y persiste el intento antes de crear el Job. Los logs y resultados sobreviven a su limpieza. El dispatcher adopta el mismo Job tras reiniciar; no crea reemplazos de una ejecución RUNNING. La cancelación usa ese Job. Cada intento fija su backend en SQL; si cambia el backend global con trabajo pendiente, restablece su configuración para recuperarlo antes de migrar.
