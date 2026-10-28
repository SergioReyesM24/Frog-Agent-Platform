# Presentación de documentación y admisión de tareas

28/10/2026. Rediseño solicitado tras revisar la documentación y el bloque de creación deshabilitada del Kanban.

La documentación tiene cabecera, identidad de versión compacta, índice lateral con anclas y secciones de lectura. Los ejemplos se presentan en bloques de código diferenciados. El esquema parte de una vista de campos/tipos/límites derivados del esquema existente, con cambio a JSON y copia al portapapeles; se conserva la revisión completa y el hash en el pie. La página prescinde del fondo animado para facilitar lectura.

Nueva tarea pasa a una barra compacta bajo la cabecera del Kanban. Conserva su estado deshabilitado cuando falta configuración, con acceso a configuración y requisitos desplegables. El formulario conserva autenticación, admisión e idempotencia anteriores. No cambia el contrato HTTP ni se añaden Protocols.

Validación: **44 pruebas frontend PASS**, TypeScript/build Vite PASS y diff sin errores de whitespace. Chrome sobre el servidor local: documentación, campos/JSON, Kanban, claro/oscuro y viewport móvil de 390 px; sin desbordamiento horizontal del documento ni errores JavaScript. Se inspeccionaron capturas del documento, esquema y Kanban. Evidencias privadas: `docs_local/api-redesign-*.png`, `docs_local/api-redesign-tests-final.txt` y harness `docs_local/check_api_redesign.cjs`.

La revisión de navegador no crea tareas ni modifica configuración operativa. La aplicación local sigue disponible; basta recargar para usar los estáticos nuevos.
