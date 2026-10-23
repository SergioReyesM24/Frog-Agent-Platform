# Conversaciones de agentes y cold resume

Una conversación durable agrupa varias ejecuciones. Cada mensaje posterior crea una ejecución nueva; Docker crea otro contenedor y Kubernetes otro Job. El runtime anterior puede haberse eliminado por completo. Git conserva el código; `RunStore` conserva conversación, mensajes y el estado mínimo del proveedor.

## Alcance del MVP

El camino remoto implementado es **Codex CLI 0.162.1**, con Docker y Kubernetes. Se conserva la integración CLI y su política no interactiva. No se ha migrado a un SDK ni a otra API.

Claude sigue funcionando para tareas y reviews normales y conserva su reanudación local histórica. Su cold resume remoto devuelve `provider_not_supported`. El probe real de Claude 2.1.197 quedó bloqueado por autenticación en un contenedor limpio; no hay evidencia de continuidad A→B ni de un conjunto mínimo suficiente. No se presenta un ID de Claude como prueba de que pueda restaurarse.

El backend local conserva la acción histórica de terminal/workspace retenido. Este MVP no convierte esa acción en ejecución de un nuevo turno local. La conversación remota no usa esa implementación.

## Modelo y persistencia

El arranque de `RunStore` crea cuatro tablas adicionales con SQLAlchemy, tanto en SQLite como en PostgreSQL, sin modificar filas históricas ni eliminar tablas existentes:

| Tabla | Responsabilidad |
| --- | --- |
| `agent_conversations` | ID lógico, ejecución inicial/última/activa, proveedor, ID del proveedor, rol, referencia al checkpoint y política portable del runner |
| `agent_conversation_turns` | Relación de cada ejecución con una conversación |
| `agent_conversation_messages` | Solicitud inicial, follow-ups y respuestas del agente; orden durable por ID, timestamps e identidad de ejecución |
| `agent_session_checkpoints` | Payload binario comprimido y metadata de integridad, vinculado a una ejecución |

`task_executions` sigue representando un único intento. Nunca se vuelve a poner en ejecución una fila terminal. Una conversación inicial se crea antes de lanzar su runtime. Las ejecuciones anteriores a este cambio no adquieren automáticamente un checkpoint: las sesiones remotas transitorias antiguas ya no tienen archivos recuperables.

La metadata de conversación no contiene rutas de checkout, Pods, contenedores ni una terminal. Los IDs de runtime siguen perteneciendo a `task_executions`. La política portable omite las rutas literales del worker, la conexión de DB y la URL del control plane. Las rutas del nuevo worker se reconstruyen con los defaults del sobre existente. El campo legacy de workspace del work item remoto no recibe una ruta del host.

## Qué necesita Codex

La identificación procede de `thread.started.thread_id` en la salida JSONL del CLI. El ID identifica la conversación del proveedor; no contiene su historial.

El experimento `scripts/probe_codex_cold_resume.py` ejecuta dos contenedores Linux distintos sin volúmenes del host. El primer turno recibe un nonce aleatorio, con instrucciones de no escribirlo a ningún archivo. Se elimina el primer contenedor antes de crear el segundo. El segundo recibe solo el rollout y una pregunta que no contiene el nonce, y debe devolverlo exactamente conservando el mismo thread ID.

Para la versión probada basta **un archivo `sessions/.../rollout-...-<thread-id>.jsonl`**. El segundo contenedor empieza con `CODEX_HOME` vacío. No se restauran:

- `auth.json`, credenciales o configuración global;
- índices y bases SQLite, incluido `state_5.sqlite`;
- caches, skills, plugins, memories, locks o logs;
- el workspace Git.

La prueba también restaura el rollout en un nombre relativo determinista bajo `sessions/2000/01/01/`, conservando su contenido e ID. No necesita conservar su ubicación original. El CLI reconstruye sus índices y ejecuta `codex exec ... resume --json <session_id> -`, leyendo el nuevo mensaje por stdin.

El rollout sigue siendo contenido opaco del proveedor. Solo el adaptador Codex comprueba el encabezado para verificar su identidad; Frog no convierte sus entradas a entidades de dominio. El contenido puede incluir metadata interna del CLI, como el cwd del worker anterior. Eso no es una ruta de workspace usada por el dominio para restaurar código.

## Checkpoint en RunStore

El sobre versionado contiene `version=1`, `format=codex-rollout-v1`, `provider`, `provider_session_id`, `provider_version` leída de `codex --version`, `compression=gzip`, tamaño original, tamaño comprimido y SHA-256 de los bytes comprimidos. En DB el payload es binario; en el transporte JSON se representa mediante base64.

La compresión usa un timestamp fijo para producir el mismo payload al repetir una captura. Se verifican tamaño comprimido, checksum, tamaño descomprimido exacto y final del stream. La descompresión está acotada y rechaza datos concatenados y bombas de compresión.

Configuración opcional:

```json
{
  "agent_sessions": {
    "checkpoint_max_bytes": 16777216,
    "checkpoint_retention_count": 2
  }
}
```

El límite aplica al tamaño original y comprimido; por defecto son 16 MiB y se permite configurar entre 1 byte y 64 MiB. La misma configuración llega al worker. Un checkpoint inválido o demasiado grande no habilita resume ni permite limpiar un runtime que todavía lo necesita.

Se selecciona únicamente el rollout de la sesión. Codex CLI se inicia con `shell_environment_policy.ignore_default_excludes=false`, para que los comandos lanzados por el agente filtren automáticamente variables cuyo nombre contiene `KEY`, `SECRET` o `TOKEN`; la clave del proveedor sigue disponible para autenticar al propio CLI. La captura mantiene una segunda comprobación y rechaza credenciales conocidas del entorno si aparecen literalmente en el contenido; nunca reescribe silenciosamente un transcript para ocultarlas. El navegador no recibe payloads, runtime tokens ni configuración del bootstrap. Los logs ya no transportan memoria de conversación. El runtime entrega el checkpoint directamente al control plane y no finaliza hasta recibir confirmación de persistencia durable. Los RunnerEvents conservan su transporte stdout actual, pero el payload de checkpoint se excluye y el emisor rechaza cualquier historial que lo contenga.

Un checkpoint puede avanzar mientras su ejecución sigue activa, por ejemplo si el workflow invoca más de una vez el mismo rol. Una ejecución terminal no admite reemplazarlo. Se conserva el checkpoint actual y hasta `checkpoint_retention_count` anteriores (por defecto 2; rango 0–100). Las referencias activas o recuperables pueden superar ese límite. El GC idempotente corre en RunStore al finalizar y al confirmar cleanup, siempre después de confirmar un reemplazo. Protege todas las referencias actuales/activas y los checkpoints de entrada y salida de ejecuciones QUEUED/RUNNING o remotas sin cleanup confirmado. Si el actual falta o está corrupto, no elimina anteriores. `prune_conversation_checkpoints(id)` permite repetir mantenimiento sin scheduler; `conversation_checkpoint_usage(id)` devuelve count y bytes comprimidos sin contenido. Backups, permisos y cifrado en reposo corresponden a la operación de PostgreSQL/SQLite. PostgreSQL/SQLite y sus backups contienen datos sensibles: requieren los controles de acceso y cifrado del entorno de despliegue. El checksum no es cifrado. Los transcripts contienen contenido de código y conversación y deben recibir la misma protección que la DB.

## Secuencia de ejecución y cleanup

Al terminar la invocación del agente, el worker captura el checkpoint y lo entrega por HTTP interno con una capability limitada a su execution. El control plane valida el provider, la sesión, versión, formato, tamaño e integridad; RunStore guarda el payload y la revisión en una transacción. El servidor responde `204` después del commit. El checkpoint no se incluye en historial, RunnerEvents ni stdout.

```text
agent termina
→ captura del rollout
→ PUT HTTP autenticado
→ persistencia y commit durable en RunStore
→ ACK
→ salida del runner
→ resultado terminal de Execution
→ mensajes y metadata de Conversation
→ cleanup del runtime
```

El endpoint es `PUT /runtime/executions/{execution_id}/checkpoint`, parte de la API interna de runtime y fuera de las rutas `/api` del navegador. Cada capability está vinculada a una execution concreta; solo admite revisiones consecutivas. Repetir la revisión durable con el mismo metadata y payload devuelve éxito; usar la misma revisión con otro checkpoint produce `409`. Una revisión posterior puede reemplazar el snapshot mientras la execution siga activa, para workflows que terminan más de una invocación del mismo rol. El endpoint no devuelve ni registra el body.

El worker registra `Checkpoint delivery started`, `Checkpoint delivery retry` y `Checkpoint delivery acknowledged` con execution/session/revisión/estado, nunca con payload ni token. El retry usa 1, 2, 4… segundos hasta 30 segundos con jitter y no tiene deadline final; una interrupción del control plane puede mantener el runtime en finalización hasta que vuelva. El timeout de ejecución se pausa durante cada entrega incremental y se reanuda con el tiempo restante después del ACK; antes de la entrega final se detiene. Si llega una cancelación explícita durante el envío, la supervisión difiere la eliminación del runtime hasta el ACK y la aplica después; el apagado del control plane pausa la observación y deja el runtime disponible para recovery.

`finish_task_execution` exige el checkpoint requerido antes de cerrar el turno remoto. `finalize_conversation_turn` confirma mensajes y referencia actual antes de cleanup. Si el control plane está caído, el runtime puede permanecer activo en fase de finalización y reintentar con backoff hasta recibir ACK; el timeout de ejecución del agente no acorta la entrega final. Si la DB falla, el endpoint no confirma éxito y el runtime permanece para recovery. Si el commit tuvo éxito pero se perdió el ACK, el mismo revision/payload se reenvía; el endpoint reconoce el checkpoint durable y responde otra vez. Recovery adopta el mismo intento y nunca crea otro runtime para reemplazarlo.

Si una continuación falla antes de restaurar/invocar al agente, el input todavía contiene el checkpoint anterior íntegro y puede confirmarse como estado sin modificar. Si existe un rollout nuevo pero es inválido, demasiado grande o contiene credenciales, no se sustituye por el anterior.

Una muerte abrupta del runtime antes del ACK puede impedir recuperar un checkpoint nuevo porque ya no existe en RunStore ni en los logs. No se inventa continuidad ni se fabrica estado desde stdout: la ejecución queda como fallo/interrupción no reanudable y requiere intervención. Las caídas del control plane y los fallos transitorios de DB no producen esa muerte: el runtime espera y reintenta. No se usa `pods/exec` para intentar recuperar el payload.

## Follow-up, Git y publicación

`AgentExecutionSpec` tiene un pequeño input `ConversationContinuation`: sesión lógica, sesión del proveedor, ejecución del checkpoint, ejecución anterior, rol y mensaje. No incluye paths ni el transcript. El payload de entrada se descarga mediante `GET /runtime/executions/{id}/spec`, autenticado por el token efímero de bootstrap. El token de bootstrap solo permite leer ese spec y expira a los 15 minutos. Una capability distinta, `FROG_CHECKPOINT_TOKEN`, solo permite subir checkpoints de esa execution mientras siga RUNNING; RunStore conserva su hash y la elimina al confirmar cleanup. Ninguno de esos tokens se entrega al navegador ni se escribe en logs.

El nuevo turno reutiliza el workflow, la configuración y las políticas Git existentes. Actualiza las protecciones de regresión desde el store. El contrato Git v2 distingue `base_commit_sha` de `start_commit_sha`: se conserva la base de la conversación y se fija el inicio y `expected_remote_head_sha` al último commit publicado. `GitWorkspace.prepare` comprueba la rama remota y reconstruye el checkout; el worker verifica HEAD antes de restaurar Codex. Solo entonces envía el mensaje por resume.

Las pruebas, gates, commit y push son los de `execute_task`; no hay una segunda política Git para conversaciones. Un cambio externo de rama no se sobrescribe por force-push. Las modificaciones que la política existente no permite publicar, por ejemplo una ejecución fallida antes de la verificación, no se convierten en un workspace durable: el siguiente turno queda deshabilitado si no hay estado Git publicado. Este MVP no añade snapshots del checkout ni promete recuperar cambios sin commit de un runtime destruido.

La identidad y URL de PR se heredan de la ejecución anterior. El push actualiza la misma rama y PR. Se conserva `ensure_pull_request` para publicación/promoción y adopción idempotente cuando corresponda. Los follow-ups no repiten el claim inicial, las etiquetas/transiciones del ticket ni sus comentarios de finalización: sus resultados quedan en la conversación y la ejecución. Las reviews de PR siguen usando su contrato y runtime propios.

## Concurrencia y recovery

El claim es un compare-and-set transaccional sobre `active_execution_id IS NULL` y la última ejecución esperada. El mensaje y la nueva ejecución se insertan en esa misma transacción. El primer statement es la escritura del claim, evitando upgrades de locks entre lectores concurrentes de SQLite. Un segundo mensaje devuelve 409. No hay una cola de prompts.

La UI usa la disponibilidad calculada por el backend: turno activo/cleanup pendiente, proveedor no soportado, estado o checkpoint faltante, Git no publicado, cambio de backend o configuración del proveedor e input portable ausente. La existencia efectiva de rama/SHA se comprueba en el worker; un fallo queda en el resultado durable, sin publicar sobre otro estado.

Recovery sigue siendo recuperación de una ejecución pendiente, no creación de otro turno. Los nombres/labels deterministas permiten adoptar un runtime aunque su ID no se hubiese confirmado en DB. Un runtime activo se observa de nuevo y mantiene su propio retry de checkpoint; un Job puede terminar offline solo si ya recibió ACK durable antes de perder conectividad. Si el agente termina mientras el control plane está offline, el container/Job permanece activo hasta que RunStore confirme el upload. La conversación mantiene su claim durante esa recuperación.

Solo se admite una réplica del control plane. Antes de admitir varias hacen falta ownership/fencing de supervisores y publicadores, leases, coordinación de admisión/polling y pruebas split-brain. El claim de conversación por sí solo no resuelve ese sistema.

## API y dashboard

| Operación | Resultado |
| --- | --- |
| `GET /api/agent-sessions?limit=50` | Resúmenes de conversaciones y disponibilidad |
| `GET /api/agent-sessions/{id}` | Mensajes ordenados, actividad y ejecuciones resumidas |
| `POST /api/agent-sessions/{id}/messages` | `{ "message": "..." }`; 202 con session/execution/status, o 409 si no puede continuar |
| `GET /api/agent-sessions/{id}/events` | SSE con snapshots durables y heartbeat |
| `GET /api/executions/{id}` | Añade `agent_session_id` para navegar a la conversación |
| `GET /api/executions/{id}/logs` | Console técnica existente |

El POST usa `X-Requested-With: XMLHttpRequest` y rechaza un Origin diferente. Se conserva el modelo de acceso del dashboard/control plane existente; no se añade acceso directo al cluster.

Antes de persistir un turno, el POST exige un preflight callable del runner; si falta, devuelve `409 runtime_validation_unavailable`. La disponibilidad de GET no garantiza detectar esa capacidad.

La vista está integrada en `/runs?session_id=...`. Desde una ejecución remota aparece **Continue conversation**. Distingue mensajes del usuario/agente, herramientas, comandos, cambios, pruebas y estado de ejecución. La consola técnica es de lectura y conserva enlaces al detalle de ejecución.

Se elige SSE porque solo hace falta enviar eventos del servidor al navegador. Los mensajes se envían mediante POST. Cada conexión empieza con un snapshot completo de DB y el cliente también hace GET al refrescar/reconectar. Antes de reconstruir historial, SSE consulta una revisión durable de metadata de conversación, ejecuciones, steps y eventos. Un heartbeat sin cambios no carga transcripts/logs ni reconstruye snapshots. Al cambiar la revisión se sigue enviando un snapshot completo; el coste de enviarlo crece con la conversación. No depende de eventos en memoria ni de un cursor irrecuperable. No hay PTY, stdin web ni WebSocket adicional.

Las aprobaciones siguen la política no interactiva actual. Un futuro sistema podría usar acciones pendientes durables y approve/reject HTTP; no se implementa en este hito.

## Protocols y restricciones

No se crea ningún `Protocol` nuevo ni `SessionCheckpointStore`. Se amplía el tipo del contexto de `TaskRuntimeBackend.launch` para aceptar también el sobre portable existente. Sus implementaciones reales siguen siendo `DockerAgentRunner` y `KubernetesAgentRunner`; sus consumidores son el supervisor y recovery. La semántica compartida continúa siendo el lifecycle de una ejecución completa. El contexto local solo no permitía lanzar un turno reconstruido desde metadata portable sin fabricar paths del host.

No hay S3, dependencia AWS, PVC, Pod persistente, shell/terminal remota, SSH, `kubectl exec`, `pods/exec`, permisos Kubernetes adicionales ni credenciales del control plane en runners. Cada Job sigue usando `restartPolicy: Never`, `emptyDir` y el RBAC existente.

Ver resultados y límites de las pruebas en [la validación](../validation/agent-conversations-2026-10-20.md).

## Compatibilidad de versiones

La captura lee la versión real del ejecutable instalado una vez por proceso worker. El payload no se transforma. Antes de escribir el rollout en el nuevo home se exige el mismo `provider_version` y `format=codex-rollout-v1`; no se infiere compatibilidad entre releases. Una incompatibilidad aborta antes de resume y preserva el input durable. No hay matriz especulativa de versiones.

Los checkpoints históricos sin `provider_version` siguen almacenados, pero GET/POST devuelven `provider_version_incompatible`. No se inventa su versión a partir del tag de imagen ni se reescribe su metadata. Para tener preflight antes de lanzar un runtime durante un upgrade puede declararse `agent_sessions.provider_versions.codex_cli` con la versión esperada de la imagen. Sin esa declaración el control plane no conoce el binario remoto: GET comprueba versión presente e integridad, y el worker compara siempre con la versión real antes de restore. Availability es preflight; no promete comprobar un ejecutable remoto sin arrancarlo.

Branch/SHA se verifican en el worker contra Git con el contrato existente. No se añade acceso Git desde GET ni una segunda política de branches. La API añade `execution_status` a cada mensaje: salida assistant no implica que el turno ni sus tests hayan terminado correctamente.

## Probes y siguientes hitos

`python scripts/probe_claude_cold_resume.py --image IMAGEN --report INFORME.json` ejecuta Claude real en home vacío, sin montar credenciales, caches ni repositorio. Solo si A responde con autenticación válida se elimina A y se ensaya B con un único transcript candidato bajo projects. El probe no habilita soporte de producto automáticamente. El resultado actual es [authentication_unavailable](../validation/claude-cold-resume-probe.json); falta una credencial Anthropic válida, roundtrip del nonce, minimización confirmada y E2E de producto Docker/Kubernetes. No se fabricó la segunda mitad de la prueba.

Event transport HTTP/ACK es otro hito: `RunnerEvent → HTTP autenticado → commit DB → ACK`, con replay/deduplicación, backpressure y reconexión. Aquí continúa el transporte de logs existente. Varias réplicas también quedan fuera: el CAS de sesión evita dos turnos simultáneos, pero no coordina supervisores, publicadores, polling ni admisión global. Hace falta ownership/leases/fencing y pruebas split-brain antes de subir replicas.

Para EKS se deja el [procedimiento opt-in](agent-conversations-eks-validation.md). Este trabajo no crea infraestructura AWS ni ejecuta pruebas allí.

Informe del cierre: [auditoría y validación](../validation/agent-conversations-hardening-closeout.md).
