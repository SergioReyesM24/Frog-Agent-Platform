# API nativa: validación local del control plane y Docker

Fecha: 23/10/2026. Base funcional: `ca7727e`, más las correcciones y pruebas incluidas en este informe. H8-02/03/04/05 están implementados. Esta evidencia completa el recorrido local de H8-06; la acreditación con Codex/proveedor real se completó después, en el [golden real del mismo día](native-api-real-codex-2026-10-23.md). Se conserva el alcance sintético de este ensayo.

## Alcance probado

`POST /api/tasks` autenticado → admisión SQLite atómica → dispatcher del lifespan → contenedor Docker real → agente CLI sintético → pruebas del repositorio → commit/push al remoto Git local → resultado durable → limpieza del contenedor.

El ensayo no configura Jira ni Linear. El remoto es un Git daemon temporal y el servidor es Uvicorn con HTTP real, accesible desde el contenedor. El agente sintético escribe un archivo determinista; las pruebas lo comprueban y se valida el contenido publicado en la rama persistida. El workflow del ensayo no requiere PR y no se contacta una forge ni un proveedor de modelo. Esto acredita Docker real con agente sintético, sin extrapolarlo a Codex/Claude reales ni a publicación de PR real.

## Resultados

| Comprobación | Evidencia |
|---|---|
| E2E HTTP/Docker sin trackers | `tests/runtime/test_native_docker_integration.py`: **1 passed, 12,59 s** en la imagen final |
| Repetición del POST | Mismos task/execution/attempt; exactamente un `docker create` |
| Trabajo y resultado | Paso de agente, tests PASS, push real al remoto local, estado SUCCESS, historial y contenedor limpiado |
| Regresión Python completa iniciada tras H8-04 | **951 passed, 48 skipped, 211 subtests**, 604,74 s |
| Revisión final de servicio/persistencia/acceso/registro | **71 passed**, con advertencia Starlette elevada a error |
| Tipos globales | Mypy PASS, 153 archivos |
| Lint global | 19 avisos previos: 13 TRY004 y 6 BLE001; no se añaden avisos |
| Revisión del diff | `git diff --check` PASS; sin Protocol nuevo |

La revisión dirigida adicional cubre autenticación antes del body, payload inválido, allowlists, conflictos de clave, admisión concurrente y rollback, historial de intentos, repetición de una petición antigua después de retries, cancelación en cola/durante ejecución y las carreras antes/después de crear el contenedor. También reconstruye el servicio sobre la admisión persistida, comprueba recuperación de RUNNING sin relanzarlo, fallo de lanzamiento y reintento de observación/lectura de cola.

Se corrigió un error transitorio de lectura de cola que podía terminar el dispatcher. La prueba de regresión verifica su recuperación. La revisión de acceso también cerró el POST heredado de mensajes para conversaciones nativas: podía crear continuaciones fuera del contrato idempotente de retries. Las lecturas y SSE asociados siguen autenticados; las conversaciones de trackers conservan su comportamiento.

## Imagen y repetición

- Docker Engine: `29.1.2`.
- Imagen construida desde el código actual: `frog-agent-runner:native-20261023`.
- Image ID final: `sha256:6b9d0daa639526b85d6dedca68a8722ae0a5bcfc057ff30dd7bced07cb0f5375`.
- Bundle de fuentes de la imagen y workspace: `753446c4657a3642eb82a3358eb024ccd5796c39798dae7d92e0ed44b5be2dcc`.

Para reproducir el bundle, recoge todos los archivos regulares de `app/`, `workflows/`, `prompts/` y `config.example.json`, excluye rutas con `__pycache__` y ordena sus objetos `Path`. Por cada archivo, concatena en SHA-256: longitud de su ruta relativa POSIX codificada UTF-8 (entero big-endian de 8 bytes), esos bytes de ruta, longitud del contenido (igual formato) y bytes del contenido. El hash no cubre Dockerfile ni dependencias; el Image ID identifica la imagen completa.

```powershell
docker build -f Dockerfile.runner -t frog-agent-runner:native-20261023 .
$env:FROG_NATIVE_AGENT_RUNNER_IMAGE = 'frog-agent-runner:native-20261023'
.venv/Scripts/python.exe -m pytest tests/runtime/test_native_docker_integration.py -q -W error::starlette.exceptions.StarletteDeprecationWarning
.venv/Scripts/python.exe -m pytest tests/runtime/test_native_tasks_service.py tests/storage/test_native_tasks.py tests/web/test_native_task_api.py tests/configuration/test_run_registry.py -q -W error::starlette.exceptions.StarletteDeprecationWarning
.venv/Scripts/python.exe -m mypy app --follow-imports=silent
.venv/Scripts/python.exe -m ruff check app tests --output-format=json
```

La variable de imagen hace opt-in al E2E. El test solo usa recursos propios de su fixture. En Windows usa una reescritura Git del proceso de prueba para que el host resuelva loopback y el contenedor conserve `host.docker.internal`; no cambia la configuración Git global ni las URLs de producción.

Los logs locales quedan en `docs_local/pytest-native-docker-2026-10-23.txt`, `pytest-native-final-targeted-2026-10-23.txt`, `mypy-native-2026-10-23.txt` y `ruff-native-full-2026-10-23.json`. La regresión completa está en `docs_local/pytest-native-full-2026-10-23.txt`. Su colección empezó tras H8-04, antes de las últimas pruebas/correcciones nativas; las 71 pruebas dirigidas finales, mypy y el E2E con la imagen final cubren estas últimas. Los 48 skips incluyen el E2E nativo opt-in, ejecutado además por separado con resultado PASS, y los requisitos externos/POSIX ya documentados.

## Límites pendientes

El golden con CLI/proveedor real y PR estaba pendiente al realizar este ensayo local; se completó después y está enlazado al inicio de este informe. Los goldens históricos de Linear/GitHub con Codex se conservan en la matriz y no se presentan como prueba de esta nueva entrada. PostgreSQL, Kubernetes, multi-réplica y ticketing completo no quedan acreditados por este ensayo. H0-06 mantiene los 19 avisos de lint auditados.
