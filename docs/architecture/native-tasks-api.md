# API de tareas nativas

**Estado:** API alpha implementada (H8-01/02/03/04/05), con [quickstart](../guides/native-tasks-api.md) y [validación local con Docker real y agente sintético](../validation/native-api-local-2026-10-23.md). H8-06 acreditado por el [golden real con Codex/Azure y PR GitHub](../validation/native-api-real-codex-2026-10-23.md).

## Alcance

Las rutas públicas canónicas de tareas y ejecuciones empiezan por `/frog/`. Los aliases `/api/tasks…` y `/api/executions…` se conservan con los mismos handlers y controles de acceso para clientes existentes. La referencia distribuida y su OpenAPI presentan `/frog/`; los inputs de la página generan ejemplos locales y nunca ejecutan solicitudes de negocio. No se crean servicios ni Protocols adicionales.

Actualización 28/10/2026: por petición del propietario, el Kanban reutiliza la sesión autenticada de Frog sin pedir un token nativo. La cookie administrativa HttpOnly existente autoriza las capacidades nativas del scope configurado; las escrituras exigen Origin coincidente, y el servicio conserva sus allowlists. El bearer nativo sigue siendo la credencial de clientes externos: un bearer inválido no cae a la cookie ni se admite un bearer administrativo como nativo. No hay bypass por localhost ni acceso anónimo. Las consultas de opciones/tarjetas, creación, reintento, detalle, logs y cancelación pasan por la misma autorización. `GET /frog/tasks/options` publica aliases autorizados y `GET /frog/tasks` devuelve hasta 100 tarjetas activas y 100 recientes filtradas por scope/repositorios, sin specs ni metadatos internos. No se añaden Protocols ni otro dispatcher.

La documentación distribuida vive en `app/web/documentation/native-tasks.md` y se presenta en `/docs`. El esquema de creación procede de `NativeTaskRequest`, y OpenAPI de las rutas instaladas. Se comparó una web externa con un selector de versiones frente a documentación embebida; se elige la segunda para conservar la correspondencia sin infraestructura ni sincronización externa. Se identifican contrato, revisión de fuente y hash de documento/esquema. El exportador inserta `app/build-info.json` con la revisión seleccionada para conservarla también al copiar `app/` a una imagen sin `.git`. Un checkout usa su SHA y señala cambios locales; sin metadatos se declara desconocido, sin atribuirle un SHA ficticio.

El cliente crea una tarea y solicita su primera ejecución en una sola operación. La tarea usa un repositorio y un workflow configurados en el servidor, y agentes ya configurados. El cliente recibe una identidad durable, consulta el progreso y el resultado y puede cancelar una ejecución.

La entrada es `native_api`, no una identidad Jira, Linear o de otra fuente externa. No se incluye configuración/creación de agentes, gestión de credenciales, edición de tareas sin ejecutar, cola administrable ni un tablero de ticketing completo.

La entrada admite local, Docker y Kubernetes y una CLI ya cubierta por la matriz de soporte. El cliente no escoge runtime ni CLI. Docker conserva runtimes con identidad determinista que el control plane puede encontrar y adoptar tras reiniciar.

Actualización 06/11/2026: local reutiliza `LocalAgentRunner`, la supervisión y el ejecutor aislado con reporting semántico. La admisión guarda `LocalRunnerContext` únicamente para el backend local; los remotos conservan su política portable. No hay otro runner ni Protocol. Cada intento local usa un checkout distinto identificado por execution_id bajo el workspace configurado y fija la continuidad Git remota como los workers efímeros. La cola local `QUEUED` sobrevive al arranque. Reclamar la transición a `RUNNING` es condicional y una cancelación anterior impide lanzar el hijo. Un intento local perdido se interrumpe y requiere retry explícito; el hijo vigila la vida de su propietario (handle de proceso en Windows, reparenting en POSIX). No se adoptan PIDs. El control plane conserva el resultado, logs, conversaciones y publicación idempotente. No se declara soporte multirréplica.

## Operación de admisión

Se crea y lanza en una sola operación. El MVP no requiere crear tareas inactivas; separar ambas acciones agregaría estados y operaciones que el cliente tendría que coordinar. Si después se requiere planificar tareas antes de ejecutarlas, puede añadirse una operación de creación separada con semántica propia.

La API alpha implementa este contrato HTTP:

```http
POST /frog/tasks
Authorization: Bearer <token configurado en el cliente>
Idempotency-Key: <clave opaca generada por el cliente>
Content-Type: application/json

{
  "title": "Añadir paginación al endpoint de informes",
  "instructions": "Implementa paginación y conserva la respuesta actual cuando no se envían parámetros.",
  "repository": "reports-service",
  "workflow": "change"
}
```

Una respuesta aceptada es `202 Accepted` y devuelve al menos:

```json
{
  "task_id": "nt_…",
  "execution_id": "…",
  "status": "QUEUED",
  "attempt": 1
}
```

Operaciones implementadas:

| Operación | Propósito |
| --- | --- |
| `GET /frog/tasks/{task_id}` | Identidad, título, repositorio, workflow y última ejecución |
| `GET /frog/executions/{execution_id}` | Reutiliza el detalle durable existente: estado, pasos, validación, publicación y enlaces de resultado |
| `GET /frog/executions/{execution_id}/logs` | Reutiliza los logs por paso existentes |
| `POST /frog/executions/{execution_id}/cancel` | Reutiliza la cancelación existente para una ejecución activa |
| `POST /frog/tasks/{task_id}/executions` | Solicita un nuevo attempt explícito e idempotente para la misma tarea |

El endpoint actual de ejecución ya expone su historial de workflows, pasos y validación; `/logs` devuelve los logs. La consulta nativa de ejecución incluye además los `task_report` durables ya recibidos. La API de tarea añade únicamente la identidad de tarea y sus intentos, sin copiar la proyección completa del dashboard.

## Tarea, ejecución e intento

Una tarea es una identidad estable que agrupa la solicitud original y su historial. Se representa con el `WorkItem` existente: `source="native_api"`, `connection_id` igual al único scope configurado y un `external_id` opaco que sirve como `task_id`. El título, las instrucciones, el alias de repositorio y el workflow elegido quedan en el work item/spec durable.

Una ejecución es un intento inmutable identificado por `execution_id` y persistido en `task_executions`. La ejecución conserva el `AgentExecutionSpec`, runtime, eventos, pasos, resultado y estado. La primera operación crea attempt 1. El reintento explícito mantiene `task_id`, crea un nuevo `execution_id` y aumenta `attempt`; repetir el POST original nunca es un reintento. El endpoint de reintento también requiere `Idempotency-Key`, así que repetirlo devuelve el mismo intento en vez de crear otro.

Esto reutiliza los límites actuales: `WorkItem` describe el trabajo y `task_executions` conserva cada intento; una ejecución terminal no se vuelve a abrir. No se crea una tabla de tareas paralela solo para duplicar esos campos.

## Admisión durable e idempotencia

Cada operación que crea una ejecución requiere `Idempotency-Key`. Tras autenticar y normalizar el body, el control plane busca `(scope, hash(clave))`: una clave existente se resuelve sin repetir preflight; la misma clave con otra huella devuelve `409`. Para una clave nueva, hace el preflight acotado y prepara el spec completo; después confirma en una única transacción la relación scope+hash de clave → hash de solicitud + `task_id`/`execution_id`, el `WorkItem` y la fila del attempt. Si dos solicitudes simultáneas reservan la misma clave, la restricción única deja una sola admisión; la otra lee el resultado durable y devuelve los mismos IDs o `409`. La huella se calcula sobre valores normalizados, sin token ni secretos.

Al repetir una solicitud:

- Misma clave y misma huella: devuelve los mismos IDs y el estado durable actual; no crea otra tarea, ejecución ni runtime.
- Misma clave y distinta huella: responde `409 Conflict`.
- Clave nueva: crea una nueva tarea y su primera ejecución.

La única tabla nueva de este flujo es esa asociación de idempotencia; no copia título, estado, resultado ni historial. La fuente de esos datos continúa siendo `WorkItem` y `task_executions`. La asociación conserva los IDs tras terminar; en el alcance inicial no tiene expiración automática, para que un retry tardío no pueda duplicar trabajo.

Antes de admitir una clave nueva, la petición autentica y valida el body, resuelve el alias de repositorio y la clave de workflow, carga el YAML configurado y prepara el `AgentExecutionSpec` completo: workflow, agentes, repositorio, perfil/runtime de pruebas, rama, SHAs iniciales y credenciales permitidas para bootstrap. El adaptador seleccionado prepara el bootstrap portable: Docker valida el entorno del servidor y Kubernetes valida referencias a Secrets sin leer sus valores. Esta preparación puede consultar Git para fijar el baseline. No crea un container ni ejecuta el agente. Un duplicate exacto se reconoce por su clave y huella antes de repetir este preflight. Un runtime remoto temporalmente inaccesible después del `202` deja la ejecución en cola para retry; no invalida el spec durable.

`RunStore` ya ofrece `save_work_item`, `create_task_execution`, estado `QUEUED`, history y recovery. Sus métodos actuales confirman por separado; `run_persisted_execution()` persiste el spec y continúa supervisando/lanzando en la misma llamada. La implementación añade a `RunStore` una operación cohesiva, específica de admisión nativa, que inserta mediante los mismos campos existentes el registro de idempotencia, el `WorkItem` y el spec completo del primer attempt en una transacción. El lanzamiento del registro ya admitido usa un helper concreto de `app.runtime.agent_runner` que comparte la supervisión de `run_persisted_execution()` y no vuelve a insertar el work item ni el attempt. No se crea un spec stub que se complete después.

`task_executions.status` es la cola durable existente: `QUEUED` significa admitida y aún sin runtime adjunto; `attach_task_runtime` guarda la identidad/metadatos del runtime y la pasa a `RUNNING` antes de observarlo. Un único worker nativo, dueño de los registros `source="native_api"`, consume sus filas QUEUED y en arranque recupera las RUNNING mediante `resume_persisted_execution()`. El recovery general de trackers excluye `native_api`, para que un mismo registro no tenga dos supervisores ni intente finalizar un tracker. La consulta del worker nativo se limita por `source` y estado; no se añade una fase/tabla de dispatch aparte. La única réplica admitida del control plane mantiene esta propiedad exclusiva.

Docker ya hace `find(execution)` antes de crear y usa un nombre de container derivado de `execution_id` y `attempt`, verificando sus labels. Si el proceso cae después de `docker create` pero antes de persistir `attach_task_runtime`, el registro sigue QUEUED; el siguiente despacho encuentra y adopta ese mismo container, después adjunta su identidad y empieza a observarlo. Si aún no existe, crea el primero. Tras adjuntar y pasar a RUNNING, un reinicio usa el runtime persistido o `find` y solo observa; nunca crea un reemplazo. Una fila RUNNING cuyo runtime ya no existe se cierra como `INTERRUPTED`; recovery no relanza trabajo que pudiera haber terminado parcialmente. Un fallo de observación mientras el runtime puede seguir vivo conserva la fila para retry. El POST responde `202` solo tras confirmar la transacción de admisión; el trabajo de agente empieza en el worker.

## Repositorios, workflows y credenciales

La configuración `native_api` declara `token_env`, un único `scope` y los alias permitidos del catálogo `repositories`. El token se obtiene del entorno del servidor y no se guarda en archivos de configuración, DB, `WorkItem`, spec, logs ni runtime. Se acepta en `Authorization: Bearer`; las capacidades `FROG_RUNTIME_TOKEN` y `FROG_CHECKPOINT_TOKEN` siguen siendo credenciales separadas del canal interno runner→control-plane y nunca autentican al cliente. La API no permite seleccionar varios scopes en una solicitud.

El token concede el único scope configurado, no una lista de tenants enviada por el usuario. Ese scope enumera alias permitidos del catálogo `repositories`; los workflows permitidos se declaran una sola vez en el mapa de rutas. La petición selecciona solo alias, título, instrucciones y un identificador de workflow publicado. No admite URL Git, ruta de workflow, argv, variables de entorno, proveedor de agente, credenciales, runtime ni configuración arbitraria. Las credenciales Git, de agentes, forge y runtime se resuelven en el servidor y sus Secrets configurados.

Para workflows, se reutiliza `routing.by_source_and_type.native_api`: cada clave explícita del mapa es el alias permitido que acepta el body y pasa a `WorkItem.type`; el valor sigue apuntando al archivo configurado que `WorkflowRouter` valida bajo `config_root`. La API rechaza claves que no pertenezcan explícitamente a este mapa y nunca hereda silenciosamente `routing.default`. Añadir a `WorkflowRouter` una operación concreta pequeña para resolver el alias nativo sin fallback mantiene la selección de workflow en el dueño actual de esa regla; no se añade otro mapa de allowlist ni se acepta una ruta del cliente.

Configuración ilustrativa, que muestra una única allowlist de workflows en el router:

```json
{
  "native_api": {
    "token_env": "FROG_NATIVE_API_TOKEN",
    "scope": "automation-client",
    "repositories": ["reports-service"]
  },
  "routing": {
    "default": "workflows/simple-change.yaml",
    "by_source_and_type": {
      "native_api": {
        "change": "workflows/simple-change.yaml"
      }
    }
  },
  "agent_runner": { "backend": "docker" }
}
```

Los repositorios se resuelven exclusivamente por nombre del catálogo y pasan por la misma preparación Git, runtime de repositorio, perfil de pruebas, política de rama y credenciales ya configuradas. Se rechaza antes de persistir cualquier alias o workflow fuera de su allowlist. La configuración de autorización debe fallar cerrada si falta el token, el scope o la lista de repositorios permitidos; la ausencia de rutas nativas explícitas deja la creación de tareas deshabilitada.

Las consultas y mutaciones nativas exigen bearer externo o sesión de Frog validada y comprueban scope y repositorio. Reutilizar un endpoint del dashboard no autoriza a exponer allí datos nativos sin credenciales: los accesos individuales deben aplicar esa comprobación y las listas heredadas deben omitir tareas nativas si no hay autorización. Origin y `X-Requested-With` no sustituyen autenticación de cliente. Las entradas Jira/Linear conservan su comportamiento actual.

## Reporting, cancelación y límites actuales

El progreso técnico durable vive en `RunStore`: ejecuciones, eventos, workflows, pasos y logs. La API nativa consulta ese estado y no publica comentarios, transiciones ni URLs de un ticket externo. Cada `task_report` se valida y persiste primero como evento ordenado de `runner_events`; esa fila es el resultado nativo durable y la API debe exponer los reportes validados de una ejecución en la consulta de ejecución/tarea. Para `source="native_api"`, el consumidor marca la delivery del evento como procesada mediante `mark_runner_report_published`, el mismo patrón usado por continuaciones, sin hacer publicación externa. Esta rama pertenece al dueño del reporte/supervisión y queda acotada al origen nativo; no se hace opcional el `TaskReporter` para Jira/Linear, no se cambia su comportamiento idempotente ni se crea un `NoOpTaskReporter`. En recovery, la composición resuelve `native_api` antes del fallback Jira; el worker nativo no solicita finalización de tracker.

La cancelación activa se apoya en `RunRegistry.request_cancel`. Para una ejecución aún QUEUED, `RunStore` cambia el estado con compare-and-set; si la cancelación gana antes de adjuntar un runtime, el dispatcher no la inicia y limpia/cancela un runtime que hubiera creado durante la carrera. Si el adjunto a RUNNING gana primero, se aplica la cancelación activa existente. `POST /frog/tasks/{task_id}/executions` crea un attempt nuevo con el mismo WorkItem y clave de workflow, spec completo recién resuelto y baseline Git vigente; registra clave idempotente, nuevo execution_id y siguiente attempt en la misma transacción. Si el POST de retry se repite, devuelve ese mismo intento.

El cliente recibe resultado y progreso, no stdin/PTY, aprobación interactiva, gestión de agentes, secretos ni acceso al runtime. La publicación de PR sigue ocurriendo según el workflow configurado y la política del servidor, mediante los publicadores existentes en el control plane.

## Comparación de recorridos

| Enfoque | Ventaja | Coste y riesgo | Decisión |
| --- | --- | --- | --- |
| Un POST crea la tarea y admite el intento 1 | Coincide con el único recorrido solicitado; un retry idempotente devuelve la misma tarea/ejecución | Requiere una admisión atómica y dispatcher durable | Recomendado |
| Crear tarea, luego lanzar ejecución | Permite tareas inactivas y elegir cuándo ejecutarlas | Introduce estados de tarea sin ejecución, dos claves/operaciones y reglas de carrera/abandono que el MVP no necesita | Posponer hasta que exista ese caso de uso |

El cambio se mantiene en la API web, composición y persistencia existentes. No hace falta un tracker universal ni un `Protocol` nuevo: `WorkItem`, `RunStore`, `AgentExecutionSpec`, `run_admitted_execution`, `RunRegistry` y el lifecycle de runtime ya describen las capacidades usadas por las fuentes actuales. El dispatcher y la admisión atómica son lógica concreta del control plane; la única tabla nueva conserva las claves idempotentes.


## Ampliación Kubernetes (02/11/2026)

Se reutilizan `create_agent_runner`, `RemoteTaskInput`, `KubernetesAgentRunner` y la supervisión/adopción existente; no hay otro dispatcher ni Protocol. Se comparó construir el input Kubernetes en el servicio nativo con delegarlo al adaptador: cada adaptador expone `prepare_input`, manteniendo allí la selección y validación de credenciales. Ambos devuelven el sobre portable histórico `DockerAgentRunnerRequest`; ese nombre no implica Docker.

La admisión y el reintento fijan `runtime_backend` junto al spec en la misma transacción. El despacho comprueba que coincide con la configuración activa antes de lanzar o recuperar; no interpreta un runtime Docker como Job ni migra intentos existentes. Para recuperar después de cambiar de backend debe restablecerse su configuración. Kubernetes usa el Job determinista de tareas, referencias a Secrets y el canal de resultados existente. La cola, cancelación y reportes siguen siendo propiedad exclusiva del worker nativo. Se conserva una réplica del control plane.
