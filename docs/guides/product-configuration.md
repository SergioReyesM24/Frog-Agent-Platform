# Configuración persistente y administración

La instalación nueva usa SQLite y guarda configuración y credenciales cifradas en la BD. No necesita `.env` ni `config.json`. El asistente `/setup` conserva nombres/presencia de credenciales; nunca devuelve su valor. Cambiar otros campos las conserva. Para sustituirlas o eliminarlas se usa el panel de credenciales. El JSON avanzado solo admite referencias, no secretos en claro.

## Arranque y activación

Arranca con `python -m app run`. Si falta una revisión activa, se muestra el asistente, aunque exista un borrador guardado. Guardar persiste una revisión pendiente; pulsa **Empezar** la primera vez o **Aplicar cambios** posteriormente. La aplicación pausa la entrada de trabajo nuevo y espera a que terminen las tareas y sesiones actuales con su configuración anterior. La web y la API siguen disponibles. Después activa la revisión y usa los ajustes nuevos para el trabajo posterior, sin reiniciar el proceso ni el listener. `setup` se conserva como acceso explícito de administración y permite empezar desde la misma UI.

Durante la espera puedes consultar estado y cancelar tareas. Los runners siguen entregando checkpoints y resultados. Las nuevas admisiones devuelven temporalmente 503 con Retry-After; reintenta con la misma clave idempotente. Las escrituras de configuración devuelven 409 mientras hay una activación en curso. La UI muestra espera/activación/fallo y sigue observando aunque se superen 60 segundos. Si una tarea queda atascada, revisa su estado y decide si cancelarla; Aplicar no la cancela automáticamente. Si falla la composición nueva, se recupera la revisión activa anterior y se conserva el borrador para corregirlo y reintentar.

Al volver a `/setup` se abre Proyectos y repositorios. Las conexiones guardadas se conservan; cambiar su endpoint o credencial pide comprobar únicamente esa conexión. Puedes repetir las pruebas voluntariamente. **Cargar proyectos de Jira** y **Cargar equipos y proyectos de Linear** consultan sus APIs bajo demanda; no ralentizan la carga inicial. Jira ofrece filtro automático por los proyectos asociados y conserva los JQL personalizados existentes en opciones avanzadas. Linear mantiene sus filtros de equipo/proyecto, sin JQL. La selección manual de identificadores sigue disponible cuando faltan permisos de catálogo. Las listas muestran hasta 50 coincidencias y la búsqueda recorre el catálogo completo, conservando las selecciones.

Hasta aplicar se conserva la composición activa, incluidas sus credenciales; las ejecuciones admitidas conservan sus specs. No editar los archivos antiguos esperando una superposición: en modo administrado la BD es autoridad única. `GET /api/setup/configuration` entrega un snapshot y revisión coherentes; el PUT avanzado exige `If-Match: <revision>` y devuelve 409 si otro administrador lo cambió. Recargar antes de reintentar. La UI avanzada se carga al abrirla.

El runtime `local` indica dónde se ejecutan las tareas; el mismo procedimiento sirve al seleccionar Docker/Kubernetes. **Guardar y Aplicar son operaciones distintas**: probar conexiones o descubrir proyectos usa los datos editables y puede funcionar antes de aplicar. Agentes, modelos, API keys cifradas, endpoints, asociaciones, JQL, intervalos, perfiles y runtimes administrados se activan con este procedimiento. Tema, búsquedas y paneles son inmediatos. Un reinicio normal conserva la última revisión activa; no activa automáticamente un borrador. Si el proceso cae durante la espera, vuelve a solicitar Aplicar al arrancar; el borrador y los specs admitidos permanecen guardados.

La credencial de un proveedor guardada en la BD es configuración de producto cifrada y no exige reiniciar. La URL/credenciales de la propia BD, la clave de cifrado, la identidad administrativa y el listener son parámetros externos de arranque: para cambiarlos hay que relanzar el proceso con el nuevo entorno. En legacy, el asistente conserva sus recargas específicas de acciones de repositorio, pero la activación general sin reinicio requiere importar explícitamente a BD.

Parámetros externos de arranque: `FROG_DATA_DIR`, `FROG_CONFIGURATION_MODE=database`, `FROG_DATABASE_URL`, `FROG_CONFIG_ENCRYPTION_KEY`, `FROG_ADMIN_TOKEN`, `ORCHESTRATOR_HOST` y `ORCHESTRATOR_PORT`. La URL de BD, clave y token administrativo no son credenciales editables de producto. No se envían al runner. En local la ubicación predeterminada es `data/` junto a la identidad de configuración; en Compose es `/var/lib/frog` dentro del volumen.

SQLite crea una clave y un token administrativo una vez: `configuration.key` y `admin-token`, con modo 0600 en Linux o ACL del usuario actual en Windows. PostgreSQL requiere clave y token de administración externos. En Kubernetes se inyectan por Secret; no se amplían permisos del ServiceAccount para leer Secrets. Una clave ausente o incorrecta con datos existentes impide arrancar: se restaura la original, nunca se regenera para intentar abrirlos.

El token de administración es independiente del token de la API nativa. Permite iniciar una sesión de una hora (cookie HttpOnly, SameSite Strict; Secure en HTTPS) o usar Bearer desde herramientas. Las mutaciones con cookie exigen mismo origen. La instalación Compose solo publica loopback. Para acceso por red, terminar TLS en infraestructura del operador; esto no incorpora SSO ni RBAC empresarial. No confiar en cabeceras de proxy para conceder acceso local. En modo legacy la administración solo acepta el cliente loopback real.

## Secretos externos

En Proyectos y repositorios → Jira, «Rama base por tipo de incidencia» permite añadir, editar y retirar reglas por nombre exacto del tipo. Son globales para todos los proyectos Jira de la instalación. Cada regla modifica `routing.by_source_and_type.jira.<tipo>.base_branch` y conserva el workflow existente; un tipo nuevo hereda el workflow predeterminado. Sin regla se usa la rama del repositorio asociado. Guardar conserva un borrador; Aplicar cambios activa las reglas para trabajo posterior. Los tipos duplicados y los campos vacíos se rechazan antes de guardar.

Un override que solo contiene `base_branch` hereda el workflow predeterminado resuelto por `WorkflowRouter`; si no hay `routing.default` explícito, utiliza el workflow incluido con Frog. No necesita copiar archivos a la carpeta de configuración. Las rutas con `workflow` explícito conservan la validación de ruta relativa dentro de esa carpeta. La admisión nativa sigue exigiendo un alias publicado explícitamente: no admite aliases ausentes mediante el default.

Con runtime local, Codex/OpenAI y Claude con el endpoint oficial pueden usar una sesión del CLI ya autenticada si no se introduce ni se conserva una API key. Una clave introducida o guardada tiene prioridad. Azure, gateways Anthropic y runtimes Docker/Kubernetes mantienen la verificación de API key.

`external_credentials: ["OPENAI_API_KEY"]` declara explícitamente una credencial que el despliegue suministra por entorno/Secret. No se copia su valor a BD. Un mismo nombre no puede tener valor administrado y referencia externa a la vez. El resto de las variables antiguas de producto no se superponen silenciosamente. Los runners reciben solo las referencias permitidas por sus contratos actuales.

## Importación explícita

Una instalación que ya tiene JSON continúa en modo legacy hasta migrar. Para esta migración única, espera a que termine el trabajo, detén el servicio y conserva una copia de seguridad. Ejecutar en el mismo entorno y con la misma conexión/clave del control plane:

```sh
python -m app.product_configuration import --config /ruta/config.json --source-config /ruta/config.json --source-env /ruta/.env
# Para mantener un Secret del despliegue fuera de BD:
# añadir --external-credential OPENAI_API_KEY
```

En Compose usar un contenedor de administración con el mismo volumen/Secret y los orígenes montados de solo lectura (`docker compose run --rm --no-deps app python -m app.product_configuration import ...`), manteniendo parado el servicio durante la migración. En Kubernetes el ConfigMap `/etc/frog/config.json` puede ser ese origen; la identidad habitual de arranque es `/opt/frog-agent/config.json`. La importación valida y cifra en una transacción, excluye parámetros de arranque y deja los archivos originales intactos. La respuesta solo contiene metadatos. Repetir el mismo origen no revierte ediciones hechas en UI; un origen diferente tras importar se rechaza. Volver a arrancar, abrir `/setup`, revisar el borrador importado, pulsar Aplicar y verificar conexiones y una ejecución antes de retirar los secretos de los archivos anteriores y de sus copias conforme a la política propia. No borrar el original automáticamente.

## Copia de seguridad y restauración

SQLite: detener el servicio (`docker compose stop app`), copiar **todo** el volumen de datos (BD, clave, token y marcador), proteger la copia y volver a arrancar. No copiar solo el archivo SQLite mientras hay escrituras/WAL. Restaurar el volumen en una instalación detenida con la misma versión y propietario 10001; arrancar y comprobar acceso, revisión activa y conexiones. Conservar también evidencias/workspaces externos según su configuración. El secreto cifrado sin su clave original no es recuperable.

PostgreSQL: obtener una copia consistente con `pg_dump` y conservar por separado los Secrets de conexión, clave original y token administrativo. Restaurar a una BD vacía, inyectar los mismos parámetros de arranque y arrancar **una** réplica. La prueba local incluye dump/restauración a otra BD y descifrado con la clave original; no sustituye el ensayo operativo de una instalación de producción. No rotar la clave simplemente cambiando el Secret: aún no hay operación de recifrado.

Las validaciones reproducibles son `python -m scripts.validate_h5_compose`, `python -m scripts.validate_h5_postgres` y `python -m scripts.validate_h5_kubernetes --kind <ejecutable>`. Usan datos sintéticos, proyectos/cluster propios y cleanup; no AWS. Requieren herramientas de desarrollo del host, a diferencia del quickstart del usuario.
