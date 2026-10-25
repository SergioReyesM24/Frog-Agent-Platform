# Añadir un adaptador respetando las fronteras existentes

Guía H1-04, revisada el 25/10/2026. Se basa en las capacidades reales del [inventario H1-01](../architecture/capabilities-protocols-inventory-2026-10-25.md) y en la [estructura del proyecto](../architecture/estructura-proyecto.md). No implementa un proveedor nuevo: H1-02/03 están aplazados por falta de necesidad real.

## Acotar el caso de uso

Empieza por la operación que necesita el cliente: descubrir repositorios, crear/adoptar una PR, leer/publicar una review o reclamar/reportar una tarea. No presupongas que un proveedor debe implementar todas ellas. Anota repositorios/conexiones afectados, configuración, autenticación, runtime soportado y el resultado observable que permitirá aceptar el cambio.

Revisa los Protocols existentes antes de añadir contratos. Reutiliza uno únicamente cuando la operación tenga la misma semántica y el consumidor pueda ignorar el proveedor. Si solo existe una implementación concreta, mantén código concreto; duplicación de formato o parsing se puede resolver con funciones cohesivas. AGENTS.md exige dos implementaciones reales antes de crear un Protocol y prohíbe clientes universales de tracker/forge.

## Dónde pertenece cada operación

| Capacidad | Contrato/consumidor actual | Ubicación de la implementación |
|---|---|---|
| Descubrimiento de repositorios | `RepositoryDiscovery.discover`, valores `RemoteRepository`; setup selecciona adaptador | `app/integrations/forges/<proveedor>/repository_discovery.py` |
| Snapshot de review | `ReviewSnapshot` y operación `fetch_snapshot`; hoy los processors conocen sus clases concretas | Adaptador de forge; no atribuir al Protocol `ReviewSource` una inyección que todavía no usa el consumidor |
| Publicación de review | `CodeReviewPublisher` consume `ReviewPublisherPort` | Validación de revisión, paths API, anclas, marcadores y upsert en el adaptador |
| Crear/adoptar/promover PR de tarea | `plan_pull_request` y `ensure_execution_pull_request` consumen `PullRequestPublisherPort` | Política neutral en `app/reviews/publication.py`; API propia en adaptador; selección en `app/integrations/forges/publication.py` |
| Lifecycle de tracker | `TrackerLifecycleService` consume `TrackerLifecycle.transition` | Traducción de estados, etiquetas y condiciones remotas en `app/integrations/trackers/<proveedor>/` |
| Reporting de tarea | `TaskReporter`, entrega de reportes semánticos | Reporter del tracker en el control plane; worker remoto usa `EventTaskReporter` y no recibe credenciales de tracker |
| Resolución del repositorio de una tarea | `RepositoryCatalog`, alias y configuración neutral | El tracker interpreta su metadata y el binding; no selecciona una forge para resolver un repositorio configurado |
| CLI / workflow remoto | `ExecutionBackend` / `TaskRuntimeBackend` respectivamente | Un adaptador de tracker/forge no debe modificar ejecución de procesos ni lifecycle del runtime para introducir su API |

El recorrido de correcciones del dashboard usa actualmente `CorrectionPublisher` en `app/repositories/action_publication.py`, con política y API concretas. Si el caso real incluye esas acciones, inventaría también ese camino antes de prometer que añadir una forge solo exige cambiar su carpeta. H1-03 debe resolver el acoplamiento que impida la ampliación; no se unifica con el publicador de tareas por compartir el término «PR».

También hay restricciones que no se solucionan con una fábrica nueva: `WorkItemInput.source` admite hoy `jira`, `linear` y `native_api`, y el contexto local conserva un fallback legacy Jira/Bitbucket para credenciales. Un nuevo tracker debe identificar los cambios de contrato portable necesarios en H1-03 antes de implementarlos. No amplíes validación a strings arbitrarios ni cambies specs ya persistidos para evitar ese análisis.

## Identidad y configuración

Conserva la identidad completa. Un número de issue/PR no es global: `RunIdentity` contiene fuente, conexión e identificador externo; `PullRequestIdentity` añade repositorio. La conexión debe proceder de configuración validada, no de un identificador ambiguo enviado por el cliente. Verifica el scope antes de hacer la operación externa. Reutilizar el mismo número en dos instancias debe conservar dos historiales independientes, también al reabrir el store.

La configuración explícita de `repositories.<alias>.pull_request` tiene prioridad sobre fallbacks de forge. Mantén la selección de implementación en fábricas/composición, como `app/__main__.py`, `app/web/composition.py`, `app/web/setup.py` o `app/integrations/forges/publication.py`, según la capacidad. Tener allí imports de adaptadores y ramas por proveedor es composición legítima; no es necesario introducir un sistema de plugins para ocultarlos.

Guarda en configuración referencias a credenciales. Los clientes resuelven y registran sus valores para redacción; no los interpolan en URLs, argumentos Git, spec portable o logs. Reutiliza `GitCredentials`/`git_auth_environment` para Git y mantén los tokens de tracker/publicación en el control plane. No envíes DB, kubeconfig ni credenciales administrativas al runner para permitir al nuevo adaptador operar.

## Reintentos seguros y fallos de confirmación

Piensa siempre en el orden: operación externa exitosa → confirmación local fallida → retry. El test debe simular el fallo en esa frontera; repetir una llamada que ya tuvo éxito local no cubre el mismo caso.

- **PR de tarea:** buscar/adoptar por identidad de repositorio y pareja de ramas; crear solo si no existe. Guardar el resultado durable después de `ensure_pull_request`. Al reintentar tras fallo SQLite debe mantenerse una única PR externa y persistirse su identidad. La promoción de draft usa las reglas/versiones propias de la forge y no degrada una PR ya ready.
- **Comentarios:** usar el marcador de delivery que ofrece el reporter/cliente del proveedor y consultar la publicación existente antes de crear otra. Diferenciar respuesta HTTP perdida de fallo de confirmación durable; ambas requieren evidencia específica.
- **Lifecycle:** reclamar condicionalmente desde el estado esperado. No ejecutar trabajo si no se obtuvo el claim. Un cambio remoto posterior no autoriza a sobrescribirlo al finalizar; conservar los estados semánticos comunes y traducirlos en el adaptador.
- **Review:** validar que fuente, conexión y revisiones base/head siguen siendo las esperadas antes de publicar; no reutilizar comentarios/anclas de otro snapshot.

No ocultes un fallo de persistencia con un resultado inventado ni relances el agente para resolver únicamente una confirmación externa pendiente. Conserva cancelación y `ObservationPaused` según sus contratos actuales.

## Validación antes de anunciar soporte

Añade las regresiones de la capacidad afectada junto a su adaptador y a los consumidores compartidos. Usa los adaptadores reales con HTTP simulado y SQLite temporal para probar la frontera; evita fakes que implementen por sí mismos la garantía que se quiere comprobar. Conserva los tests de GitHub/Bitbucket y Jira/Linear, identidades de conexión, errores de validación, paginación/markers y retry tras confirmación perdida.

No hace falta un golden externo para cada cambio de documentación o test. Cuando se anuncie una combinación nueva, acredita su recorrido real y registra fuente/revisión, CLI, runtime, proveedor, SHA, resultado y límites en la [matriz de soporte](support-matrix.md). Un test con HTTP simulado no acredita una API externa real; una imagen que incluye Node tampoco acredita independencia de toolchain.

El [informe H1-04](../validation/h1-04-adapter-regressions-2026-10-25.md) identifica exactamente las regresiones ejecutadas. El [test arquitectónico de H1-12](../../tests/architecture/test_provider_boundaries.py) comprueba imports estáticos absolutos y relativos, también en funciones, en `app/domain.py`, `app/runtime/`, `app/workflows/`, `app/reviews/` y `app/storage/`. Al incorporar un proveedor, añade su prefijo a la regla. La composición fuera de esas raíces conserva la selección de adaptadores; la regla no detecta cargas dinámicas construidas con strings. Véase su [validación y alcance](../validation/h1-12-provider-boundaries-2026-10-25.md).
