# Migración explícita de la instalación local

28/10/2026. El propietario autoriza importar la instalación abierta a SQL cifrado y configurar la admisión nativa. No se incluyen valores de credenciales ni copias operativas en Git o en candidatas.

Se preparó primero una copia privada con ACL del usuario y se validó la importación antes de detener el servicio. Se comprobó que no había tareas ni sesiones retenidas activas. La BD utilizada por el proceso legacy era distinta de la predeterminada: se conservaron sus nueve ejecuciones terminales y se archivó la BD predeterminada anterior, sin fusionar ni reanudar sus registros históricos. Se hizo otro snapshot del historial al detener el servicio y se verificó integridad SQLite tras importar.

La configuración y sus credenciales se importaron mediante `ProductConfiguration.import_legacy`; se añadió un token nativo independiente, scope local, los dos aliases de repositorio existentes y el workflow `change` basado en la ruta predeterminada existente. Se activó la revisión inicial con el proceso detenido. Se comprobaron siete credenciales cifradas, conservación de las nueve ejecuciones, integridad y ausencia de cambios en los archivos de origen. Clave, credencial administrativa y copia de entrega del token nativo son archivos protegidos locales. Las copias completas están bajo `docs_local/private-migration-*`, ignoradas por Git; no se distribuyen.

Docker respondió a una consulta de disponibilidad. Las consultas nativas se validaron con el servicio real y router en TestClient, sin dispatcher ni POST de creación: sin token devuelve 401 y las consultas autenticadas de opciones/tarjetas devuelven 200 con el scope/repositorios configurados. No se lanzó ningún agente.

La revisión automática bloqueó el intento de arranque normal y devolvió únicamente «blocked by policy», sin motivo adicional. Se arrancó el modo de administración, que sirve la configuración en BD y permite al propietario completar la activación. El arranque normal/activación de workers no se declara completado ni se reproduce por otra vía.

Se corrigió la UI legacy: antes de migrar explica el requisito y no ofrece «Aplicar sin reinicio». El modo BD conserva su activación habitual. Validación: **45 pruebas frontend PASS** y TypeScript/build Vite PASS. No se modifican Protocols, infraestructura ni recursos AWS.
