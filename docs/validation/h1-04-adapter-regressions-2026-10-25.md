# H1-04 — Regresiones de adaptadores y guía de extensión

Fecha: 25/10/2026. Base de trabajo: `835cc93`. H1-02/03 están diferidos por confirmación del usuario de que no existe necesidad real de otro proveedor. Se refuerzan las capacidades actuales; no se implementa una integración hipotética.

## En qué consistía el hito

Cubrir identidades de conexión y el fallo «operación externa exitosa → confirmación local fallida → retry» con los adaptadores existentes, y publicar una guía para añadir un adaptador sin introducir dependencias del proveedor en las reglas neutrales.

Implementación de pruebas por GPT-6 Luna con razonamiento alto, en dos tareas acotadas y supervisadas por el agente principal. La guía y revisión conjunta corresponden al agente principal.

## Regresiones añadidas: 7 casos

| Área | Comprobación nueva | Frontera probada |
|---|---|---|
| PR Bitbucket | Se crea una PR externa; `save_execution_pull_request` falla; el retry adopta esa PR, con un solo POST y guarda su identidad | Cliente Bitbucket real con `httpx.MockTransport`, operación neutral `ensure_execution_pull_request` y SQLite |
| Identidad de review | Mismo proveedor, repositorio y número de PR en dos conexiones conserva dos ejecuciones consultables tras reabrir el store | `PullRequestIdentity` y persistencia real, sin colisión de `connection_id` |
| Configuración de forge | `repositories.service.pull_request` Bitbucket gana frente a un fallback GitHub contradictorio y no accede a su token | Fábrica `publish_configured_pull_request`, cliente Bitbucket y SQLite |
| Lifecycle Jira y Linear, 2 casos | El mismo ID externo de otra conexión se rechaza antes de invocar la transición del cliente | Adaptadores reales `JiraTrackerLifecycle`/`LinearTrackerLifecycle`; cliente simulado con verificación de ausencia de llamadas |
| Delivery Jira y Linear, 2 casos | El comentario externo se crea; falla una vez `mark_runner_report_published`; el replay de ese evento guarda confirmación y conserva exactamente un comentario | `run_persisted_execution`, `RunStore`, reporters y reconciliación de marcadores de los clientes reales; respuestas de API simuladas |

Los casos de delivery simulan un runner que entrega/repite el evento. No son tests de lifecycle Docker ni de reinicio de un proceso servidor. El error inyectado ocurre en la confirmación local después del comentario remoto; no se confunde con una simple repetición de una operación ya confirmada. Las APIs de trackers se simulan en sus métodos de transporte, sin reemplazar la lógica `ensure_comment` ni la persistencia durable.

La suite existente conserva política de PR draft/ready, gating de bugs, adopción GitHub tras fallo de confirmación, promoción idempotente GitHub/Bitbucket y reconciliación de comentarios entre páginas. No se debilitan validaciones, excepciones ni asserts existentes.

Archivos de pruebas: [PR y publicación](../../tests/reviews/test_pr_publication.py), [lifecycle](../../tests/integrations/trackers/test_lifecycle.py) y [delivery](../../tests/integrations/trackers/test_report_delivery.py).

## Guía

[Añadir un adaptador](../guides/adding-an-adapter.md) describe contratos existentes, composición, identidad de conexión, configuración explícita, autenticación y reintentos. Distingue creación de PR de publicación de review; documenta las limitaciones actuales del recorrido de correcciones y del spec portable de fuentes, para no prometer una extensibilidad que requiera aún cambios neutrales. No propone un cliente universal ni un framework de plugins.

## Validación y cierre

- **55 passed**, 12,98 s, en la ejecución conjunta del agente principal, con StarletteDeprecationWarning elevada a error.
- Ruff: PASS para los tres archivos de pruebas modificados.
- Enlaces locales de guía/informe y `git diff --check`: PASS.
- Sin cambios de código de producción ni Protocols nuevos/modificados.

```powershell
.venv/Scripts/python.exe -m pytest tests/reviews/test_pr_publication.py tests/integrations/trackers/test_lifecycle.py tests/integrations/trackers/test_report_delivery.py tests/integrations/test_tracker_forge_composition.py tests/integrations/forges/test_repository_discovery.py tests/repositories/test_action_publication.py tests/integrations/test_polling_composition.py -q -W error::starlette.exceptions.StarletteDeprecationWarning
.venv/Scripts/python.exe -m ruff check tests/reviews/test_pr_publication.py tests/integrations/trackers/test_lifecycle.py tests/integrations/trackers/test_report_delivery.py
```

Log local: `docs_local/pytest-h104-2026-10-25.txt`. No se repite una suite global, frontend, PostgreSQL ni un golden externo por este lote de pruebas/documentación. **H1-04 cerrado** para las capacidades actuales; H1-12 conserva el test arquitectónico como hito siguiente y la matriz sigue distinguiendo evidencias sintéticas y reales.
