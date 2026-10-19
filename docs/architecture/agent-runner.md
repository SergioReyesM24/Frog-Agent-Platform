# Runtimes de tareas y reviews

`ExecutionBackend` ejecuta una invocación de CLI. `TaskRuntimeBackend` administra un workflow completo mediante launch, find, status, observe, cancel y cleanup. Seleccionar Kubernetes no cambia el contrato de los agentes ni mezcla tareas con reviews.

## Tareas Jira y Linear

El control plane resuelve repositorio/SHA base y persiste `AgentExecutionSpec` antes de crear el runtime. Local conserva su contexto de filesystem. Docker y Kubernetes comparten la preparación del bootstrap en `RemoteTaskInput`; ejecutan `python -m app.runner` con el mismo spec portable. El worker clona, fija el SHA, ejecuta workflow/pruebas, valida y hace commit/push.

El worker remoto construye historial en un SQLite **efímero propio**. No accede a la DB del servidor. Los frames stdout versionados por ejecución/secuencia pasan por `_RegistryEventChannel`, que valida e importa con deduplicación durable. El control plane entrega reporting al tracker y publica/adopta PRs por las fronteras actuales. No se montan checkout, DB ni configuración del host.

## Reviews GitHub y Bitbucket

`ReviewSnapshot → ReviewExecutionSpec → worker → ReviewWorkerResult → ReviewSubmission`. La forge valida la revisión actual y publica desde el control plane. `ReviewExecutionService` selecciona local/remoto. El camino remoto no prepara ni elimina worktrees locales, ni ejecuta Git diff en el servidor. Local conserva su preparación y comprobaciones Git.

`RemoteReviewRunner` concentra persistencia, adopción y validación. Consume `ReviewRuntimeBackend`, con implementaciones reales `DockerReviewRuntime` y `KubernetesReviewRuntime`. Comparten semántica de lifecycle de un intento remoto de review. El protocolo de tareas no representa su entrada ni consumidor; no existe un spec genérico.

`app.review_runner` clona/fija base y head, hace checkout detached exactamente en head, exige workspace limpio y compara snapshots completos antes/después del reviewer. Devuelve `publication_diff` reconstruido sobre esos SHAs, para publicar anchors sin checkout local. El canal valida execution_id y base/head contra el spec durable. La forge vuelve a comprobar PR abierta y revisión actual antes de publicar. El diff es neutral, sin anchors ni APIs de Bitbucket.

## Bootstrap y credenciales

Los runtimes reciben execution_id, URL del control plane, token efímero `FROG_RUNTIME_TOKEN` e identificador del canal stdout. Descargan el input en `/runtime/executions/{id}/spec` o `/runtime/reviews/{id}/spec`. El servidor guarda solo el hash, vinculado a ejecución/estado y con caducidad de 15 minutos. La respuesta no se cachea; el worker reintenta transporte/5xx, no sigue redirecciones y retira el token antes de ejecutar agentes.

Se conservan los nombres históricos `Docker*Context`, `Docker*Request` y el campo JSON `docker` del sobre bootstrap para compatibilidad. Contienen configuración portable, no operaciones Docker. Kubernetes reutiliza el protocolo.

Docker importa únicamente variables permitidas. Kubernetes usa `secretKeyRef` a Secrets existentes en runners. El servidor no necesita leer esos Secrets; su RBAC no lo permite. Los valores no entran al spec. El token efímero de bootstrap sí aparece en env del Job: proteger la lectura de Jobs/Pods.

Los runners no reciben DB, tracker, kubeconfig ni ServiceAccount token. Reviews requieren Git de solo lectura separado de publicación. Tareas requieren Git mínimo para clone/push y variables explícitas del workflow. Los valores de Secrets tampoco se importan al entorno del control plane.

## Recovery

Se persiste QUEUED/backend antes de crear el runtime. Docker usa containers nombrados/etiquetados. Kubernetes deriva el nombre del Job de workload, execution_id e intento y verifica labels/anotaciones antes de adoptar. Su runtime_id es `namespace/job-name`; los metadatos contienen namespace, fechas, timeout y canal, sin rutas del host.

Una creación sin confirmación de DB se adopta con find. Recovery nunca crea reemplazos. Un runtime activo vuelve a observarse; uno terminal reproduce logs y finaliza; uno ausente pasa a INTERRUPTED. Errores de API/logs/persistencia preservan el runtime para reintentar. Parar el servidor desconecta observación; cancelar explícitamente detiene/elimina el runtime y registra CANCELLED.

Cleanup ocurre después de confirmar resultado, historial y efectos externos. Es idempotente. No hay TTL de Jobs ni containers con --rm: perder sus logs impediría recovery. OOMKilled y DeadlineExceeded producen fallos durables. Kubernetes consulta snapshots de logs con timeout y entrega solo salida añadida durante una observación; un supervisor nuevo reproduce desde cero.

## Kubernetes y límites

Cada ejecución crea un Job sin retries, restartPolicy Never, deadline derivado del timeout, UID/GID 10001, raíz de solo lectura y emptyDir para workspace/tmp/home. Requests/limits de CPU, memoria y almacenamiento efímero son configurables. No hay PVC, socket Docker ni Docker-in-Docker.

El despliegue usa PostgreSQL mediante RunStore/SQLAlchemy. **Una sola réplica**, también durante rollout (Recreate). La admisión cuenta Jobs activos y serializa count/create dentro del proceso. Tareas y reviews deben compartir namespace y max_concurrent_jobs. Los tokens se emiten después de esperar capacidad. Esto no es coordinación distribuida.

Las acciones autónomas de repositorio del dashboard se deshabilitan con backend de tareas Kubernetes. Las correcciones independientes de comentarios Bitbucket, todavía locales, se deshabilitan con backend de review Kubernetes. Docker conserva el comportamiento previo de esas correcciones independientes. La imagen de control plane no instala agentes CLI. Resolución de revisiones de tareas/configuración puede seguir usando Git; reviews remotas no requieren checkout local.

Pendientes: multi-réplica, claims/leases/fencing, cold resume, workspace remoto retenido, ACK/HTTP de eventos, object storage y autoscaling. La lectura completa de logs consume memoria proporcional al log del Pod. Una referencia a Secret no demuestra que su token tenga permisos mínimos: configurarlos en el proveedor.

Guías: [Docker](../guides/docker-agent-runner.md), [Kubernetes](../guides/kubernetes.md).
