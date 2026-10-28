# Tareas desde Kanban y documentación por revisión

28/10/2026. El propietario confirma que «crear agentes» significa lanzar tareas con los agentes ya configurados. Se reutiliza `NativeTasks.submit`, su preflight, allowlists, idempotencia, cola SQL, dispatcher y lifecycle. No se añaden Protocols ni proveedores ni se modifica el runtime admitido: la API nativa sigue requiriendo Docker.

## Resultado

- `/docs` usa el layout de la plataforma y el documento versionado `app/web/documentation/native-tasks.md`. Incluye ejemplos, autenticación, límites, estados, consulta, cancelación y reintento. El esquema JSON deriva de `NativeTaskRequest` y OpenAPI de las rutas instaladas; OpenAPI solo se exporta con admisión nativa habilitada.
- La página muestra versión de contrato, revisión Git/exportada y hash de documento/esquema. El checkout señala modificaciones locales. Sin metadatos se declara una revisión desconocida. El exportador añade `app/build-info.json`, incluido bajo `app/` para conservar el SHA en imágenes creadas desde la candidata sin `.git`. Cada copia conserva el documento de su fuente, sin servidor externo ni un catálogo central de versiones.
- El Kanban conecta con el token nativo, consulta aliases autorizados y admite título/instrucciones/repositorio/workflow. Conserva la clave al reintentar sin cambiar el body. Tras aceptación actualiza el tablero; los enlaces al detalle conservan la autenticación durante la navegación dentro de la página, incluidos logs y cancelación.
- El token se conserva únicamente en memoria; se descarta al recargar. No se introduce en URL, cookies o localStorage. Tras recargar una respuesta incierta se revisan las tarjetas antes de crear otra tarea. El token administrativo no concede acceso nativo.
- `GET /api/tasks/options` y `GET /api/tasks` exigen bearer nativo. La lista SQL filtra scope/repositorios y limita por separado a 100 actuales/100 recientes, devolviendo solo campos de tarjeta. No expone specs, errores internos, runtime metadata ni credenciales. Las listas públicas previas siguen omitiendo estas ejecuciones.

Se comparó documentación externa con selector de versiones frente a documentación embebida; se eligió la segunda por su correspondencia directa con cada copia y menor mantenimiento. El renderizador Markdown seguro existente se comparte con informes de repositorio para evitar duplicarlo.

## Validación

- **161 tests Python PASS, 4 subtests PASS**: `tests/web`, servicio nativo y arquitectura. Incluyen autenticación de las dos consultas, schema/OpenAPI, persistencia de tarjetas, aislamiento de scope/repositorio, paso activo→terminal y ausencia de campos internos.
- **43 tests frontend PASS** en nueve archivos: creación, retry con misma clave, autenticación de tarjetas y detalle sin recargar, API no configurada, documentación y regresiones de setup/selectores/informes.
- TypeScript y build Vite PASS. Mypy: 166 fuentes sin errores. Ruff de módulos nuevos/modificados de API/servicio/router PASS.
- Chrome real, HTTP local y API sintética: documentación visible, formulario enviado, tarjeta en Kanban y cero errores JavaScript. Capturas claras y oscura en `docs_local/native-{docs,task-form,task-board}-*.png`. Se inspeccionó el formulario y se ajustaron estilos de campos y botones. No se lanzó un agente/modelo ni contenedor real en este smoke.

Los registros privados de suite están en `docs_local/native-kanban-{python,frontend-final,mypy}.txt`. No se ejecutan operaciones AWS, no se publica una alpha ni se crean releases.

## Copia distribuida

Fuente `a2a44194aff0250150be7c5a111c5f3a1f374f35`. Exportación limpia de 408 archivos: se verificó cada hash del manifiesto y se consultó `/api/documentation/native-tasks` desde la copia sin `.git`, confirmando que devuelve esa revisión con `source=export`. La documentación incluida y su esquema están disponibles sin configurar credenciales.

[ZIP de prueba en la rama codex/frog-onboarding-alpha-1](https://github.com/SergioReyesM24/Prueba-codex/blob/codex/frog-onboarding-alpha-1/frog-0.1.0-alpha.1-native-kanban-docs-2026-10-28.zip), 2.538.346 bytes. SHA-256 `b3a9a165aa81a774027a3e8398487240f4136db27a3b389349d6ad4218f85a8d`, verificado contra el blob recuperado de GitHub. Se actualiza la guía de descarga de la rama; `main` del repositorio de pruebas no cambia.
