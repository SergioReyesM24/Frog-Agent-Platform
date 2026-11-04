# Runtimes de tareas y reviews

`ExecutionBackend` ejecuta una invocación de CLI. `TaskRuntimeBackend` administra un workflow completo mediante launch, find, status, observe, cancel y cleanup. Seleccionar Kubernetes no cambia el contrato de los agentes ni mezcla tareas con reviews.

## Tareas Jira y Linear

El control plane resuelve repositorio/SHA base y persiste `AgentExecutionSpec` antes de crear el runtime. Local conserva su contexto de filesystem. Docker y Kubernetes comparten la preparación del bootstrap en `RemoteTaskInput`; ejecutan `python -m app.runner` con el mismo spec portable. El worker clona, fija el SHA, ejecuta workflow/pruebas, valida y hace commit/push.

Las tareas remotas fijan también `runner_image` en el spec: override `repositories.<alias>.runner_image`, imagen global o default. Docker/Kubernetes respetan esa referencia persistida; los specs v2 históricos sin campo mantienen el fallback global. Una referencia por tag puede cambiar de contenido: usa digest para reproducibilidad. Esto permite [imágenes derivadas por proyecto](../guides/project-runner-images.md) sin cambiar el contrato CLI ni activar Docker anidado. Reviews y acciones conservan sus imágenes independientes.

### Continuidad Git de tareas remotas

Un container Docker o un Job Kubernetes nuevo no conserva el filesystem del intento anterior; la rama Git remota conserva los commits que sí llegaron a publicarse. Antes de lanzar esos runtimes, el control plane resuelve el nombre exacto de la rama de trabajo y consulta su HEAD remoto. Si no existe, `start_commit_sha` queda fijado a `base_commit_sha`; si existe, queda fijado al SHA observado de esa rama. Ambos valores, junto con `expected_remote_head_sha` y el nombre de rama, se guardan en `AgentExecutionSpec` antes del lanzamiento.

`base_commit_sha` identifica el baseline de la rama base. `start_commit_sha` identifica el commit exacto de esta ejecución y puede ser distinto del baseline. El worker descarga el spec, clona y hace checkout de ese SHA; no elige por su cuenta el HEAD remoto como punto de partida. Así, el mismo spec reconstruye el mismo commit inicial y una nueva ejecución continúa los commits publicados aunque el Job anterior haya desaparecido. No se actualiza ni se rebasea la rama del ticket sobre avances posteriores de la rama base.

El worker comprueba que el HEAD de la rama remota sigue siendo `expected_remote_head_sha` antes de preparar el trabajo y antes de publicar. Si la rama se ha movido, registra `REMOTE_BRANCH_MOVED` y aborta; el push es normal y Git también rechaza una carrera posterior como non-fast-forward. No se usa force push, pull, merge ni rebase automáticos.

`AgentExecutionSpec` requiere `schema_version = 2`. `start_commit_sha` y `expected_remote_head_sha` también son obligatorios; el segundo contiene un SHA o `null` si la rama no existía al crear la ejecución. El worker reconstruye el SHA fijado y aborta con `REMOTE_BRANCH_MOVED` si la rama no coincide con la instantánea esperada. Una ejecución histórica con schema v1 encontrada durante recovery falla explícitamente como unsupported: no se completa `start_commit_sha` desde `base_commit_sha` ni se adapta el registro. Esos datos deben eliminarse o recrearse. Esta protección detecta cambios concurrentes, pero no serializa dos ejecuciones simultáneas: claims, leases y fencing quedan para otro hito.

La ejecución local conserva su selección de workspaces retenidos. Los follow-ups que dependen de un workspace local retenido no consultan ni sustituyen su estado Git con la rama remota.

El worker remoto construye historial en un SQLite **efímero propio**. No accede a la DB del servidor. Los frames stdout versionados por ejecución/secuencia pasan por `_RegistryEventChannel`, que valida e importa con deduplicación durable. El control plane entrega reporting al tracker y publica/adopta PRs por las fronteras actuales. No se montan checkout, DB ni configuración del host.

## Reviews GitHub y Bitbucket

`ReviewSnapshot → ReviewExecutionSpec → worker → ReviewWorkerResult → ReviewSubmission`. La forge valida la revisión actual y publica desde el control plane. `ReviewExecutionService` selecciona local/remoto. El camino remoto no prepara ni elimina worktrees locales, ni ejecuta Git diff en el servidor. Local conserva su preparación y comprobaciones Git.

`RemoteReviewRunner` concentra persistencia, adopción y validación. Consume `ReviewRuntimeBackend`, con implementaciones reales `DockerReviewRuntime` y `KubernetesReviewRuntime`. Comparten semántica de lifecycle de un intento remoto de review. El protocolo de tareas no representa su entrada ni consumidor; no existe un spec genérico.

`app.review_runner` clona/fija base y head, hace checkout detached exactamente en head, exige workspace limpio y compara snapshots completos antes/después del reviewer. Devuelve `publication_diff` reconstruido sobre esos SHAs, para publicar anchors sin checkout local. El canal valida execution_id y base/head contra el spec durable. La forge vuelve a comprobar PR abierta y revisión actual antes de publicar. El diff es neutral, sin anchors ni APIs de Bitbucket.

## Acciones manuales de repositorio

Las acciones del dashboard tienen semántica propia: `RepositoryActionExecutionSpec → RemoteRepositoryActionRunner → RepositoryActionRuntimeBackend → Docker/Kubernetes`. No se representan como tareas ni como reviews. `RepositoryActionStore` conserva informes, plantillas, estado de publicación, rama y commit; `RunStore` conserva intento, spec, backend/runtime, eventos ordenados, resultado y cleanup. Ambos usan la misma URL durable, SQLite local o PostgreSQL remoto. La base de datos es la única fuente de estos datos.

Los tipos de análisis propios usan identidades `custom-<uuid hex>` generadas por el control plane. Su definición común (incluido el nombre) y las personalizaciones viven en `repository_action_templates`; no se añade otra tabla, proveedor ni Protocol. Se comparó crear un catálogo paralelo con aprovechar las plantillas SQL existentes, y se conserva la segunda opción para mantener una única resolución de instrucciones. El sobre remoto acepta los tipos incluidos o ese formato de identidad; los análisis propios conservan exactamente la semántica de solo lectura. La admisión valida el tipo contra el catálogo actual y persiste la instantánea completa del trabajo, independiente de la definición editable. La eliminación transaccional retira únicamente definición y overrides, sin borrar ejecuciones ni invalidar su recuperación.

La selección de ramas reutiliza `GitWorkspace`: `ls-remote --heads` con credenciales Git, consulta bajo demanda y timeout de 30 segundos, sin otro cliente de forge. La admisión resuelve el SHA antes de persistir el análisis y la deduplicación activa se acota por repositorio, tipo y rama. Un avance posterior de la rama no modifica la revisión admitida. Las correcciones heredan rama/SHA del informe. Control plane y runners deben actualizarse juntos para aceptar identidades de análisis propias; una imagen anterior conserva su validación cerrada y rechazará el nuevo tipo.

`app.repository_action_runner` clona y fija el SHA del informe. Un análisis usa `AgentAccess.READ_ONLY` y compara el snapshot Git completo antes y después. Una corrección ejecuta preparación y pruebas, hace commit y push, y emite el resultado; no llama a la API del forge. El control plane persiste ese resultado antes de limpiar el runtime y crea/adopta la PR después. La búsqueda por rama/base hace idempotente el reintento de publicación.

Las correcciones remotas usan `agent_runner.git_author_name` y
`agent_runner.git_author_email`, con los mismos valores predeterminados de las
tareas remotas. El contexto filtrado incluye solo esos dos ajustes de identidad;
no se monta el `.gitconfig` del servidor. La traducción a variables Git se comparte
en `app.repositories.git.auth.git_author_environment`. Un resultado FAILED validado
del worker conserva su causa antes de recurrir al error genérico del contenedor;
los errores de validación del canal siguen teniendo prioridad.

Si una corrección pierde su Job después del push pero antes de importar el resultado, recovery crea otro intento con el mismo action_id y la misma rama determinista. El worker comprueba que la rama remota desciende del SHA fijado y devuelve su commit existente antes de iniciar otra corrección. Así no repite commit ni push.

## Bootstrap y credenciales

Los runtimes reciben execution_id, URL del control plane, token efímero `FROG_RUNTIME_TOKEN` e identificador del canal stdout. Descargan el input en `/runtime/executions/{id}/spec` o `/runtime/reviews/{id}/spec`. El servidor guarda solo el hash, vinculado a ejecución/estado y con caducidad de 15 minutos. La respuesta no se cachea; el worker reintenta transporte/5xx, no sigue redirecciones y retira el token antes de ejecutar agentes.

Las tareas de conversación Codex reciben además `FROG_CHECKPOINT_TOKEN`, una capability separada que solo autoriza `PUT /runtime/executions/{id}/checkpoint` para su execution mientras siga RUNNING. RunStore guarda el hash, la execution y la revisión; no el token. Se revoca al limpiar la execution terminal. No permite descargar el spec. El endpoint acepta únicamente checkpoint de esa conversación y confirma después del commit.

Se conservan los nombres históricos `Docker*Context`, `Docker*Request` y el campo JSON `docker` del sobre bootstrap para compatibilidad. Contienen configuración portable, no operaciones Docker. Kubernetes reutiliza el protocolo.

Docker importa únicamente variables permitidas. Kubernetes usa `secretKeyRef` a Secrets existentes en runners. El servidor no necesita leer esos Secrets; su RBAC no lo permite. Los valores no entran al spec. El token efímero de bootstrap sí aparece en env del Job: proteger la lectura de Jobs/Pods.

Los runners no reciben DB, tracker, kubeconfig ni ServiceAccount token. Reviews requieren Git de solo lectura separado de publicación. Tareas y correcciones requieren credenciales Git acotadas para clone/push; `push_credentials` permite separar lectura y escritura en las acciones manuales. Los tokens de API de publicación de GitHub/Bitbucket y Linear/Jira se quedan en el control plane. Los valores de Secrets tampoco se importan al entorno del control plane.

## Recovery

Se persiste QUEUED/backend antes de crear el runtime. Docker usa containers nombrados/etiquetados. Kubernetes deriva el nombre del Job de workload, execution_id e intento y verifica labels/anotaciones antes de adoptar. Su runtime_id es `namespace/job-name`; los metadatos contienen namespace, fechas, timeout y canal, sin rutas del host.

Una creación sin confirmación de DB se adopta con find. Recovery nunca crea reemplazos. Un runtime activo vuelve a observarse; uno terminal reproduce logs y finaliza; uno ausente pasa a INTERRUPTED. Errores de API/logs/persistencia preservan el runtime para reintentar. Parar el servidor desconecta observación; cancelar explícitamente detiene/elimina el runtime y registra CANCELLED. Un runner de conversaciones no termina mientras un checkpoint necesite ACK: si el control plane reinicia, recovery observa el mismo runtime y el runner reanuda el PUT.

Cleanup ocurre después de confirmar resultado, historial y efectos externos. Es idempotente. No hay TTL de Jobs ni containers con --rm: perder sus logs impediría recovery. OOMKilled y DeadlineExceeded producen fallos durables. Kubernetes consulta snapshots de logs con timeout y entrega solo salida añadida durante una observación; un supervisor nuevo reproduce desde cero.

## Kubernetes y límites

Cada ejecución crea un Job sin retries, restartPolicy Never, UID/GID 10001, raíz de solo lectura y emptyDir para workspace/tmp/home. Reviews y acciones mantienen `activeDeadlineSeconds`; las tareas pasan el timeout al worker, que pausa ese presupuesto durante los PUT incrementales y lo reanuda tras el ACK. Se omite el deadline del Job para permitir que la entrega final del checkpoint reintente hasta recibir ACK. Requests/limits de CPU, memoria y almacenamiento efímero son configurables. No hay PVC, socket Docker ni Docker-in-Docker.

`KubernetesJobSettings.node_selector` permite que una instalación indique su pool de nodos para Jobs. El adaptador lo copia al Pod template de tareas, reviews y acciones; si se omite, Kubernetes conserva su scheduling habitual. Esto configura placement del runtime y no cambia el spec durable, la identidad del Job ni la lógica de recovery/adopción.

El despliegue usa PostgreSQL mediante RunStore/SQLAlchemy. **Una sola réplica**, también durante rollout (Recreate). La admisión cuenta Jobs activos y serializa count/create dentro del proceso. Tareas y reviews deben compartir namespace y max_concurrent_jobs. Los tokens se emiten después de esperar capacidad. Esto no es coordinación distribuida.

Las acciones manuales de repositorio del dashboard usan el backend seleccionado en `agent_runner.backend`; con Kubernetes, cada análisis o corrección crea un Job `repository-action`. Los informes y plantillas permanecen en PostgreSQL aunque desaparezca el Pod. Las correcciones independientes de comentarios Bitbucket, todavía locales, se deshabilitan con backend de review Kubernetes. Docker conserva el comportamiento previo de esas correcciones independientes. La imagen de control plane no instala agentes CLI. Resolución de revisiones de tareas/configuración puede seguir usando Git; reviews remotas no requieren checkout local.

Las [conversaciones de agentes](../guides/agent-conversations.md) añaden cold resume de Codex mediante checkpoints en RunStore y una ejecución/runtime nuevos por turno. Los logs ya no transportan memoria de conversación: el runtime entrega el checkpoint directamente al control plane y no finaliza hasta recibir confirmación de persistencia durable. Si el control plane no está disponible al finalizar el agente, el runtime puede permanecer activo en fase de finalización mientras reintenta entregar el checkpoint. Recovery observa el mismo runtime; no se retienen Pods ni checkouts después del ACK.

Pendientes: multi-réplica, claims/leases/fencing, workspace remoto retenido, transporte general HTTP/ACK de RunnerEvents, object storage y autoscaling. La lectura completa de logs consume memoria proporcional al log del Pod. Una referencia a Secret no demuestra que su token tenga permisos mínimos: configurarlos en el proveedor.

Guías: [Docker](../guides/docker-agent-runner.md), [Kubernetes](../guides/kubernetes.md).

### Salida de acciones remotas

Los workers de acciones emiten `repository_action_output` para stdout/stderr del agente, separado de `repository_action_result.report`. Cada fragmento identifica `analyze` o `correct`, canal y texto, con esquema estricto y límite de 16.000 caracteres. El control plane valida el payload antes de persistirlo en los eventos ordenados existentes; su replay conserva la deduplicación por execution/secuencia. No se añade una tabla ni un Protocol. Se comparó importar el historial como tareas con proyectar los eventos propios de acciones; se conserva la segunda opción para respetar su semántica y evitar duplicar estado.

`RepositoryActions` proyecta detalle/logs de sus ejecuciones en el visor compartido. Las rutas HTTP de consulta despachan a esa proyección cuando el identificador pertenece a una acción remota. El resultado se lee desde `RepositoryActionStore` y los logs desde `RunStore`, incluidos tras limpiar el runtime. Las acciones antiguas sin eventos de salida conservan su informe pero no recuperan retroactivamente esos logs. Actualizar control plane y runners juntos para admitir el nuevo tipo de evento.

Los agentes de `app.repository_action_runner` se componen con `externally_sandboxed=True`, igual que las reviews remotas. En Codex de solo lectura esto evita Bubblewrap anidado y usa el guard Landlock ya existente; no elimina la protección de escritura del repositorio ni la comparación del snapshot Git.

El catálogo Git del control plane usa sus credenciales activas para descubrir ramas y fijar el SHA de admisión. No toma los valores ficticios `cluster-secret-reference` del entorno del runner Kubernetes: esas referencias solo sirven para seleccionar Secrets al construir el worker.
