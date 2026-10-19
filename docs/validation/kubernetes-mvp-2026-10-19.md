# Kubernetes MVP — validación del 19 de octubre de 2026

Base: main, HEAD ac1cdbd24726. Los cambios previos del dashboard encontrados al comenzar se conservaron. La implementación queda en el working tree, sin mezclar esos cambios en commits.

## 1. Arquitectura final

- Tareas: AgentExecutionSpec → AgentRunner/TaskRuntimeBackend → local, Docker o Kubernetes Job → eventos stdout → control plane/RunStore → reporting y PR por las fronteras existentes.
- Reviews: ReviewSnapshot → ReviewExecutionSpec → ReviewExecutionService/RemoteReviewRunner → Docker o Kubernetes → ReviewWorkerResult/ReviewSubmission → revalidación/publicación desde la forge en el control plane.
- No se fusionan los specs ni se crea GenericExecutionSpec. ExecutionBackend sigue representando una invocación CLI.
- Bootstrap HTTP existente, con token efímero, hash durable y ejecución asociada. Los nombres históricos Docker*Context/Docker*Request y la clave JSON docker se conservan como compatibilidad del sobre portable.
- Kubernetes usa Jobs batch/v1 por API Python, con identidad determinista por workload/execution_id/attempt y runtime_id namespace/job-name. Find adopta sin renovar bootstrap ni crear un segundo Job.
- Replay/deduplicación existentes, cleanup tras importación durable, detach al apagar servidor, cancelación explícita y recuperación de terminales/offline/ausentes. OOMKilled conserva su diagnóstico incluso cuando el Job ya tiene BackoffLimitExceeded.
- SecretKeyRef para credenciales mínimas de Git/agentes. Sin DB/tracker/kubeconfig/ServiceAccount token en runners; reviews sin credenciales de publicación. El control plane no necesita leer Secrets del namespace de runners.
- Una réplica, Recreate, PostgreSQL con el RunStore existente. Límite de Jobs por namespace dentro del proceso; sin coordinación distribuida.

## 2. Archivos principales

- app/runtime/kubernetes_jobs.py: SDK/API, manifest de Job, admisión, status, logs, cancelación y cleanup.
- app/runtime/kubernetes_runner.py: backend de tareas.
- app/runtime/task_input.py: preparación y credenciales del bootstrap remoto, compartidas con Docker.
- app/reviews/kubernetes.py, remote.py, settings.py y task_runtime.py: runtime Kubernetes, lifecycle remoto y contrato de review.
- app/reviews/docker.py: transporte Docker de reviews consumiendo el lifecycle compartido.
- app/review_runner.py, app/reviews/runtime.py: diff neutral de publicación devuelto por el worker.
- app/integrations/forges/github/processor.py y bitbucket/review.py: sin prepare/remove/git diff locales en reviews remotas.
- app/__main__.py, app/runtime/agent_runner.py, recovery.py, app/reviews/recovery.py, app/storage/{persistence,recovery}.py: composición y recovery para ambos proveedores.
- Dockerfile.control-plane, requirements-control-plane.txt, requirements.txt, requirements-docker.lock y .dockerignore.
- deploy/kubernetes/: namespaces, Deployment, ClusterIP, RBAC, NetworkPolicy y fragmento de configuración.
- docs/architecture/agent-runner.md y docs/guides/{docker-agent-runner,kubernetes}.md.
- tests/runtime/test_kubernetes_runtime.py, test_kubernetes_integration.py, kubernetes_bootstrap_server.py y test_remote_review_workspaces.py.

## 3. Protocols

**Nuevo: ReviewRuntimeBackend**, en app/reviews/task_runtime.py.

Consumidor: RemoteReviewRunner. Implementaciones reales: DockerReviewRuntime y KubernetesReviewRuntime. Comparten launch/find/status/observe/cancel/cleanup sobre un intento remoto de review. El consumidor no conoce Docker ni Kubernetes. El protocolo es pequeño, sin SDKs ni publicación de forge.

Se valoró mantener dos runners concretos completos frente a extraer solo su lifecycle. Se eligió el lifecycle porque persistencia, validación y recovery eran las mismas reglas y duplicarlas generaría dos autoridades. TaskRuntimeBackend no representa su entrada/ciclo de negocio; los protocolos de fuente/publicación tampoco representan ejecución. No se crea un protocolo de tareas+reviews.

**Reutilizado sin modificar su interfaz: TaskRuntimeBackend**, consumido por la supervisión/recovery de tareas y ahora implementado también por KubernetesAgentRunner.

## 4. Tests ejecutados

| Comprobación | Resultado |
| --- | --- |
| Suite base completa (archivo opt-in Kubernetes ejecutado aparte), checkpoint de implementación | 747 passed, 12 skipped, 207 subtests passed; 1 fallo preexistente de frontend; 678,28 s |
| Suite focalizada runtime/forges/polling/storage/configuration | 241 passed, 13 skipped, 36 subtests passed; 94,02 s |
| Última selección de unitarios/regresión tras la revisión final | 50 passed, 8 subtests passed; 6,68 s |
| Integraciones Docker reales, tareas/reviews/restarts/efectos idempotentes | 8 passed; 118,67 s |
| Review Docker real repetida tras cambios finales del canal | 1 passed; 6,72 s |
| Kubernetes real con las imágenes reconstruidas | 4 passed; 109,18 s |
| Build Dockerfile.runner y Dockerfile.control-plane | Correctos |
| Ruff sobre módulos extraídos/nuevos y tests Kubernetes | Sin errores |
| git diff --check | Sin errores; avisos de conversión LF/CRLF |
| Mypy app --follow-imports=silent | No verde: 30 errores; baseline limpio de HEAD: 31 |

La suite completa falla en tests/web/test_frontend.py::FrontendTest::test_active_workflow_events_are_visible_without_captured_text: la proyección incluye role=None y el esperado no. Se reprodujo sobre un archivo de main extraído con git archive en una carpeta temporal, ejecutando desde esa copia. No se modificó el dashboard para ocultar el fallo.

Mypy conserva errores anteriores en composición/modelos/configuración; dos diagnósticos del antiguo módulo de review desaparecen con la extracción. Añade un diagnóstico de dependencia sin tipos en kubernetes.utils.quantity. Se instaló kubernetes-stubs==22.6.0.post1 en la venv para esta comprobación, pero no proporciona ese módulo. No se silenciaron imports, errores ni reglas de tipos.

También se corrigió un \\n literal ya presente al final de test_review_runtime.py que impedía recoger sus tests. Las otras adaptaciones de tests actualizan el punto de patch del validador HTTPS trasladado y la inicialización explícita del servicio de review.

Los resultados son ejecuciones distintas y se solapan; no deben sumarse.

## 5. E2E Kubernetes realmente ejecutados

Entorno: Windows/Python 3.12, Docker Desktop Linux, kind 0.30.0, Kubernetes 1.34.0 y PostgreSQL 16 Alpine.

1. Tarea Linear-like: Job real, bootstrap HTTP, Git real, agente sintético, preparación Python y prueba que verifica el archivo producido, eventos durables, commit/push, callback de reporting y PR neutral sintética. El listener cae con Job vivo antes de confirmar runtime_id; recovery adopta la misma identidad. PR guardada y segundo ensure sin segunda publicación.
2. Mismo recorrido, con Job terminado mientras el control plane está caído; importa logs/resultado al volver.
3. ReviewSnapshot: Job real, worker real, checkout exacto, reviewer sintético de solo lectura, submission estructurada y diff reconstruido. Cleanup.
4. Deployment de la imagen de control plane sobre PostgreSQL: arranca sin codex/claude/node, aplica RBAC/Service reales, verifica permisos efectivos de Jobs/logs y denegación de lectura de Secrets, valida NetworkPolicy con dry-run y conserva historial tras reemplazar el Pod. Acceso por port-forward a ClusterIP.

Los primeros tres usan listeners HTTP/Git temporales en el host, accesibles mediante ClusterIP/Endpoints, con PostgreSQL dentro del cluster y port-forward para el driver. La URL Git del fixture es git://; solo el fixture de reviews omite su validación HTTPS. Producción conserva esa validación.

Se verificó por API que no quedaban Jobs ni Pods con frog.dev/managed=runner al terminar. Se retiró el cluster temporal tras la validación.

## 6. Solo fakes/mocks o validación parcial

- OOMKilled, deadline, ausencia de Job, cancelación, fallos de logs/API, respuesta perdida y carrera de admisión: fakes del SDK, con persistencia real en los tests que comprueban estado durable.
- Reporting y publicación PR del E2E Kubernetes: proveedor sintético en la frontera del control plane; Git/push, Jobs, workers, bootstrap, eventos, tests y PostgreSQL son reales.
- APIs GitHub/Linear de las regresiones Docker: servidores HTTP sintéticos; no cuentas reales.
- Publicación/revalidación Bitbucket y GitHub y prohibición de checkout local: regresiones de sus adaptadores y tests específicos con mocks; sin servidor Bitbucket/GitHub real.
- NetworkPolicy: esquema validado, sin acreditar aislamiento efectivo. kindnet por defecto no la aplica.

## 7. Riesgos y pendientes

- Golden E2E con Codex/Azure + Linear/GitHub reales, credenciales Git mínimas reales y publicación efectiva.
- Validar NetworkPolicy con el CNI de destino, CIDRs de Pods/Services/nodos, DNS y endpoints privados. La base permite HTTPS público, sin allowlist por dominio.
- Retener logs de Pods hasta importación durable. La lectura por snapshots consume memoria proporcional al log; rotación/pérdida de logs puede impedir recovery y requerir intervención. Sin HTTP/ACK ni object storage.
- Un Pod debe descargar el bootstrap dentro de los 15 minutos de vida del token.
- El ejemplo de configuración es un fragmento: hay que fusionarlo con proveedores/repositorios/workflows y provisionar Secrets/registry/PostgreSQL.
- Los fallos de frontend y tipos descritos no están resueltos por este hito.

## 8. Siguiente hito de multi-réplica/claims

Faltan claims transaccionales por ejecución/publicación con owner y fencing; leases, renovación y recuperación tras expiración; admisión/polling coordinados; protección frente a dos supervisores/publicadores; shutdown/ownership y pruebas de partición/split-brain. El límite local y los ensure actuales no sustituyen esos mecanismos. No aumentar replicas.

## 9. Agentes y Git en el control plane

Con ambos backends en Kubernetes no se ejecutan agentes CLI en el control plane para tareas/reviews, y ninguna review remota prepara checkout/worktree ni ejecuta Git diff allí.

Para asegurar ese límite se deshabilitan las acciones autónomas de repositorio del dashboard cuando el backend de tareas es Kubernetes, y las correcciones independientes de comentarios Bitbucket cuando el backend de review es Kubernetes (Docker conserva su comportamiento previo): esas funciones todavía dependen de ejecución local. Local review sigue funcionando. Las tareas con remoto resuelven el SHA con git check-ref-format/ls-remote, sin clone/worktree en el control plane. Git permanece para esa resolución y operaciones de configuración, no para ejecutar reviews remotas.

## 10. Diff

git diff --check: correcto. Cambios anteriores del dashboard conservados. No se han publicado imágenes, aplicado un despliegue a producción, creado PRs ni realizado commits.

La política automática bloqueó la retirada de la copia temporal de auditoría de main (sin motivo más concreto). Permanece en C:/Users/Sergi/AppData/Local/Temp/frog-main-audit-4i6wpsn1. El cluster temporal sí fue eliminado.
