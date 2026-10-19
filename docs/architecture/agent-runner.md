# AgentRunner fuera del servidor

El servidor conserva la admisión de incidencias y la composición de sus datos. Antes de lanzar un workflow resuelve `base_commit_sha` y persiste un `AgentExecutionSpec` con el snapshot del trabajo, identidad del repositorio, workflow validado, versión del workflow, proveedores de agentes y comando de pruebas. Cada intento tiene un ID propio; las filas de `workflow_runs` enlazan con ese intento.

`AgentExecutionSpec` no contiene rutas locales y se serializa como JSON. `LocalRunnerContext` conserva las rutas y referencias necesarias para el backend local; `DockerRunnerContext` contiene configuración filtrada, rutas internas fijas y nombres de variables de entorno que el proceso contenedor debe importar. Ambos ejecutan el mismo `execute_task` mediante `python -m app.runner`.

El worker reconstruye clientes, GitWorkspace, store, retención y políticas de agentes; después ejecuta preparación del worktree, workflow, pruebas, validaciones, commit, push y reporte. No transporta tokens, clientes, stores ni callbacks en el input. El servidor pasa los secretos al runtime mediante nombres de variables, no valores en el JSON. Los eventos de estado cruzan el límite por stdout; la cancelación local crea un archivo de control y elimina el contenedor por nombre.

`open_run_store(..., recover=False, initialize_schema=False)` permite que el worker abra el store compartido sin migraciones, creación de esquema ni recuperación global de arranque. El servidor mantiene la responsabilidad de inicialización y recuperación. Al reiniciar, las ejecuciones `QUEUED` o `RUNNING` pasan a `INTERRUPTED`; este hito no reconcilia ni reanuda contenedores que sigan vivos.

## Backends y límites

- `agent_runner.backend` selecciona la ejecución del workflow completo: `local` o `docker`. `execution.backend` sigue seleccionando cómo se invoca cada CLI de agente; es una frontera distinta.
- El backend Docker acepta un repositorio remoto y clona el SHA fijado dentro de `/workspace`. No monta el checkout, la configuración ni el workspace del servidor. Solo monta explícitamente el directorio de SQLite para compartir el store; con una base de datos de red no hace falta ese bind.
- Workflows que requieren un workspace retenido para un follow-up se rechazan en Docker. Tampoco se reanudan ejecuciones tras reiniciar el servidor.
- El modo Docker de `AgentRunner` cubre los workflows Jira y Linear. Las reviews de PR usan `ReviewExecutionSpec` y `ReviewExecutionService`, con selección `local` o `docker`; no reutilizan el contrato de tareas. GitHub y Bitbucket convergen en `ReviewSnapshot`, y el worker devuelve `ReviewSubmission` para que la forge valide la snapshot y publique desde el control plane.
- El worker Docker de reviews clona el remoto y fija base/head en `/workspace`. No recibe checkout montado, tokens de GitHub/Bitbucket para publicar, credenciales de base de datos ni tokens de tracker. Las credenciales Git se configuran por separado y deben tener solo lectura; las credenciales del agente se importan por nombre de variable.
- Las reviews persisten su propio spec, identidad Docker y resultado. El worker de recuperación observa contenedores incompletos y guarda el resultado; el siguiente poll reusa una review completada idéntica y publica solo tras la validación actual del proveedor.
- `ExecutionSpec` en `app.runtime.execution` describe una invocación de CLI; `AgentExecutionSpec` describe una ejecución completa de tarea.

La configuración de build, secretos, base de datos y validación está en [Docker para AgentRunner](../guides/docker-agent-runner.md). Este hito demuestra ejecución en Docker Linux; Kubernetes, Jobs, PVC, Helm, KEDA y autoscaling quedan fuera.
