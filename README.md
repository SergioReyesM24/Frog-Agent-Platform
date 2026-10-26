# Frog Agent Platform

Orquestación de agentes CLI para tareas y revisiones de PR, con adaptadores de trackers y forjas y entornos de repositorio locales o Docker, con runtimes de tareas y reviews local, Docker o Kubernetes.

## Organización

- `app/integrations/trackers/`: Jira y Linear.
- `app/integrations/forges/`: Bitbucket y GitHub.
- `app/agents/`: backends, políticas, submissions, sesiones y MCP.
- `app/workflows/` y `app/reviews/`: ejecución y contratos compartidos.
- `app/repositories/`, `app/testing/` y `app/runtime/`: Git, entornos del repositorio, validación y procesos.
- `app/web/`, `app/storage/` y `app/evidence/`: API/dashboard, persistencia y evidencias.
- `tests/`: pruebas organizadas por las mismas responsabilidades.
- `prompts/` y `workflows/`: recursos de ejecución.
- `docs/`: arquitectura, guías e informes de validación.

Consulta la [guía de estructura](docs/architecture/estructura-proyecto.md) y el [índice de documentación](docs/README.md).

La [matriz de soporte](docs/guides/support-matrix.md) distingue los recorridos probados con servicios reales, las simulaciones y las combinaciones pendientes de validar.

La [API propia de tareas](docs/guides/native-tasks-api.md) permite crear tareas, ejecutar agentes y consultar resultados sin configurar Jira ni Linear. Incluye autenticación, idempotencia, cancelación y reintentos con Docker.

El [roadmap del producto](ROADMAP.md) recoge hitos, tareas marcables, evidencias y decisiones pendientes.

El recorrido [H3 de entorno demo local](docs/guides/demo-environments.md) identifica disponibilidad y SHA inmutable con estado durable y recuperación. Observa una demo controlada aportada por el operador; no despliega aplicaciones ni implementa las evaluaciones de H4.

La [evaluación HTTP de H4](docs/guides/demo-evaluation.md) compara revisiones de esa demo con una suite fija, conserva evidencia por SHA y muestra resultados informativos en `/evaluations`. No concede aprobación ni automatiza merges.

## Ejecutar

Instala `requirements.txt` en un entorno virtual. Para la primera configuración, ejecuta el asistente incluido; los ejemplos `.env.example` y `config.example.json` quedan como referencia manual.

Para crear la configuración inicial con el asistente local, ejecuta `python -m app setup` y abre la dirección que muestra la terminal (por defecto `http://127.0.0.1:8000`). El asistente comprueba el CLI y las conexiones seleccionadas, y guarda los secretos en el `.env` local. Las URLs son editables para servicios alojados por cada organización.

Toda la interfaz —monitor (`/runs`), repositorios (`/repositories`) y configuración (`/setup`)— usa una aplicación React con TypeScript. Los enlaces anteriores con `/?issue=...` siguen abriendo el detalle. El código de interfaz vive en `frontend/src/`, los estilos en `frontend/src/styles.css` y `app/web/ui/`, y `npm --prefix frontend run build` genera los archivos servidos en `app/web/static/`.

En `/repositories` puedes ejecutar revisiones completas, búsqueda de bugs y detección de código muerto sobre los repositorios configurados, editar prompts comunes o por repositorio y generar una PR con correcciones a partir de un informe. Consulta la [guía de acciones por repositorio](docs/guides/repository-actions.md).

```sh
python -m app --help
python -m app <issue-id> --config config.json
python -m app <issue-id> --source linear --config config.json
python -m app run --config config.json
python -m pytest tests -q
```

Para ejecutar las pruebas de la plataforma en Docker:

```sh
docker compose run --build --rm tests
```

El uso de Docker para dependencias y tests de los repositorios gestionados se configura por separado: [guía Docker](docs/guides/docker-repositories.md).

El despliegue Kubernetes usa PostgreSQL y una sola réplica del control plane: [guía Kubernetes](docs/guides/kubernetes.md).
