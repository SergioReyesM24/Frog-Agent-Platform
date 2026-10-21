# Validación de conversaciones de agentes — 20 de octubre de 2026

Este informe conserva los resultados de la implementación funcional inicial. La excepción posterior de checkpoint en stdout fue resuelta: consulta el [informe de cierre actualizado](agent-conversations-hardening-closeout.md) para el transporte HTTP, sus pruebas y sus límites vigentes.

Implementación y arquitectura: [guía de conversaciones](../guides/agent-conversations.md).

## Informe funcional

1. **Arquitectura final.** Conversación durable → varias task executions → un contenedor/Job nuevo por turno. Se reutilizan bootstrap, eventos, supervisor, recovery, Git y publicación existentes.
2. **Persistencia.** Cuatro tablas nuevas: `agent_conversations`, `agent_conversation_turns`, `agent_conversation_messages` y `agent_session_checkpoints`. Creación aditiva al abrir RunStore; SQLite y PostgreSQL. No hay almacenamiento externo.
3. **Relaciones.** Cada ejecución pertenece a una conversación. Runtime ID y metadata técnica siguen en la ejecución. La sesión no representa un Pod, contenedor, terminal ni checkout.
4. **Identidad Codex.** `thread.started.thread_id` identifica el thread. El ID se comprueba separadamente del payload de checkpoint.
5. **Estado mínimo Codex.** Demostrado con Codex CLI 0.162.1 real contra Azure: basta el rollout JSONL de ese thread. El contenedor B empieza con home vacío y reconstruye los índices. [Evidencia del experimento](codex-cold-resume-probe.json).
6. **Claude.** Su ejecución normal y terminal local histórica se conservan. Cold resume remoto no implementado; se declara no disponible. Falta demostrar y capturar/restaurar el estado mínimo de su CLI fijado. No se afirma soporte remoto basándose solo en un UUID.
7. **Git.** URL/repositorio + rama + commit inicial esperado. Integración con el contrato Git v2 presente en el árbol: base de comparación estable, `start_commit_sha` y `expected_remote_head_sha` fijados al último commit publicado. No se guarda workspace. Las protecciones de regresión se consultan de nuevo al crear el turno.
8. **Checkpoint.** Gzip opaco, versión/formato, tamaños original/comprimido, checksum y límite configurable. Solo rollout, sin auth/config/caches/DBs del proveedor. Se valida antes de restaurar; se confirma en RunStore antes de cerrar la ejecución y antes de cleanup. El fallo de persistencia conserva el runtime para recovery. Se conservan checkpoints históricos; su purga automática queda pendiente.
9. **API.** Listado/get de sesiones, POST de mensajes y SSE. El POST crea una ejecución nueva o devuelve 409. El detalle de ejecución incorpora `agent_session_id`.
10. **UI.** Vista integrada en `/runs?session_id=...`, mensajes separados, actividad de herramientas/comandos/cambios, estados/pruebas, composer y enlaces al detalle técnico. Acción **Continue conversation** desde ejecuciones remotas.
11. **Streaming.** SSE con snapshots durables y heartbeat; POST en sentido navegador→servidor. GET inicial y al reconectar; no depende del historial en memoria. La consola es de lectura.
12. **Concurrencia.** Compare-and-set en DB sobre ejecución activa y revisión de sesión esperada. Mensaje, claim y ejecución se confirman juntos. Dos conexiones SQLite competidoras dejan un único turno. No hay cola general.
13. **PR existente.** La nueva ejecución hereda identidad/URL y trabaja en la misma rama. El push actualiza esa PR; no se crean PRs por mensaje. Se reutiliza el publisher idempotente existente y no se repiten las transiciones/comentarios iniciales del tracker.
14. **Docker real.** El POC elimina A antes de crear B y verifica contexto por nonce. El E2E de producto ejecuta tres turnos Codex/Azure, tres containers distintos y eliminados, una conversación, un thread y una PR. Git real; forge HTTP local de prueba.
15. **Kubernetes real.** Kind aislado, Jobs reales, PostgreSQL real, Codex/Azure real, rama compartida y eliminación de Jobs/Pods. No se usó el cluster EKS configurado por el usuario.
16. **Restart/recovery.** Casos con Job activo y terminado offline. El test reforzado inicia un nuevo proceso HTTP con `RuntimeRecoveryWorker` y `AgentConversations` reales; la recuperación debe importar el resultado sin que el proceso padre supervise/finalice el turno. No equivale a un rollout completo de la imagen productiva con trackers reales.
17. **Pruebas.** Ver tabla y comandos inferiores. La suite general final dio 797 passed, 20 skipped y 207 subtests, sin errores ni fallos (685,21 s). Los E2E opt-in se ejecutaron además por separado. El XML conserva 817 casos de prueba y contabiliza los 207 subtests en su total de 1024.
18. **Simulaciones.** Docker/Kubernetes, Git, PostgreSQL y Codex/Azure son reales en las nuevas integraciones. Las APIs de forge/tracker son fixtures o mocks; no se publicó una PR ni se modificó un ticket real. La UI usa mocks de fetch/EventSource en sus tests. Los fallos de DB y la carrera de claims se prueban localmente.
19. **Legacy.** Se conserva `WorkspaceRetention`/`ResumeBackendRegistry` y el lanzamiento de terminales para local. No se invocan en el camino remoto. No se migran artificialmente ejecuciones antiguas transitorias a sesiones reanudables.
20. **Exclusiones confirmadas.** La funcionalidad no usa `pods/exec`, `kubectl exec`, shell/terminal remota, Pod persistente, PVC, checkout persistente del control plane, S3 ni dependencia AWS. El navegador no recibe runtime tokens ni credenciales de proveedores. Los cambios de infraestructura ajenos ya presentes en el árbol no forman parte de esta funcionalidad.
21. **Riesgos.** Compatibilidad del formato interno del CLI al actualizarlo; tamaño/retención de checkpoints; protección de transcripts/backups. Una muerte abrupta del runtime antes del ACK puede perder el checkpoint que aún solo vive en su filesystem efímero; una caída del control plane no lo pierde mientras el runtime siga vivo y reintentando. Cambios no publicables por la política Git actual no se guardan como workspace y no habilitan resume sobre un estado Git incompleto.
22. **Varias réplicas.** Faltan ownership/fencing, leases, coordinación de supervisores/publicadores/admisión/polling y pruebas split-brain. El claim transaccional de sesión no sustituye esas garantías. Se mantiene una réplica.
23. **Diff y entrega.** `git diff --check` ejecutado. Sin commit ni push del repositorio del proyecto. Se preservaron cambios anteriores/concurrentes. Los commits/push de las pruebas van únicamente a remotos temporales de fixture.

## Protocols

No se añade un Protocol nuevo ni `SessionCheckpointStore`. Se amplía `TaskRuntimeBackend.launch` para aceptar el `DockerRunnerContext` portable además del contexto local. Consumidores: supervisor de task executions, servicio de conversaciones y recovery. Implementaciones reales: `DockerAgentRunner` y `KubernetesAgentRunner`. Comparten lifecycle de una ejecución completa; no se generalizan reviews ni APIs de proveedor. El contexto local original no permitía reconstruir un turno desde metadata portable sin fabricar rutas del host.

## Ejecuciones de validación

| Comprobación | Resultado |
| --- | --- |
| POC Codex, dos contenedores limpios | PASS; nonce recuperado, UUID igual y contenedor A eliminado antes de B |
| Codex/Azure, tres turnos de producto Docker | 1 passed; repetido tras la integración con Git v2 |
| Docker normal, restart/adopción/reporting/review existentes | 8 passed en 169,84 s |
| Kubernetes Codex + PostgreSQL, dos casos de recovery iniciales | 2 passed en 265,31 s |
| Kubernetes normal/review y conversaciones | 5 passed, 1 skipped; smoke de imagen productiva no habilitado |
| Recovery automático en nuevo proceso, Job activo y terminado offline | Ambos PASS; evidencias JSON por caso. Caso activo repetido aisladamente: 1 passed en 103,19 s |
| Suite completa inicial | 767 passed, 17 skipped, 207 subtests en 864,21 s |
| Suite completa final | 797 passed, 20 skipped, 207 subtests; 685,21 s. Informe XML en `agent-conversations-suite.xml` |
| Integraciones completas adicionales | 232 passed, 50 subtests |
| Agentes/workflows/runtimes afectados | 191 passed, 85 subtests; revalidaciones adicionales tras Git v2 |
| Frontend Vitest | 5 passed; revisión visual del build real en escritorio y móvil con sesión de fixture |
| Build TypeScript/Vite | PASS; un intento intermedio tuvo un error temporal de escritura de tsbuildinfo y el siguiente pasó |
| Mypy, cuatro módulos nuevos de producción | PASS |
| Mypy global | Detectó problemas de tipos previos/fuera de esta funcionalidad; no se relajó su configuración |
| Ruff imports/símbolos en archivos nuevos | PASS |
| `git diff --check` | PASS; avisos de normalización LF/CRLF en archivos existentes |

Durante la segunda suite hubo seis fallos mientras otros trabajos modificaban contratos Git y acciones de repositorio. Los frentes afectados se revalidaron (14 passed), y la tercera suite completa terminó sin fallos. Un intento de recovery Kubernetes sufrió agotamiento de sockets de Windows al abrir PostgreSQL durante validaciones concurrentes; la repetición aislada pasó. No se relajaron validaciones.

Los E2E verifican cleanup de sus contenedores, Jobs y Pods. Al cerrar la validación Docker Desktop ya no estaba disponible: no se pudo volver a consultar ni eliminar el cluster kind temporal `frog-conversations`. Su eliminación queda pendiente cuando Docker esté activo. El contexto Kubernetes por defecto continúa siendo el EKS del usuario; no se ejecutaron estas pruebas contra él.

## Reproducción

```powershell
# Credencial ya presente en el entorno del proceso; no escribirla en argumentos.
python scripts/probe_codex_cold_resume.py --image frog-agent-runner:conversations

docker build -f Dockerfile.runner -t frog-agent-runner:conversations .
$env:FROG_CODEX_CONVERSATION_IMAGE = 'frog-agent-runner:conversations'
.venv/Scripts/python.exe -m pytest -q tests/runtime/test_conversation_docker_integration.py

# Usar exclusivamente el kubeconfig del cluster de pruebas.
$env:KUBECONFIG = 'RUTA_KUBECONFIG_KIND'
$env:FROG_CODEX_KUBERNETES_E2E = '1'
$env:FROG_KUBERNETES_IMAGE = 'frog-agent-runner:conversations'
$env:FROG_KUBERNETES_HOST_IP = 'IP_HOST_ALCANZABLE_DESDE_PODS'
.venv/Scripts/python.exe -m pytest -q tests/runtime/test_conversation_kubernetes_integration.py

.venv/Scripts/python.exe -m pytest -q tests/runtime/test_conversations.py
Set-Location frontend
npm test
npm run build
```

La prueba de proveedor está acotada a la versión fijada: no demuestra portabilidad de cualquier versión futura de Codex ni de toda su configuración local. La [documentación oficial](https://learn.chatgpt.com/docs/non-interactive-mode) confirma la operación de resume no interactivo; el conjunto mínimo de archivos de este MVP se establece experimentalmente.
