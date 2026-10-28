# Kanban con sesión de Frog, sin token nativo en la interfaz

28/10/2026. Cambio solicitado por el propietario: las llamadas internas del Kanban reutilizan la sesión existente de Frog. Se eliminan el campo de token, el botón de conectar cliente, el estado de token en React y las cabeceras Authorization del navegador. Al caducar o faltar la sesión, se ofrece el acceso habitual con retorno al Kanban. El retorno solo admite rutas locales enumeradas, evitando redirecciones externas.

La autorización web concreta de la API nativa admite la cookie HttpOnly existente únicamente en una instalación administrada. Reutiliza su validación de firma, expiración e identidad y exige mismo origen para escrituras. La autorización por ejecución conserva los checks de scope/repositorio del servicio; también se aplican a detalle, logs y cancelación. Los scripts externos siguen autenticando mediante bearer nativo. Un bearer incorrecto nunca cae a una cookie válida y el bearer administrativo no se acepta como nativo. No se introduce un bypass por IP local ni acceso anónimo.

Se reutiliza la sesión administrativa porque es la identidad autenticada existente y ya controla las conexiones y allowlists de esta instalación de un scope. No se introduce otra cookie, un proxy con tokens ni un sistema de roles. No se añaden o modifican Protocols. OpenAPI y guías describen ambos accesos y sus restricciones.

Validación:

- **149 pruebas web/arquitectura PASS, 4 subtests PASS**. Incluyen creación, opciones, tarjetas, consulta de tarea, detalle, logs, cancelación y retry con sesión; denegación por origen ajeno/ausente; expiración, cookie inválida y logout; bearer incorrecto con cookie válida; y repositorio/ejecución fuera del permiso.
- **46 pruebas frontend PASS**, TypeScript/build PASS, mypy 166 fuentes sin errores y Ruff de los módulos de autorización/documentación PASS.
- Chrome y servidor HTTP sintético: acceso existente → retorno al Kanban → admisión sintética → tarjeta → recarga conservando sesión. Sin formulario de token, sin Authorization en solicitudes nativas del navegador y sin errores JavaScript. Ningún agente/modelo real ejecutado.

Evidencias privadas: `docs_local/native-session-{web,frontend,mypy}.txt`, `docs_local/check_native_session.cjs` y captura `docs_local/native-session-form.png`.

El intento de arranque normal del servicio local fue rechazado por la revisión automática con «blocked by policy», sin más motivo. No se declara aplicado el nuevo backend a un proceso de workers existente; el modo de administración puede servirlo para que el propietario complete la activación. No se crean recursos AWS ni releases.
