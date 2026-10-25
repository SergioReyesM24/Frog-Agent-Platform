# Documentación

- [Roadmap del producto y seguimiento de tareas](../ROADMAP.md).

## Arquitectura

- [Estructura del proyecto y ubicación de nuevas capacidades](architecture/estructura-proyecto.md).
- [H1-01: inventario de capacidades, Protocols y consumidores](architecture/capabilities-protocols-inventory-2026-10-25.md).
- [Runtimes local, Docker y Kubernetes](architecture/agent-runner.md).
- [Piloto polyglot Node/TypeScript + Go](architecture/polyglot-pilot.md) y [comparación de entornos de ejecución](architecture/polyglot-execution-options.md).
- [Contrato y diseño de tareas nativas por API](architecture/native-tasks-api.md).
- [Estado del desacoplamiento y criterios de aceptación](architecture/estado-desacoplamiento.md).
- [Auditoría original](architecture/auditoria-arquitectura-2026-10-09.md).

## Guías

- [Crear tareas y ejecutar agentes mediante la API propia](guides/native-tasks-api.md).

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

`validation/` conserva informes de ejecución y diagnósticos históricos. Los resultados de la reorganización se documentan en la guía de estructura; los resultados anteriores permanecen fechados para distinguirlos.

- [H1-12: frontera de imports comprobada automáticamente](validation/h1-12-provider-boundaries-2026-10-25.md).
