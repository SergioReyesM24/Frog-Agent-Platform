# Ejecución de tareas Linear

El adaptador Linear permite ejecutar manualmente una issue con el mismo motor que Jira. El cliente GraphQL obtiene la descripción, comentarios, etiquetas y equipo/proyecto; el adaptador los convierte en un `WorkItem`. Las etiquetas configuradas identifican bugs. El motor recibe un planner y un reporter y no necesita conocer GraphQL ni Linear.

`python -m app run` consulta periódicamente las issues con `ready_label`. `TrackerLifecycleService` reclama la issue, ejecuta el workflow y publica su estado terminal; el adaptador Linear traduce esos estados a `processing_label`, `done_label`, `failed_label` o `cancelled_label`. Las etiquetas de estado se crean en el equipo si todavía no existen. `--source linear` sigue disponible para ejecutar una issue manualmente.

La etiqueta `ready_label` es la señal de ejecución y reintento, independientemente del estado de la issue o de intentos anteriores. Al reclamarla, el poller la sustituye por `processing_label`; al terminar, la sustituye por `done_label` o `failed_label`. Para reintentar una ejecución fallida, vuelve a añadir `ready_label`. El cursor persistido conserva el último intento, pero no bloquea una issue que vuelva a llevar esa etiqueta.

## Configuración

Añade estos bloques a una configuración propia, conservando las definiciones de agentes y workflows que necesites:

```json
{
  "workspace_root": "C:/AgentWorkspaces",
  "repositories": {
    "frontend": {
      "local_path": "C:/AgentRepos/frontend",
      "url": "https://github.com/example/frontend.git",
      "base_branch": "main",
      "test_command": ["node", "--test"],
      "credentials": {
        "username_env": "REPO_GIT_USER",
        "password_env": "REPO_GIT_TOKEN"
      }
    }
  },
  "linear": {
    "token_env": "LINEAR_API_KEY",
    "connection_id": "my-linear-workspace",
    "auth_scheme": "api_key",
    "team_id": "TEAM_UUID",
    "ready_label": "agent-ready",
    "processing_label": "agent-processing",
    "done_label": "agent-done",
    "failed_label": "agent-failed",
    "cancelled_label": "agent-cancelled",
    "bug_labels": ["bug"],
    "repositories": [
      {"team_id": "TEAM_UUID", "repository": "frontend", "base_branch": "main", "evidence_source": "service_logs"}
    ]
  },
  "routing": {
    "default": "workflows/simple-change.yaml"
  }
}
```

El ejemplo muestra selección y autenticación, no una configuración completa de regresión Node. Para bugs, configura un perfil con informes JUnit como explica [repository-test-profiles.md](repository-test-profiles.md); para instalar dependencias en aislamiento, consulta [docker-repositories.md](docker-repositories.md). Las credenciales Git son opcionales para repositorios públicos; sus valores y el token Linear se resuelven desde el entorno, nunca desde el JSON.

`evidence_source` es opcional y nombra una entrada de `evidence.sources`. La selección queda unida al binding exacto de equipo/proyecto y solo se consulta para tareas etiquetadas como bug. Si se omite, el contexto de evidencia informa que no hay una fuente configurada. Los identificadores y el entorno se extraen con el mismo collector neutral usado por otros adaptadores.

`connection_id` identifica establemente el workspace Linear y separa sus ejecuciones de otras conexiones. No reutilices el mismo identificador para workspaces distintos. `auth_scheme` puede ser `api_key` o `bearer` para un token OAuth. El endpoint predeterminado es `https://api.linear.app/graphql`.

Las cinco etiquetas del ciclo de vida deben tener nombres distintos. Las de estado se crean para el equipo al hacer la transición; la etiqueta de entrada debe existir y aplicarse a las issues que quieras ejecutar.

Los bindings usan IDs explícitos. Un binding con `project_id` tiene prioridad sobre el binding general de su equipo. Un equipo/proyecto sin binding falla antes de clonar; el identificador visible de la issue no se analiza para deducir el repositorio.

```powershell
python -m app ENG-123 --source linear --config config.json
```

En Linux, usa el mismo comando y un `workspace_root` apropiado al host. El adaptador añade comentarios de progreso/resultados a la issue; la configuración de agentes determina qué CLI ejecuta cada rol. La prueba `tests/integrations/trackers/linear/test_linear_node_bug.py` recorre RED, implementación, GREEN y revisión con Node y Git reales, usando un cliente Linear simulado.
