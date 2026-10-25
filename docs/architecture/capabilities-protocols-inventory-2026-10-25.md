# H1-01 — Inventario de capacidades, Protocols y consumidores

Revisión: **25/10/2026**, sobre `61d435a`. Se revisó el borrador del 23/10 y se contrastaron las operaciones con el código actual. H1-01 documenta las fronteras existentes; no añade proveedores, Protocols ni refactors.

Se identifican **24 clases que heredan de `typing.Protocol`** en `app/`. Las implementaciones son estructurales: no necesitan heredar explícitamente del Protocol. Se distingue una implementación de producción de un doble de pruebas, una clase configurada dos veces y una anotación que no tiene consumidor tipado actual. El inventario de código no acredita por sí mismo un E2E de todos los proveedores.

Referencias: [estructura](estructura-proyecto.md), [runtimes](agent-runner.md), [API nativa](native-tasks-api.md) y [matriz de soporte](../guides/support-matrix.md). Las auditorías históricas conservan la fecha y revisión de su evidencia.

## Agentes y lifecycle de runtimes — 6 Protocols

| Protocol y definición | Capacidad e implementaciones de producción | Consumidores y observaciones |
|---|---|---|
| [`ExecutionBackend`](../../app/runtime/execution.py) | Ejecutar una invocación CLI. `LocalExecutionBackend`. | `CodexCliBackend`, `ClaudeCodeBackend` y `CommandCliBackend` invocan `run(ExecutionSpec)`. Una implementación actual; Docker/Kubernetes administran workflows completos y no cuentan como implementaciones de este contrato. |
| [`AgentBackend`](../../app/agents/backend.py) | Ejecutar un `AgentRequest` y devolver `AgentResult`. `CodexCliBackend`, `ClaudeCodeBackend`, `CommandCliBackend` y `_PublicationBackend` de acciones. | `WorkflowEngine` ejecuta el agente configurado; composición de tareas/reviews prepara sus políticas. `_PublicationBackend` adapta la operación de publicación a un paso del workflow; no es otro proveedor CLI. `FakeAgentBackend` está definido en `app/` como doble de prueba y no acredita otro proveedor real. |
| [`AgentRunner`](../../app/runtime/agent_runner.py) | Ejecutar un spec portable de tarea mediante `run`. `LocalAgentRunner`, `DockerAgentRunner`, `KubernetesAgentRunner`. | Composición Jira/Linear y `run_persisted_execution`; `create_agent_runner` elige backend. Los remotos también implementan `TaskRuntimeBackend` y la supervisión durable usa ese lifecycle. La admisión nativa usa directamente este último contrato mediante `run_admitted_execution`. |
| [`TaskRuntimeBackend`](../../app/runtime/task_runtime.py) | `launch/find/status/observe/cancel/cleanup` de una tarea remota. `DockerAgentRunner`, `KubernetesAgentRunner`. | `run_standalone_task`, supervisión de `agent_runner.py`, `resume_persisted_execution`, `RuntimeRecoveryWorker` y admisión nativa. No representa el proceso de una única invocación CLI. |
| [`ReviewRuntimeBackend`](../../app/reviews/task_runtime.py) | Lifecycle de un intento remoto de review. `DockerReviewRuntime`, `KubernetesReviewRuntime`. | `RemoteReviewRunner` lanza, adopta, observa y limpia; el spec/result son de review y no se sustituyen por los de tareas. |
| [`RepositoryActionRuntimeBackend`](../../app/repositories/action_runtime_backend.py) | Lifecycle de una acción remota de repositorio. `DockerRepositoryActionRuntime`, `KubernetesRepositoryActionRuntime`. | `RemoteRepositoryActionRunner` administra ejecuciones y recuperación de acciones del dashboard. Tiene spec/result propios. |

## Entorno y pruebas del repositorio — 2 Protocols

| Protocol y definición | Capacidad e implementaciones de producción | Consumidores y observaciones |
|---|---|---|
| [`RepositoryRuntime`](../../app/repositories/runtime.py) | Preparar un entorno administrado y ejecutar comandos del repositorio. `DockerRepositoryRuntime`. | `create_repository_runtime` lo selecciona; perfiles Python/JUnit delegan preparación y ejecución cuando existe. El modo local devuelve `None` y conserva el camino de procesos del host: no es una segunda clase que implemente el Protocol. |
| [`RepositoryTestProfile`](../../app/testing/profiles.py) | Descubrimiento, rutas protegidas, setup, invocación e interpretación JUnit. `PythonPytestProfile`, `JUnitCommandProfile`. | `RegressionTestVerifier` usa las operaciones de verificación RED/GREEN; `execute_task` compone el perfil por repositorio. Perfil de pruebas y runtime del entorno son capacidades distintas. |

## Lifecycle de trackers y reporting — 3 Protocols

| Protocol y definición | Capacidad e implementaciones de producción | Consumidores y observaciones |
|---|---|---|
| [`TrackerLifecycle`](../../app/integrations/trackers/lifecycle.py) | Transición condicionada entre estados neutrales. `JiraTrackerLifecycle`, `LinearTrackerLifecycle`. | `TrackerLifecycleService` reclama/finaliza el trabajo; composición y recuperación del tracker lo utilizan. La traducción de estado pertenece al adaptador. |
| [`TaskReporter`](../../app/workflows/tasks.py) | Publicar resultados semánticos de tarea. `JiraTaskReporter`, `LinearTaskReporter`, `EventTaskReporter`. | `execute_task`/`publish_task_report` invocan reporting; `app/runner.py` compone el emisor de eventos en remoto y los reporters locales. Recovery inyecta el reporter desde `integrations/trackers/recovery.py`. El control plane nativo guarda reportes validados sin fabricar un tracker externo. |
| [`TaskWorkspaceRetention`](../../app/workflows/tasks.py) | Registrar rama/workspace y retenerlo según resultado. `WorkspaceRetention` y `_EphemeralWorkspaceRetention` del worker. | `TaskExecutionContext`/`execute_task` llaman a `register` y `retain`. `JiraWorkspaceRetention` especializa la implementación del host con acciones de Jira; no se cuenta como otra implementación base independiente. |

## Reviews y creación/publicación de PR — 3 Protocols

| Protocol y definición | Capacidad e implementaciones de producción | Consumidores y observaciones |
|---|---|---|
| [`ReviewSource`](../../app/reviews/contracts.py) | Obtener un `ReviewSnapshot` neutral. `BitbucketReviewSource`, `GitHubReviewProvider`. | Los processors de cada forge llaman a `fetch_snapshot` en sus clases concretas. La búsqueda del símbolo exacto solo encuentra la declaración del Protocol: no hay consumidor de producción anotado con `ReviewSource`. Se registra esta diferencia, sin atribuirle una inyección genérica inexistente. |
| [`ReviewPublisherPort`](../../app/reviews/contracts.py) | Validar el snapshot vivo y publicar/adoptar comentarios, respuestas y anclas. `_BitbucketPublisherPort`, `GitHubReviewProvider`. | `CodeReviewPublisher.publish` usa el port. `BitbucketReviewPublisher` lo compone y `GitHubReviewProvider.publish_snapshot` pasa `self` al mismo publicador. Ambos comparten política de filtrado, marcadores y revalidación. |
| [`PullRequestPublisherPort`](../../app/reviews/publication.py) | Crear/adoptar una PR y aplicar el draft/ready planificado para una ejecución. `BitbucketClient`, `GitHubReviewProvider`. | `ensure_execution_pull_request` invoca `ensure_pull_request` y persiste el resultado. La composición selecciona el cliente. Este contrato no es el de publicación de comentarios de review. |

## Web y capacidades auxiliares — 10 Protocols

| Protocol y definición | Capacidad e implementaciones de producción | Consumidores y observaciones |
|---|---|---|
| [`LifecycleWorker`](../../app/web/contracts.py) | `run/stop` y estado `running` de un worker del servidor. `JiraPoller`, `LinearPoller`, `BitbucketPoller`, `GitHubPoller`/`GitHubPollerGroup`; `BugFollowUpWorker`, `RuntimeRecoveryWorker`, `ReviewRuntimeRecoveryWorker`, `NativeTasks`, `RepositoryActions`, `AgentConversations`. | El lifespan de `create_app` inicia/detiene los workers que compone `create_composed_app`; también incorpora acciones y conversaciones. Compartir arranque/parada no unifica semántica de pollers, recuperación, tareas y conversaciones. |
| [`RunPresenter`](../../app/web/contracts.py) | Añadir presentación propia de una fuente. `JiraRunPresenter`, `BitbucketRunPresenter`. | `create_app` elige por `(source, connection_id)` y llama a `present`. Las asignaciones están en composición web. |
| [`WorkspaceActions`](../../app/web/contracts.py) | Acciones web sobre workspaces retenidos. `JiraWorkspaceActions`. | Rutas de `create_app`: listar/consultar, pin, borrar, abrir sesión y cleanup. Una implementación compuesta sobre retención Jira. |
| [`WorkerStatus`](../../app/web/contracts.py) | Snapshot de estado del worker para el servidor. `JiraStatus`, `BitbucketStatus`, `LinearStatus`, `GitHubStatus`. | Endpoint de estado de `create_app`; wrappers concretos en `web/composition.py`. |
| [`RepositoryDiscovery`](../../app/integrations/forges/repository_discovery.py) | Descubrir repositorios como valores `RemoteRepository`. `GitHubRepositoryDiscovery`, `BitbucketRepositoryDiscovery`. | `POST /api/setup/discover-repositories` en `web/setup.py`: `_setup_repository_discovery` selecciona adaptador y la ruta llama a `discover`. API remota y autenticación permanecen en el adaptador. |
| [`GitCredentialSource`](../../app/repositories/git/auth.py) | Proveer usuario/password al helper de autenticación Git. `GitCredentials`. | `git_auth_environment`, `GitWorkspace` y workspace GitHub; Bitbucket convierte sus `BitbucketCredentials` a `GitCredentials` antes del helper. `BitbucketCredentials` tiene `token`, no `password`, y no es implementación de este Protocol. |
| [`EvidenceProvider`](../../app/evidence/collector.py) | Resolver `EvidenceQuery` a `EvidenceBundle`. `ElasticEvidenceProvider`, `JsonFileEvidenceProvider`. | `EvidenceCollector.collect` extrae identificadores y consulta el provider; `evidence/composition.py` lo construye. No depende de metadata Jira dentro del collector neutral. |
| [`RecoveryStore`](../../app/storage/recovery.py) | Consultar/finalizar workflows y tareas interrumpidas. `RunStore`. | `detect_interrupted_runs` usa estas operaciones en el arranque. SQLite/PostgreSQL son backends de persistencia de esa misma clase, no dos implementaciones del Protocol. |
| [`ResumeBackend`](../../app/agents/resume.py) | Validar sesión y construir comando de reanudación. `_CliResumeBackend`. | `ResumeBackendRegistry` resuelve el comando para retención/reanudación. La misma clase se configura para Codex y Claude; no se cuentan dos implementaciones de clase ni un fake externo como proveedor real. |
| [`TerminalLauncher`](../../app/agents/resume.py) | Comprobar disponibilidad y abrir un comando en terminal interactiva. `WindowsTerminalLauncher`, `LinuxTerminalLauncher`. | `create_terminal_launcher` selecciona plataforma; retención usa disponibilidad y launch. Linux sin sesión gráfica puede no disponer de terminal. |

Los contratos existentes con una sola implementación de producción son `ExecutionBackend`, `RepositoryRuntime`, `WorkspaceActions`, `GitCredentialSource`, `RecoveryStore` y `ResumeBackend`. Esta observación no autoriza añadir implementaciones ficticias, eliminar interfaces ni ampliar su alcance. No se ha creado o modificado ningún Protocol.

## Selección de proveedores y recorrido de PR

1. **Composición de tareas:** [`app/__main__.py`](../../app/__main__.py), [`app/runner.py`](../../app/runner.py) y composición de trackers seleccionan servicios concretos. `agents/configuration.py`, `create_agent_runner` y las fábricas de runtime seleccionan CLI/backend. Los imports concretos en estas responsabilidades no son defectos por sí mismos.
2. **Política neutral de PR:** [`plan_pull_request`](../../app/reviews/publication.py) usa estado durable (`PUSHED`, validación, tipo de trabajo, rama y commit). Los bugs requieren validación PASS; para otros cambios la política puede planificar draft. `ensure_execution_pull_request` solicita `ensure_pull_request` y después guarda el resultado.
3. **Selección de forge:** [`publish_configured_pull_request`](../../app/integrations/forges/publication.py) resuelve primero `repositories.<alias>.pull_request`; conserva fallbacks de GitHub/Bitbucket configurados. Construye `GitHubReviewProvider` o `BitbucketClient` e invoca la operación neutral. Que esta fábrica tenga ramas por proveedor corresponde a su responsabilidad de composición.
4. **Retry tras efecto externo:** si la API creó la PR y falla la persistencia local, el siguiente `ensure_pull_request` debe adoptar la existente por rama/base. El control plane conserva la identidad devuelta; el workflow/runtime no elige formatos HTTP de la forge.
5. **Reviews:** los adaptadores traducen snapshots, revisiones, anclas y comentarios. `CodeReviewPublisher` comparte filtrado y publicación idempotente sobre `ReviewPublisherPort`. Crear una PR y publicar una review son capacidades diferentes.

## Dependencias que requieren seguimiento

| Hallazgo comprobado | Interpretación y próximo paso |
|---|---|
| [`CorrectionPublisher`](../../app/repositories/action_publication.py) contiene selección, autenticación, paths/payloads HTTP y adopción de PR de GitHub/Bitbucket dentro de `app/repositories/`. `RepositoryActions`/`RemoteRepositoryActionRunner` usan su `publish` concreto. | Es otro recorrido respecto a `PullRequestPublisherPort`: añadir una forge para acciones puede exigir modificar este módulo compartido. H1-03 deberá acotar ese cambio si la ampliación real incluye correcciones de repositorio. No se unifican contratos por anticipado: este camino devuelve URL y publica correcciones draft con política propia. |
| [`LocalRunnerContext.from_task`](../../app/runtime/agent_runner.py) conserva `source == 'jira' → credential_source = 'bitbucket_environment'` cuando no hay credenciales explícitas de repositorio. | Hay conocimiento de proveedor en una convención legacy aunque no exista import directo de cliente. Configuración explícita ya usa `repository_config`; documentar y revisar solo si impide el caso real. Un test exclusivamente de imports no detecta esta clase de supuesto. |
| `ReviewSource` tiene implementaciones estructurales pero sus consumidores actuales conocen clases concretas. | No afirmar desacoplamiento del consumidor basándose solo en el Protocol declarado. Examinar el punto de composición cuando exista el proveedor/caso de uso de H1-02. |
| El AST de imports y esta inspección no son todavía una regla de arquitectura ejecutada en CI. | H1-12 sigue pendiente. Debe distinguir módulos/funciones de composición de reglas neutrales y cubrir imports absolutos/relativos dentro de funciones, sin excluir paquetes enteros. |

No se solicita un cliente universal de tracker/forge, un plugin framework ni un nuevo Protocol. H1-01 cierra el inventario; no declara completados H1-02/03/04/12 ni la extensibilidad de un proveedor aún no seleccionado.

## Comprobaciones del hito

- Recuento AST de clases que heredan de `Protocol`: 24; contraste de cada nombre/ruta con las 24 filas del inventario.
- Revisión de implementaciones y llamadas de consumo; segunda revisión con GPT-6 Luna y razonamiento alto. Se corrigieron el número de publicadores de review, los workers del lifecycle web y el nombre de la operación durable de tareas del borrador.
- Regresiones dirigidas de publicación de PR, composición tracker/forge, descubrimiento y acciones: **38 passed**, 11,38 s, con StarletteDeprecationWarning elevada a error. No se ejecuta una suite global ni un nuevo golden externo por un inventario documental.
- Validación de enlaces locales y `git diff --check` al cerrar. Fuente de diagnóstico local: `docs_local/pytest-h101-2026-10-25.txt`.
