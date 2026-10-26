# Documentación

- [Roadmap del producto y seguimiento de tareas](../ROADMAP.md).

## Arquitectura

- [Configuración de producto, autoridad de BD y secretos](architecture/product-configuration.md).

- [Estructura del proyecto y ubicación de nuevas capacidades](architecture/estructura-proyecto.md).
- [H1-01: inventario de capacidades, Protocols y consumidores](architecture/capabilities-protocols-inventory-2026-10-25.md).
- [Runtimes local, Docker y Kubernetes](architecture/agent-runner.md).
- [Piloto polyglot Node/TypeScript + Go](architecture/polyglot-pilot.md) y [comparación de entornos de ejecución](architecture/polyglot-execution-options.md).
- [Contrato y diseño de tareas nativas por API](architecture/native-tasks-api.md).
- [H3: observación durable de la demo y verificación de SHA](architecture/demo-environments.md).
- [H4: evaluación HTTP, resultados y publicación informativa](architecture/demo-evaluation.md).
- [Estado del desacoplamiento y criterios de aceptación](architecture/estado-desacoplamiento.md).
- [Auditoría original](architecture/auditoria-arquitectura-2026-10-09.md).

## Guías

- [Instalación alpha con Compose sin .env](guides/alpha-quickstart.md).
- [Administración, migración y backups de configuración](guides/product-configuration.md).
- [Protocolo del onboarding externo pendiente](guides/alpha-onboarding.md).

- [Crear tareas y ejecutar agentes mediante la API propia](guides/native-tasks-api.md).
- [Reproducir H3 con una demo local controlada](guides/demo-environments.md).
- [Evaluar y comparar revisiones de la demo](guides/demo-evaluation.md).

- [Matriz de soporte: recorridos reales, simulados y pendientes](guides/support-matrix.md).
- [Añadir un adaptador: contratos, composición y reintentos](guides/adding-an-adapter.md).
- [Docker para dependencias y tests](guides/docker-repositories.md).
- [Docker para AgentRunner y workflows completos](guides/docker-agent-runner.md).
- [Kubernetes: configuración, aislamiento y E2E](guides/kubernetes.md).
- [Adaptadores CLI](guides/adaptadores-cli.md).
- [Perfiles de tests](guides/repository-test-profiles.md).
- [Imágenes del agente por repositorio y ejemplo Go](guides/project-runner-images.md).
- [Linear](guides/linear.md).

## Validación

- [H5: configuración persistente, Compose/PostgreSQL/kind y candidata limpia](validation/h5-local-2026-10-26.md).

`validation/` conserva informes de ejecución y diagnósticos históricos. Los resultados de la reorganización se documentan en la guía de estructura; los resultados anteriores permanecen fechados para distinguirlos.

- [H1-12: frontera de imports comprobada automáticamente](validation/h1-12-provider-boundaries-2026-10-25.md).
- [H3: entorno local listo, SHA inmutable y recuperación](validation/h3-local-2026-10-26.md).
