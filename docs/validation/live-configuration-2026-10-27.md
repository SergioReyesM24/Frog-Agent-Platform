# Configuración SQL y activación sin reiniciar — 27/10/2026

El propietario elige esperar a las tareas actuales antes de aplicar una revisión. Se mantiene el proceso y el listener HTTP; no se ejecutan simultáneamente tareas con dos configuraciones. El recorrido es guardar borrador → aplicar → esperar al drenaje → activar → admitir trabajo nuevo. Las credenciales del producto permanecen cifradas en SQL; BD, clave de cifrado, identidad administrativa y listener son parámetros externos de arranque.

Se comparó recomponer tras drenar con aislar credenciales por ejecución y mantener dos revisiones simultáneas. Se eligió el drenaje por su menor superficie y porque reutiliza las composiciones actuales. No se añade un proveedor genérico ni un Protocol nuevo.

## Evidencia

- Suite Python dirigida: **299 PASS, 1 SKIP, 9 subtests PASS**. Omisión: PostgreSQL requiere `STORAGE_TEST_DATABASE_URL`; no se habilitó una BD externa para esta prueba.
- Revisión posterior de drenaje, activación, arranque y composición: **31 PASS**, incluido rechazo de activación con runtime pendiente de recuperación.
- Copia limpia exportada del commit `5844acfd94153a0f0eccfb1b88d490b5f865e40a`: **43 PASS** de activación, drenaje, configuración SQL y arranque, ejecutados desde la candidata.
- Frontend aislado desde `main` con únicamente este cambio: **24 PASS**; TypeScript y build Vite correctos. Se conservaron fuera de este cambio las modificaciones visuales concurrentes del directorio de trabajo.
- Mypy: **165 fuentes sin errores**. Ruff: mismas 18 advertencias preexistentes, ninguna nueva; no se relajaron reglas.
- Smoke con proceso real `python -m app run`: dos aplicaciones, mismo PID, un inicio del listener y ocho consultas de salud durante las transiciones, sin interrupción del listener. Configuración y credenciales sintéticas, sin llamadas a proveedores alojados.
- Navegador: estado de espera visible, recarga de `/setup` recupera la observación, navegación automática tras aplicar y ningún error JavaScript.

Los registros privados están en `docs_local/live-configuration-*.txt` y `docs_local/setup-apply-smoke-96107596`; no se distribuyen con la candidata. Repetición final del smoke tras la protección de recuperación: `docs_local/setup-apply-smoke-8ef7e558`, PID 25552, dos aplicaciones, un listener y ocho consultas de salud, PASS.

La [candidata con configuración en caliente](https://github.com/SergioReyesM24/Prueba-codex/blob/codex/frog-onboarding-alpha-1/frog-0.1.0-alpha.1-live-configuration.zip) contiene 394 archivos seleccionados y manifiesto de fuente, 2.509.263 bytes. SHA-256: `77a36f79419e3ddab0e64f05b59b0b1f3d5cbc684c3756a3ec869634e630e2ba`. Se comprobó el hash del blob descargado desde GitHub. Solo se actualiza la rama `codex/frog-onboarding-alpha-1` y su guía de descarga; `main` del repositorio de pruebas permanece intacto. No es una release ni publicación de alpha.

## Casos cubiertos

La tarea en curso conserva la clave anterior hasta terminar; la siguiente recibe la nueva. Aplicar repetidamente no duplica la composición. Nuevas admisiones reciben 503 con `Retry-After`, y editar el borrador durante la activación recibe 409, conservando la autenticación administrativa. Siguen disponibles lecturas, salud, checkpoints, comentarios de sesiones activas y cancelación.

Se cubren fallo de construcción y de lifespan, restauración de revisión/ciphertext/entorno, borrador conservado y reintento; revisión modificada fuera de la UI; apagado durante la espera; arranque sin promover borradores; peticiones antiguas antes de cerrar sus recursos; sesiones interactivas retenidas; cierre de SSE para reconexión; y rollback SQL no confirmado, que deja solo administración sin reanudar trabajo. Los errores públicos no contienen el texto potencialmente sensible de las excepciones.

Los workers terminan el trabajo actual sin disparar su señal de cancelación. Una comprobación final de la composición rechaza el cambio si aún existe runtime o acción remota sin recuperar: se reconstruye la revisión anterior para recuperar con su backend y credenciales, conservando el borrador. Tras resolver esa recuperación se puede reintentar Aplicar.

## Contrato existente ampliado

`LifecycleWorker` incorpora `drain()`. Su consumidor es el lifespan de `create_app`, que detiene admisiones y espera los bucles antes de cambiar la composición. Implementaciones concretas: `JiraPoller`, `LinearPoller`, `BitbucketPoller`, `GitHubPoller`, `GitHubPollerGroup`, `BugFollowUpWorker`, `RepositoryActions`, `AgentConversations`, `NativeTasks`, `RuntimeRecoveryWorker` y `ReviewRuntimeRecoveryWorker`.

Comparten la capacidad de detener admisiones dejando terminar el trabajo actual. El contrato existente es suficiente al ampliarlo: `stop()` conserva la cancelación de apagado y no podía representar ambos comportamientos. No se unifican APIs ni semánticas específicas de proveedores.

## Reproducción y límites

```powershell
.venv/Scripts/python.exe -m pytest tests/web tests/configuration tests/storage tests/integrations/test_polling_composition.py tests/integrations/test_manual_sources.py tests/integrations/trackers/jira/test_poller.py tests/integrations/trackers/linear/test_linear_poller.py tests/integrations/forges/bitbucket/test_bitbucket_poller.py tests/integrations/forges/github/test_github_poller.py tests/runtime/test_native_tasks_service.py tests/runtime/test_conversations.py tests/architecture -q
.venv/Scripts/python.exe -m scripts.validate_setup_activation
cd frontend
npm test
npm run build
```

El harness crea una instalación sintética; no requiere configurar Jira, Linear ni AWS. Se mantiene el despliegue de un proceso/una réplica. La solicitud de espera es local al proceso; tras una caída el borrador durable sigue pendiente y se solicita Aplicar de nuevo. Una tarea o recuperación que no termine mantiene la espera; no se fuerza su cancelación para aplicar.

Esta validación no repite Docker, Kubernetes ni PostgreSQL reales. Los harnesses Compose/Kubernetes ahora solicitan Aplicar antes de sus comprobaciones de persistencia. No se crean recursos AWS ni se publica una alpha. La aceptación local del asistente no acredita el tiempo primer ticket → PR de H5-06.
