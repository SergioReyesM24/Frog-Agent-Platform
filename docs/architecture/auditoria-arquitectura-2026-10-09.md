# Auditoría de arquitectura y desacoplamiento

Fecha de la auditoría: 9 de octubre de 2026.

Objeto: evaluar la reutilización del orquestador con Windows/Linux, distintos agentes CLI, proveedores de repositorios y gestores de trabajo.

Este archivo reconstruye el informe de la auditoría realizada en esta conversación. Las observaciones, rutas, líneas y resultados de pruebas corresponden al estado revisado entonces; no constituyen una nueva ejecución de la auditoría. Algunos documentos presentes en aquella revisión, como README, roadmap y el plan Kubernetes, ya no están en el directorio al recrear este archivo.

## Dictamen

El proyecto tiene una base útil para evolucionar, pero **todavía no es una plataforma genérica por composición de adaptadores**. En el estado auditado es un orquestador especializado en Jira, Bitbucket Server/Data Center y proyectos Python, con dos agentes CLI intercambiables para parte de la ejecución.

La mejor separación está en la ejecución de procesos, la validación de workflows y los resultados estructurados. La separación más débil está entre los casos de uso y los proveedores: reglas de Jira/Bitbucket aparecen en el dominio, el motor, los backends, Git, almacenamiento, API y panel. Añadir una carpeta `github` o `linear` no resolvería este problema; obligaría a replicar flujos o ampliar condicionales en varios módulos.

La prioridad es extraer los casos de uso reutilizables y hacer que los adaptadores traduzcan datos y operaciones de cada proveedor. No recomiendo una reescritura ni un framework de plugins antes de demostrar esa separación con un segundo proveedor real.

## Alcance y método

- Inventario y análisis de dependencias de los 46 módulos Python de `app`: 12.687 líneas en el estado auditado, incluidos módulos de inicialización vacíos.
- Revisión de contratos, recorridos Jira y PR, Git/worktrees, configuración, procesos, MCP, evidencias, persistencia, API, panel, launchers y documentación de despliegue.
- Inspección de tests y ejecución de `python -m pytest -q` con Python 3.12.10 sobre Windows. Resultado y límites en la sección de validación.
- Comparación documental con fuentes oficiales de CodeRabbit consultadas durante la auditoría. No se instaló ni ejecutó CodeRabbit ni se envió código al servicio.
- El estado inicial de Git mostraba el código y documentación como archivos no seguidos. La auditoría corresponde al contenido local, no a una revisión de diferencias contra una versión previa verificable. No se inspeccionaron secretos de `.env` ni el contenido de `config.json`.

Es una auditoría transversal de arquitectura y comportamiento de sus fronteras; no certifica seguridad, rendimiento ni compatibilidad efectiva de proveedores que no se ejecutaron.

## Evaluación por frontera

| Frontera | Separación actual | Qué se puede reutilizar | Qué impide generalizar |
|---|---|---|---|
| Procesos externos | Buena | `ProcessRequest`, argv sin shell, salida incremental, timeout y cancelación | Git usa ejecutores separados y políticas distintas |
| Agente CLI | Parcial | `AgentBackend.execute`, roles lógicos, resultados comunes | El backend decide política según Jira/Bitbucket; descubrimiento y resume cerrados a dos CLIs |
| Workflow | Parcial | Esquema Pydantic/YAML, ejecución secuencial, eventos | Prompts, investigación de bugs y setup Python incrustados en el engine |
| Gestor de trabajo | Baja | Datos de `WorkItem`, poller con callbacks | Jira controla el caso de uso completo; no hay contrato para Linear/GitHub Issues |
| Proveedor de PR | Baja | Hallazgos estructurados y conceptos de revisión | Contexto, publicación, triggers y persistencia consumen formatos Bitbucket |
| Git/workspaces | Baja a parcial | Verificación de ramas, snapshots y protección de cambios | Credenciales Bitbucket, claves Jira, dos implementaciones y convenciones de proveedor |
| Tecnología del repo analizado | Baja para implementar; mayor para leer | Revisión basada en Git sin ejecutar el proyecto | Setup, RED/GREEN y tests de regresión especializados en Python/pytest |
| Windows/Linux | Parcial | `pathlib`, ramas explícitas de proceso/venv/askpass | Reanudación interactiva solo Windows; distribución y pruebas Linux pendientes |
| Evidencias | Parcial | `EvidenceBundle`, extracción y estados comunes | El protocolo recibe `ElasticSourceConfig`, routing por clave Jira |
| Persistencia | Parcial para ocultar SQL; baja para cambiar BD | SQLAlchemy dentro de un módulo | SQLite fijado, upserts específicos, reglas Bitbucket/Jira dentro de `RunStore` |
| API/panel | Baja a parcial | DTO HTTP y presentación sin importar SDK | Fuentes y backends fijos, reconstrucción de negocio en el servidor |
| CI/despliegue | Planificado | Roadmap con asociación por SHA | No había monitor CI implementado ni imagen/despliegue versionado observado |

No uso una puntuación numérica: ocultaría diferencias importantes entre sustituir un CLI, añadir una forja y ejecutar tests de otro ecosistema.

## Hallazgos prioritarios

P1 = bloquea directamente la generalización planteada o impone una regla transversal importante. P2 = deuda localizada o riesgo operativo que debe resolverse durante esa evolución. No significa que todos sean defectos de la instalación especializada actual.

### A01 · P1 · El motor conoce la procedencia de las tareas

**Evidencia:** [WorkItem.is_jira_bug][domain] reconoce `jira` y los nombres `Bug`/`Incidencia`. [WorkflowEngine._run_agent][engine] elige entre prompts Jira y Bitbucket y prepara contexto distinto según fuente y rol. `execute` valida la investigación Jira y modifica `source_metadata`.

**Impacto:** un bug de Linear no obtiene el mismo flujo por declarar otro `source`. Un nuevo proveedor exige tocar motor, dominio y decisiones asociadas. También hay reglas de negocio dependientes del idioma del tipo remoto.

**Cambio recomendado:** normalizar el tipo funcional al entrar (`bug`, cambio, revisión, corrección) y preparar prompt, permisos y contrato de salida desde el caso de uso. El motor debe ejecutar pasos y registrar resultados, sin saber qué tracker originó la tarea. La traducción `Incidencia → bug` pertenece al adaptador Jira.

### A02 · P1 · Los backends deciden permisos y persistencia por proveedor

**Evidencia:** [CodexCliBackend y ClaudeCodeBackend][backend] repiten las condiciones `bitbucket_pr/code_review`, investigador y reviewer de bug Jira para seleccionar modo de lectura. También deciden sesiones efímeras y rutas de logs por `source`. [submission_session_for][agent_mcp] vuelve a deducir el contrato MCP desde la misma fuente/tipo/rol.

**Impacto:** una PR de GitHub necesitaría nuevas condiciones en ambos agentes y MCP. No hay una sola autoridad que determine el acceso permitido y la salida requerida; estas reglas pueden divergir.

**Cambio recomendado:** `AgentRequest` debe transportar una política ya resuelta: acceso al workspace, política de sesión y contrato de resultado. El adaptador CLI traduce eso a sus flags y valida si puede garantizarlo. Un CLI sin la capacidad requerida debe rechazarse antes de ejecutarlo. No equiparar los modos de permiso de diferentes productos sin pruebas del adaptador.

### A03 · P1 · Jira y Bitbucket no se pueden combinar libremente

**Evidencia:** [load_jira_repository_resolver][main] requiere configuración y credenciales Bitbucket para el recorrido normal Jira. [JiraRepositoryResolver.for_issue][jira_routing] deriva el proyecto Bitbucket del prefijo Jira y exige exactamente un componente cuyo nombre sea el slug del repo. Aunque existe [RepositoryResolver][routing] para mapas explícitos, este también interpreta claves y proyectos Jira.

**Impacto:** Jira + GitHub o Linear + Bitbucket no son cambios de configuración. Una convención interna de una organización se ha convertido en regla de plataforma. La selección manual de repositorio permite algunos usos alternativos, pero no proporciona una frontera neutral para el recorrido normal.

**Cambio recomendado:** separar identidad de tarea, vinculación a repositorio y consulta del proveedor Git. Conservar la convención actual como estrategia opcional Jira/Bitbucket; permitir vínculo explícito o mapa sin inferir que el proyecto del tracker coincide con el de la forja.

### A04 · P1 · El flujo de implementación impone Python

**Evidencia:** [repository_setup][setup] crea `.venv` e instala mediante `uv`; devuelve error si falta `requirements.txt`. [WorkflowEngine][engine] invoca directamente `prepare_python_workspace`. [RegressionTestVerifier][regression] exige archivos `.py` nuevos en `tests` y exactamente `[interpreter, -m, pytest]` para RED.

**Impacto:** un repo Node, Java, Go, Rust o incluso Python gestionado solo con `pyproject.toml` no entra en los flujos de setup/bug actuales. Un argv de tests configurable no elimina ese acoplamiento. La revisión de PR, al ser de lectura, no tiene el mismo requisito.

**Cambio recomendado:** un perfil de herramientas del repositorio debe poseer preparación, ejecución de tests y, donde corresponda, validación RED/GREEN. Empezar con Python y un segundo perfil concreto. Para comandos sencillos basta argv explícito; usar un adaptador de test cuando haya que interpretar JUnit, colección y causas del fallo. Mantener las garantías de regresión existentes.

### A05 · P1 · La corrección de PR exige Jira aunque Jira no esté habilitado

**Evidencia:** [BitbucketWorkspace._jira_issue_key][bb_workspace] exige exactamente una clave Jira en la rama; `_fix_commit_message` la usa obligatoriamente antes del commit.

**Impacto concreto:** una PR en `feature/improve-cache` puede revisarse, pero su corrección falla al preparar el mensaje de commit. Esto afecta incluso a la modalidad documentada de Bitbucket sin Jira.

**Cambio recomendado:** mensaje neutral basado en PR/hallazgo como fallback. La clave del tracker debe ser opcional y explícita, o formar parte de una política configurable de la instalación. No deducir que todo identificador `ABC-123` es Jira.

### A06 · P1 · Falta una frontera neutral para PR y hallazgos publicados

**Evidencia:** [PullRequestContext][bb_client] conserva diccionarios de API. [ReviewProcessor/ReviewPublisher][bb_review] y [FixProcessor][bb_fix] leen `fromRef`, `toRef`, `latestCommit`, `activity_id`, `version`, resolución de hilos y anchors `ADDED/TO`. La salida común [ReviewResponse][submission] obliga a `comment_id: int`.

**Impacto:** GitHub/GitLab necesitan reproducir ese formato o duplicar los casos de uso. IDs de comentario, repositorio/instancia y ubicación de diff no están modelados de forma portable. Una revisión general y una revisión de bug también tienen esquemas de hallazgo y severidades distintos.

**Cambio recomendado:** el adaptador debe producir un snapshot neutral con identidad de proveedor/instancia/repositorio, head/base, archivos, commits e hilos normalizados. El caso de uso produce una revisión neutral; el publicador del proveedor traduce posiciones, replies, updates y checks. IDs externos opacos como cadenas. Compartir ubicación y severidad cuando tengan la misma semántica, sin forzar a que todos los resultados tengan idéntica estructura.

### A07 · P1 · La interacción «Resolver» está integrada en varias capas

**Evidencia:** [BitbucketPoller][bb_poller] interpreta resoluciones; [client.py][bb_client] contiene reconocimiento de marcadores; [ReviewPublisher][bb_review] genera las instrucciones; [RunStore.request_pr_fix][store] interpreta `threadResolvedDate`, `threadResolved` y mensajes de resultado para reactivar peticiones.

**Impacto:** la BD necesita conocer eventos y payloads Bitbucket. Trasladar la interacción a comandos de comentario, reacciones o webhooks en GitHub obliga a cambiar más que el adaptador. Marcar una conversación como resuelta y autorizar una corrección son conceptos distintos que esta integración une por convención.

**Cambio recomendado:** traducir el evento remoto a una petición explícita `RequestReview`/`RequestFix` con identidad y deduplicación. La política de interacción vive en el adaptador; el almacenamiento recibe peticiones normalizadas y conserva sus fases duraderas. Mantener polling como transporte inicial; los webhooks pueden entrar por el mismo contrato.

### A08 · P1 · El caso de uso principal está encerrado en el módulo Jira

**Evidencia:** [execute_issue][orchestrator] abarca las líneas 319–1464 en el estado auditado: routing, evidencias, preparación de dependencias, ejecución, RED/GREEN, revisión, control de cambios, commit/push, retención, reporte y registro. Crea proveedores concretos dentro del recorrido.

**Impacto:** implementar el mismo proceso desde Linear lleva a duplicar una función extensa o reutilizar código con dependencias Jira. El problema es la mezcla de responsabilidades y las decisiones concretas; la longitud por sí sola no demostraría mal diseño.

**Cambio recomendado:** extraer un servicio de implementación de tarea y un flujo de corrección de bug con dependencias explícitas. Jira conserva búsqueda, reclamación, normalización y comunicación remota. Extraer primero la política completa que cambia junta; no fragmentar en decenas de helpers cuyo orden de llamadas deba memorizarse.

### A09 · P1 · Retención, sesión y terminal son una sola responsabilidad

**Evidencia:** [WorkspaceRetention][retention] depende de `JiraClient`, fija `source="jira"`, firma autorizaciones para comentarios y follow-ups, arma comandos Codex/Claude, abre PowerShell y comprueba procesos. `open_session` devuelve 501 fuera de Windows. [resume_mcp.py][resume] mezcla configuración de CLI y limpieza PowerShell.

**Impacto:** añadir sesiones para Linear/GitHub o Linux exige editar el gestor de caducidad; un tercer CLI también necesita cambios allí. La ejecución del servicio y la apertura de una terminal son capacidades diferentes.

**Cambio recomendado:** mantener retención responsable de plazos, pins, workspace modificado y exclusión de uso. Delegar reanudación al adaptador del agente; delegar lanzamiento a un servicio de terminal de la plataforma; delegar comentarios a una autorización y un tracker abstracto. En Linux headless, devolver capacidades disponibles o un comando de reanudación; añadir PTY web solo si el producto lo necesita.

### A10 · P2 · El módulo Git depende de Bitbucket y Jira; hay duplicación real

**Evidencia:** [GitWorkspace][git] importa `BitbucketCredentials` y `app.integrations.forges.bitbucket.git_auth`, valida clave Jira y contiene setup de `.env` para tickets. [BitbucketWorkspace][bb_workspace] mantiene otro ejecutor Git y copia la implementación askpass que ya existe en [git_auth.py][git_auth]. `redact_output` está dentro de Git y lo importan agentes, engine, almacenamiento y servidor.

**Impacto:** autenticación, redacción y ejecución de Git no tienen dueño único. El módulo aparentemente genérico requiere cargar el cliente Bitbucket. Sin embargo, un workspace persistente de tarea y un snapshot temporal de PR sí tienen ciclos de vida distintos: no conviene fusionarlos por compartir Git.

**Cambio recomendado:** compartir ejecutor Git y autenticación por operación con credenciales neutrales; conservar los dos ciclos de vida encima. Extraer redacción a un módulo dueño de esa política y suministrarle secretos explícitos, sin ligarla a una forja.

### A11 · P2 · El protocolo de evidencias filtra Elasticsearch

**Evidencia:** [EvidenceProvider.collect][collector] recibe `ElasticSourceConfig`. [EvidenceConfig][evidence_config] solo admite `elasticsearch`; el collector deriva proyecto desde la clave Jira. La elección de entorno también usa convenciones de texto `dev/pre/pro`.

**Impacto:** un proveedor Datadog, Loki o MCP tendría que aceptar un objeto de Elasticsearch. La inyección existe, pero no oculta la tecnología que se pretende sustituir.

**Cambio recomendado:** collector con consulta neutral: identificadores, contexto/entorno y límites. Instanciar el proveedor con su propia configuración en composición. El vínculo de tarea a fuente de evidencias debe ser explícito; conservar extracción de texto como una estrategia configurable.

### A12 · P2 · Persistencia encapsulada no equivale a persistencia portable

**Evidencia:** [RunStore][store] crea siempre un engine SQLite; usa `sqlite_insert`, `PRAGMA`, actualización de esquema durante construcción y `database_path`. Combina historial, logs, sesiones, cola, retención y decisiones Bitbucket/Jira. El SQL Server de `sql/sqlserver_schema.sql` y el plan Kubernetes observado durante la auditoría no eran un adaptador ejecutable.

**Impacto:** SQL Server no se habilita cambiando la URL. El contrato de 1.100+ líneas de clase aumenta lo que los consumidores necesitan conocer; además, claves de corrección y caché actuales no incluyen una identidad neutral de instancia/proveedor para múltiples conexiones.

**Cambio recomendado:** retirar interpretación de payloads remotos del store; agrupar operaciones por responsabilidades usadas realmente (historial, peticiones duraderas, workspaces). Mantener una implementación SQLite al principio. Añadir conexión/migraciones y segundo dialecto cuando se requiera, con tests sobre ese motor; no crear un repositorio abstracto por tabla.

### A13 · P2 · API y panel descubren proveedores por condicionales

**Evidencia:** [create_app y proyecciones][server] reciben pollers concretos y usan `bitbucket_poller.client` para obtener URLs. Retención solo se expone para Jira. El servidor agrupa ejecuciones de fix mediante nombres como `bitbucket-pr-fix-attempt-*`. [dashboard.html][dashboard] fija botones Codex/Claude y texto Bitbucket.

**Impacto:** añadir proveedor/agente requiere editar presentación y reconstrucción histórica además del adaptador. Renombrar workflows puede modificar cómo se agrupan ejecuciones.

**Cambio recomendado:** DTO con URL, proveedor, tipo de ejecución, relación padre/hijo y acciones/capacidades disponibles, emitido por el servicio. Panel renderiza acciones declaradas; el servidor no deduce parentesco a partir del nombre del workflow ni consulta un cliente remoto para presentarlo.

### A14 · P2 · La configuración aparenta más libertad de la que tiene

**Evidencia:** [WorkflowRouter][router] admite fuentes como cadenas, pero reserva `base_branch` para Jira. [BitbucketReviewProcessor][bb_review] valida que haya un paso reviewer y después recupera siempre `agent_results["review"]`, sin exigir ese ID en la validación. [FixProcessor][bb_fix] carga su workflow incluido y espera `implement`. Prompts se cargan desde el árbol de fuentes y no desde un catálogo configurable. Backends se descubren únicamente con `which("codex")` y `which("claude")`.

**Impacto concreto:** un workflow de revisión válido con `id: analyze` ejecuta el agente y falla después al buscar `review`. Cambiar el papel lógico o añadir un backend no es una extensión solo de configuración. Tampoco había paquete instalable con recursos declarados en el inventario observado.

**Cambio recomendado:** consumir el ID del paso validado o rechazarlo antes de ejecutar, y expresar los invariantes de cada caso de uso en una validación única. Configuración tipada por bloque, catálogo explícito de agentes y recursos de paquete. No prometer plugins dinámicos antes de necesitar instalación de terceros.

### A15 · P2 · Cancelación y límites difieren según ejecutor

**Evidencia:** [ProcessRunner][runner] implementa timeout y cancelación del árbol. [GitWorkspace._git][git] usa `subprocess.run` sin timeout; [BitbucketWorkspace._git][bb_workspace] usa timeout de 180 s pero no la misma cancelación. [repository_setup][setup] aplica el timeout recibido a cada subcomando, no como presupuesto total del paso.

**Impacto:** el cierre ordenado puede quedarse esperando clone/fetch/push; un paso compuesto puede superar el tiempo que aparenta declarar. Esta diferencia será relevante en servicios Linux y workers supervisados.

**Cambio recomendado:** política común de timeout/cancelación en el ejecutor Git y presupuesto restante para operaciones compuestas. No convertir cada comando Git trivial en una nueva capa de negocio; reutilizar la ejecución existente donde preserve las garantías necesarias.

### A16 · P2 · Identidad y seguridad de entorno son específicas de la instalación

**Evidencia:** [process_environment.py][environment] elimina prefijos Jira/Bitbucket/Elastic y registros, pero no conoce futuros `LINEAR_*`, `GITHUB_*` o credenciales CI. [load_env][main] tiene una lista fija; [BitbucketCredentials.load][bb_client] busca `.env` en el perfil de Codex. [RunRegistry][registry] usa `(source, external_id)` y campos Jira, sin instancia/conexión remota.

**Impacto:** al añadir proveedores, sus secretos heredados podrían llegar a agentes/tests si no se actualiza la política; dos instancias de una misma fuente podrían colisionar. El servicio depende incidentalmente del perfil de un producto CLI.

**Cambio recomendado:** cada integración registra sus credenciales en la composición; construir entornos por propósito con permisos explícitos. Separar configuración del servicio del estado nativo del agente. Identidad de trabajo debe incluir conexión/instancia y repositorio cuando corresponda. Este es un riesgo concreto de extensión, no una afirmación de filtración observada en la ejecución.

### A17 · P2 · Publicación de revisiones y validación requieren reglas explícitas

**Evidencia:** [ReviewPublisher][bb_review] publica con el contexto tomado antes del agente y no vuelve a verificar head antes de anclar comentarios; `_finding_anchor` solo comprueba archivo modificado y línea positiva, no que sea una línea añadida del diff. El flujo fix sí vuelve a comprobar origen/head antes del push. [orchestrator][orchestrator] permite publicar cambios revisados en tareas no Bug aunque falle validación posterior; [FixProcessor][bb_fix] admite `tests_unrelated` tras un intento fallido.

**Impacto:** un commit nuevo durante una revisión puede hacer que los comentarios correspondan a un snapshot anterior. «Workflow exitoso», «cambios publicados» y «validación aprobada» no son la misma condición. Duplicar flujos para otra forja puede cambiar estas garantías accidentalmente.

**Cambio recomendado:** revisión ligada a base/head y localización real de diff, con revalidación o publicación marcada como obsoleta. Política de entrega única que represente verificación, excepción y estado de publicación. Mantener diferenciadas las políticas actuales hasta que se decida explícitamente cuáles son universales.

### A18 · P2 · Reportes y documentación no siempre preservan el contrato real

**Evidencia:** `_jira_failure_comment` sustituye globalmente `codex` por `agent`, sin distinguir texto humano de identificadores. El test de fallo de agente obtiene `Phase: agent` y `Backend: agent_cli` cuando esperaba `Codex`/`codex_cli`. El README auditado describía creación de rama `agent/<CLAVE>` desde la rama por defecto remota; el resolver automático usaba `feature/<CLAVE>` y `jira.base_branch` con fallback `develop`. También presentaba instalación de requirements como condicional a que existiese, mientras setup devolvía error si faltaba.

**Impacto:** diagnósticos y documentación pueden inducir a interpretar otra integración, fase o base de trabajo. La generalización no debe hacerse reemplazando nombres de producto en todo el texto, porque altera identificadores técnicos.

**Cambio recomendado:** construir mensajes desde un resultado tipado con código estable y nombre visible del backend; traducir solo etiquetas de presentación. Actualizar README a las rutas efectivamente soportadas y mantener tests sobre el comportamiento contractual. El test de prompt que exige una frase literal requiere revisión separada: su fallo no demuestra que el idioma o modo de lectura hayan dejado de exigirse.

## Qué está bien diseñado y conviene preservar

- `AgentBackend.execute(request)` es una interfaz pequeña que oculta comandos y parsing de streams. `FakeAgentBackend` permite aislar el motor. El problema está en el contenido del request y las decisiones del adaptador, no en necesitar muchas más interfaces.
- `ProcessRunner` absorbe comunicación, decodificación incremental, stdin, timeout y finalización de procesos. Su API evita que cada caller coordine subprocess por su cuenta.
- Los modelos de workflow y submission rechazan campos desconocidos y resultados inválidos. MCP guarda una propuesta local; el servicio posee la publicación remota. Esta separación ayuda a añadir otro transporte de resultados.
- Los checks Git/snapshots y la protección por hash de tests de regresión son garantías valiosas. Deben sobrevivir al movimiento de módulos.
- El flujo fix conserva fases duraderas (`COMMITTED`, `RESULT_READY`) para reintentar push/comentario sin volver a ejecutar cambios ya preparados. La normalización del proveedor debe preservar esta semántica.
- La recogida de evidencias devuelve estados y datos, y Elasticsearch permite inyectar el cliente HTTP. Son buenos puntos de partida para testabilidad y reemplazo.

## Arquitectura objetivo: contratos mínimos y dueños claros

Separar **tracker**, **forja Git**, **agente** y **perfil de herramientas** como elecciones independientes. GitHub puede cubrir tracker y forja con adaptadores diferentes; Linear cubre tracker y contexto de requisitos, no operaciones Git.

```mermaid
flowchart LR
  J[Jira / Linear / GitHub Issues] --> T[Adaptador de tareas]
  G[Bitbucket / GitHub / GitLab] --> P[Adaptador de PR y eventos]
  T --> U[Implementar tarea / corregir bug]
  P --> R[Revisar PR / aplicar hallazgo]
  U --> E[Motor de pasos]
  R --> E
  E --> A[Adaptadores de agente]
  E --> B[Perfil de herramientas del repo]
  U --> W[Git y workspaces]
  R --> W
  U --> S[Estado duradero]
  R --> S
  U --> O[Publicación por proveedor]
  R --> O
  S --> V[API y panel con capacidades]
```

Este esquema expresa responsabilidades, no obliga a crear un archivo/clase por caja.

| Contrato | Operaciones orientativas | Complejidad que oculta |
|---|---|---|
| Adaptador de tareas | obtener tarea normalizada, reclamar trabajo, comunicar resultado | REST/GraphQL, JQL/filtros, labels/estados, formato de documentos |
| Adaptador de PR | snapshot para revisión, peticiones normalizadas, publicar revisión | IDs, paginación, eventos, anchors, threads, versiones y checks |
| Agente | ejecutar solicitud con política/contrato; reanudar si dispone de esa capacidad | flags, streams, MCP/configuración, sesiones del producto |
| Herramientas del repositorio | preparar; verificar; confirmar regresión cuando esté soportado | Python/Node/Java, dependencias, informes y significado de exit codes |
| Workspace | preparar tarea o snapshot; inspeccionar; publicar commit verificado | Git, autenticación, ramas, mirrors y control de concurrencia |
| Estado duradero | registrar ejecución; reclamar petición; conservar workspace | transacciones, exclusión, recovery y dialecto SQL |

No exigir que todos soporten todo: revisión, edición, salida estructurada, sesión reanudable y terminal local son capacidades distintas. Las combinaciones imposibles deben rechazarse en validación previa, sin rebajar controles para hacer que un adaptador encaje.

`source_metadata: dict[str, Any]` no es una frontera suficiente si cinco módulos conocen sus claves internas. Usar payloads tipados para el contexto funcional; conservar JSON libre únicamente para metadatos del adaptador que no necesite interpretar el núcleo. Separar identidad de tarea de estado mutable de ejecución: hoy `WorkItem` requiere workspace/rama incluso antes de preparar el repo y contiene ID de almacenamiento.

### Dos opciones consideradas

**Opción A: catálogo explícito de adaptadores y servicios de caso de uso.** Composición central que crea implementaciones y las inyecta; nuevos proveedores se añaden en ese punto. Menos superficie pública, dependencias verificables y pruebas más sencillas. Es la recomendada ahora.

**Opción B: framework dinámico de plugins, entry points y DSL extensible.** Permite instalar terceros sin tocar composición, pero exige compatibilidad/versionado de contratos, descubrimiento, lifecycle y validación de capacidades. No resolvería por sí mismo las reglas Jira/Bitbucket filtradas y añadiría complejidad prematura. Considerarlo después de estabilizar dos implementaciones por frontera importante.

Un CLI genérico por argv puede servir para operaciones sencillas con salida documentada. No sustituye un adaptador cuando hay que garantizar permisos, interpretar eventos, reanudar sesiones o recibir resultados tipados. Para resultados, mantener MCP donde el agente lo soporte y añadir JSON/schema o archivo de entrega validado para otros; el contrato del caso de uso debe ser el mismo.

## Portabilidad real

### Windows y Linux

El worker Python tiene decisiones explícitas para ambos sistemas y no depende globalmente de PowerShell. Eso es una base de portabilidad, no una validación completa. La terminal del panel sí es exclusivamente Windows. El launcher C# fija además la ubicación de instalación en el Escritorio (`Orquestador de agentes/v1orquestador`), y los recursos se encuentran recorriendo carpetas del código fuente.

Para distribuir: un entrypoint instalable, recursos empaquetados, configuración/rutas independientes del checkout y prueba de instalación limpia. Matriz Windows/Ubuntu que ejecute realmente procesos, Git, worktrees, askpass, Unicode, rutas con espacios, cancelación y los adaptadores CLI soportados. Los mocks de `os.name` y backends ayudan pero no certifican otra plataforma.

La imagen Linux y terminal PTY/WebSocket figuraban en el plan auditado, no como implementación. Si se necesita una sola instancia, no hace falta resolver todo el escalado antes de entregar portabilidad.

### Concurrencia y despliegue

El registro es local al proceso; Jira reclama con lectura seguida de actualización de labels, no una transacción distribuida. El servidor inicia pollers y follow-up worker como tareas independientes. SQLite tiene claims atómicos para algunos jobs, pero no hay un dueño duradero común de todos los trabajos/workspaces. `open_run_store` recupera ejecuciones incompletas suponiendo que son de un proceso anterior; no puede aplicarse sin más mientras otro worker siga activo.

Mantener una réplica como contrato inicial. Antes de varias: lease/claim por ejecución, exclusión de workspace, identidad de worker y recovery condicionado a lease caducado. No basta con cambiar SQLite por SQL Server.

## Comparación funcional con CodeRabbit

Las capacidades siguientes reflejan las fuentes oficiales consultadas durante la auditoría, no una prueba propia del servicio ni una inspección de su código interno.

### Revisión de PR

CodeRabbit documenta revisión inicial, revisión incremental por nuevos commits, resumen, comentarios, conversación mediante menciones y sugerencias aplicables. También combina análisis con linters y herramientas de seguridad. El repo auditado publica resumen y hasta cinco hallazgos HIGH/MEDIUM con confianza mínima de 0,8; vuelve a revisar por solicitud explícita al resolver el comentario del bot, no por cada commit. No incorpora un catálogo equivalente de analizadores dentro del recorrido PR y el prompt prohíbe ejecutar tests/scripts. [Fuente: revisión de PR de CodeRabbit](https://docs.coderabbit.ai/guides/code-review-overview).

Esto no implica que deba copiar todas sus funciones. Para este proyecto, el salto relevante es tener revisión ligada a revisión Git, hallazgos verificables y publicación independiente del proveedor. Incrementales, memoria y analizadores pueden añadirse después sin rediseñar esas fronteras.

### Proveedores Git

La documentación consultada enumera GitHub Cloud/Enterprise Server, GitLab.com/self-managed, Azure DevOps, Bitbucket Cloud y Bitbucket Data Center. Cada plataforma tiene autenticación y permisos propios. El repo auditado implementa Bitbucket Server/Data Center: no equivale a soporte de Bitbucket Cloud ni de toda la familia Atlassian. [Fuente: plataformas de CodeRabbit](https://docs.coderabbit.ai/platforms/overview).

CodeRabbit tiene una interfaz funcional común entre forjas, pero no es neutral en cada capacidad. La revisión remota desde su CLI, por ejemplo, tiene restricciones distintas. Esto respalda diseñar capacidades explícitas en lugar de asumir paridad total entre adaptadores.

### Jira y Linear

CodeRabbit puede incorporar requisitos de issues enlazadas y contrastarlos con el cambio. Documenta referencias de Jira/Linear en la descripción de PR y la necesidad de habilitar integración; en esa validación no analiza los comentarios de las issues según la documentación consultada. [Fuente: validación de requisitos](https://docs.coderabbit.ai/issues/pr-validation).

Linear documenta también creación de issues a partir de comentarios de revisión. Esto conecta revisión con seguimiento de trabajo; no convierte a Linear en alojamiento de repositorios. [Fuente: integración oficial de Linear](https://linear.app/integrations/coderabbit).

En este repo los comentarios Jira sí se usan como contexto de tarea, pero la revisión Bitbucket no incorpora por sí misma un vínculo neutral a requisitos del tracker. Un `TaskContext` explícito permitiría revisar la misma PR con Jira, Linear o sin tracker.

### MCP y tecnologías del proyecto

CodeRabbit actúa como cliente MCP para reunir contexto de herramientas externas; permite conexiones personalizadas y controlar herramientas disponibles. Sus conexiones documentadas usan endpoints alcanzables y autenticación; hay opción de túnel para redes privadas y límites por plan. [Fuente: conexiones MCP](https://docs.coderabbit.ai/connections/mcp-servers).

El MCP del repo cumple otra función: los agentes llaman un servidor stdio para entregar resultados; las sesiones reanudadas tienen herramientas de comentario/follow-up Jira. Tener MCP no elimina el acoplamiento de tareas/PR. Para adoptar el enfoque de contexto de CodeRabbit, habría que añadir una frontera de proveedores de contexto, preservando el contrato de entrega actual.

Para tecnologías de código, CodeRabbit documenta ejecución aislada en cloud, exploración del repositorio y analizadores de distintos ecosistemas. Es su descripción pública de producto, no evidencia de sus módulos/interfaces internos. [Fuente: arquitectura pública](https://docs.coderabbit.ai/overview/architecture). En este repo la lectura Git es bastante independiente del lenguaje; la preparación y validación de cambios siguen siendo Python.

### CLI como integración posible

La documentación consultada ofrece instalación Windows, macOS/Linux y salida NDJSON con `--agent`. El CLI podría implementarse como proveedor de revisión especializado que transforma resultados a hallazgos neutrales, no como agente implementador arbitrario. Su revisión remota está limitada a GitHub Cloud; la local requiere worktree Git y tiene alcance/contexto distinto de la revisión de PR. Debe fijarse y probarse la versión/protocolo, y manejar autenticación, límites y resultados que requieran acción. [Fuente: CLI de CodeRabbit](https://docs.coderabbit.ai/cli/overview).

Dos alternativas de integración: instalar CodeRabbit directamente en la forja, dejando a este servicio implementar tareas; o usar su CLI como revisión previa y mantener la publicación propia. La primera reduce mantenimiento de revisión, pero no arregla las interfaces del orquestador. La segunda requiere normalización y evita publicaciones duplicadas. Ninguna necesita que el núcleo conozca flags de CodeRabbit.

**Lección aplicable:** separar transporte/entrada, contexto, análisis, herramientas por tecnología y publicación.

**Límite de la comparación:** no se auditó el código interno de CodeRabbit ni se midió su calidad sobre este repo; las funciones y restricciones citadas provienen de sus documentos públicos a fecha de consulta.

## Secuencia de evolución recomendada

1. **Fijar contratos y comportamiento actual.** Inventariar capacidades soportadas; resolver clave Jira obligatoria en PR, ID de paso `review`, documentación divergente y timeout Git. Añadir pruebas de esos comportamientos antes de moverlos.
2. **Mover política fuera de agentes y engine.** Request con permisos/sesión/resultado; prompts preparados por caso de uso; normalizar tipos de trabajo. Mantener agentes y workflows actuales.
3. **Separar tracker de forja.** Snapshot neutral de PR y tareas; mantener convención Jira/Bitbucket como política opcional; Git/auth neutral. Añadir GitHub PR como prueba real de la frontera, sin tocar `engine.py` ni backends para identificarlo.
4. **Añadir Linear al mismo caso de uso.** Validar Linear + GitHub y Jira + GitHub. No duplicar el orquestador Jira; parametrizar reportes mediante el adaptador.
5. **Perfiles de repo y tercer backend.** Python más Node u otro ecosistema real; otro CLI con contrato de resultados/capacidades. No habilitar RED/GREEN en un perfil que no pueda interpretarlo correctamente.
6. **Distribución y sesiones.** Instalación limpia Windows/Ubuntu; terminal/sesión separadas de retención; acciones dinámicas en API/panel. SQL Server y varios workers después, si son requisitos de despliegue.

### Criterios que demostrarían desacoplamiento

- Una PR GitHub usa el mismo servicio de revisión y los mismos esquemas sin cambios por proveedor en engine/backends.
- Un bug Linear usa el mismo flujo protegido de regresión que Jira; solo cambia la entrada/salida del tracker.
- Una PR sin tracker y sin clave Jira en su rama puede corregirse y publicar un commit.
- Python y un segundo ecosistema usan el mismo motor y distintos perfiles de preparación/verificación.
- Un CLI sin MCP puede entregar un resultado validado; uno sin acceso de lectura garantizable es rechazado cuando la operación lo exige.
- Windows/Ubuntu pasan pruebas de procesos y Git reales; el panel ofrece únicamente acciones disponibles en ese host.
- Dos conexiones con IDs externos coincidentes no comparten cursor, caché, petición de corrección ni workspace por accidente.
- Reiniciar tras commit/push o fallo al publicar comentario conserva idempotencia y no vuelve a ejecutar una corrección ya preparada.
- Cambiar proveedor no añade nuevas reglas a `RunStore` para interpretar JSON remoto, nombres de workflow o textos visibles.

## Validación de la auditoría

Resultado de la ejecución original de `python -m pytest -q`: **376 passed, 2 failed**, una advertencia, 372,62 segundos. Entorno Windows, Python 3.12.10. Se ejecutó la suite completa una vez; no se cambiaron código, tests, tipos ni validaciones para obtener resultados favorables. Al recrear este documento no se han vuelto a ejecutar las pruebas.

1. `tests/integrations/trackers/jira/test_app.py:557`, `GitFlowTest.test_run_preserves_changes_on_test_failure_only`: espera `Phase: Codex`; el comentario observado contiene `Phase: agent`, `Error: agent_FAILED` y `Backend: agent_cli`. La sustitución global en `_jira_failure_comment` explica la diferencia; el informe no deduce de este fallo que se haya publicado un cambio que debía bloquearse.
2. `tests/workflows/test_workflow_engine.py:225`, `WorkflowEngineTest.test_pull_request_review_prompt_is_read_only_and_returns_agent_result`: espera la frase «Redacta en español todo el texto visible»; el prompt decía «Redacta en español todo el texto que leerá una persona». Es un desacuerdo literal de redacción; la instrucción de idioma seguía presente.

La advertencia de deprecación procedía de FastAPI/Starlette TestClient y su uso de httpx. El archivo de dependencias no fijaba la mayoría de versiones ni había lockfile observado, por lo que no era una ejecución reproducible contra un conjunto de dependencias inmóvil.

La compatibilidad Linux, CLIs autenticados y APIs remotas reales no se ejecutaron. Los tests locales ejercitan Git/worktrees/procesos reales y simulan distintas fronteras externas; eso aporta evidencia de comportamiento local, no paridad completa de plataformas.

## Decisiones aceptadas el 10 de octubre de 2026

La ejecución de tests del repositorio incorpora un primer contrato de runtime seleccionable. El modo local conserva el flujo Python existente; Docker queda opt-in en configuración global o por repositorio y permite preparar una imagen desde Dockerfile o usar una imagen publicada. El comando de tests se declara como argv. El workspace se monta de solo lectura y las excepciones de escritura quedan limitadas a volúmenes configurados; la configuración solo entrega variables permitidas al contenedor. Este cambio atiende la frontera de “perfil de herramientas del repo” de forma acotada y preserva el orden de los pasos, las reglas de RED/GREEN y las verificaciones de integridad de regresiones.

Los contenedores de tests requieren un daemon Docker Linux local; no se inicia Docker Desktop automáticamente. La configuración inválida o un daemon inaccesible producen un error explícito, sin fallback silencioso a instalaciones del host. El primer hito cubre un contenedor, no Compose ni servicios auxiliares múltiples. La ruta Jira RED/GREEN conserva pytest como requisito. Estas decisiones reducen el acoplamiento del setup de Python, pero no demuestran por sí solas el desacoplamiento general descrito en esta auditoría ni resuelven el dictamen transversal.

La validación de este cambio combina pruebas simuladas de configuración, montajes y limpieza con una prueba real sobre Docker Desktop y un daemon Linux. La prueba real instala pytest durante el build y ejecuta RED/GREEN con JUnit en un repositorio temporal. También detectó y permitió corregir la creación de puntos de montaje dentro del workspace de solo lectura. El detalle de resultados y los fallos pendientes de la suite general se recogen en [validación del hito Docker](../validation/validacion-runtime-docker-2026-10-10.md).

## Referencias locales

Las líneas corresponden al estado auditado y pueden variar si el código cambia.

[domain]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/domain.py:38>
[backend]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/agents/backend.py:31>
[agent_mcp]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/agents/mcp/session.py:135>
[submission]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/agents/submission.py:61>
[engine]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/workflows/engine.py:192>
[setup]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/testing/python_setup.py:23>
[router]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/workflows/router.py:80>
[main]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/__main__.py:132>
[routing]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/repositories/catalog.py:25>
[jira_routing]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/trackers/jira/repository_routing.py:47>
[orchestrator]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/trackers/jira/orchestrator.py:319>
[regression]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/trackers/jira/regression.py:66>
[git]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/repositories/git/workspace.py:40>
[git_auth]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/forges/bitbucket/git_auth.py:16>
[bb_client]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/forges/bitbucket/client.py:83>
[bb_workspace]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/forges/bitbucket/workspace.py:444>
[bb_review]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/forges/bitbucket/review.py:166>
[bb_fix]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/forges/bitbucket/fix.py:157>
[bb_poller]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/forges/bitbucket/poller.py:135>
[collector]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/evidence/collector.py:17>
[evidence_config]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/evidence/configuration.py:35>
[retention]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/repositories/retention.py:180>
[resume]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/integrations/trackers/jira/resume_mcp.py:38>
[store]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/storage/persistence.py:211>
[server]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/web/server.py:365>
[dashboard]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/web/dashboard.html:588>
[runner]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/runtime/process_runner.py:133>
[environment]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/runtime/environment.py:6>
[registry]: <C:/Users/Sergi/Documents/ChatGPT/Frog Agent Platform/app/run_registry.py:10>
