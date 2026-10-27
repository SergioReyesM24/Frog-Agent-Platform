# Configuración persistente y administración

La instalación nueva usa SQLite y guarda configuración y credenciales cifradas en la BD. No necesita `.env` ni `config.json`. El asistente `/setup` conserva nombres/presencia de credenciales; nunca devuelve su valor. Cambiar otros campos las conserva. Para sustituirlas o eliminarlas se usa el panel de credenciales. El JSON avanzado solo admite referencias, no secretos en claro.

## Arranque y activación

Arranca con `python -m app run`. Si falta configuración se muestra el asistente. Guardar conserva una revisión pendiente; pulsa **Empezar** la primera vez o **Aplicar cambios** posteriormente. Frog cierra y reconstruye el servicio en el mismo proceso y la UI espera a que vuelva a estar disponible. No hace falta detener y relanzar el comando. Aplica sin tareas en curso: se rechazan las presentes en el registro; sigue siendo un reinicio coordinado, no una recarga parcial ni un drenaje garantizado. También se puede reiniciar mediante el despliegue como antes. `setup` permanece como acceso explícito a administración y permite empezar desde la UI.

Al volver a `/setup` se abre Proyectos y repositorios. Las conexiones guardadas se conservan; cambiar su endpoint o credencial pide comprobar únicamente esa conexión. Puedes repetir las pruebas voluntariamente. **Cargar proyectos de Jira** y **Cargar equipos y proyectos de Linear** consultan sus APIs bajo demanda; no ralentizan la carga inicial. Jira ofrece filtro automático por los proyectos asociados y conserva los JQL personalizados existentes en opciones avanzadas. Linear mantiene sus filtros de equipo/proyecto, sin JQL. La selección manual de identificadores sigue disponible cuando faltan permisos de catálogo. Las listas muestran hasta 50 coincidencias y la búsqueda recorre el catálogo completo, conservando las selecciones.

Hasta aplicar se conserva la composición activa, incluidas sus credenciales; las ejecuciones admitidas conservan sus specs. No editar los archivos antiguos esperando una superposición: en modo administrado la BD es autoridad única. `GET /api/setup/configuration` entrega un snapshot y revisión coherentes; el PUT avanzado exige `If-Match: <revision>` y devuelve 409 si otro administrador lo cambió. Recargar antes de reintentar. La UI avanzada se carga al abrirla.

El runtime `local` indica dónde se ejecutan las tareas; no cambia esta política de activación. **Guardar y Aplicar son operaciones distintas**: probar una conexión o cargar proyectos usa los datos del formulario/configuración editable y puede funcionar antes de aplicar, aunque los workers sigan usando la revisión activa anterior. Cambiar el tema, buscar o desplegar secciones es inmediato y no reinicia el backend. Cambiar agentes/modelos/endpoints/credenciales, asociaciones, JQL, intervalos o runtimes desde la UI administrada requiere Aplicar en esta versión. Es una limitación de la activación global actual; la entrada única no constituye una recarga en caliente.

En modo legacy explícito, las operaciones del asistente sobre repositorios pueden recargar el catálogo de acciones de repositorio al guardar. Esto no recompone los pollers ni todas las conexiones del servidor y no equivale a activar toda la configuración. Los parámetros externos de arranque requieren relanzar el proceso con el nuevo entorno; el botón Aplicar conserva el entorno externo del proceso en ejecución.

Parámetros externos de arranque: `FROG_DATA_DIR`, `FROG_CONFIGURATION_MODE=database`, `FROG_DATABASE_URL`, `FROG_CONFIG_ENCRYPTION_KEY`, `FROG_ADMIN_TOKEN`, `ORCHESTRATOR_HOST` y `ORCHESTRATOR_PORT`. La URL de BD, clave y token administrativo no son credenciales editables de producto. No se envían al runner. En local la ubicación predeterminada es `data/` junto a la identidad de configuración; en Compose es `/var/lib/frog` dentro del volumen.

SQLite crea una clave y un token administrativo una vez: `configuration.key` y `admin-token`, con modo 0600 en Linux o ACL del usuario actual en Windows. PostgreSQL requiere clave y token de administración externos. En Kubernetes se inyectan por Secret; no se amplían permisos del ServiceAccount para leer Secrets. Una clave ausente o incorrecta con datos existentes impide arrancar: se restaura la original, nunca se regenera para intentar abrirlos.

El token de administración es independiente del token de la API nativa. Permite iniciar una sesión de una hora (cookie HttpOnly, SameSite Strict; Secure en HTTPS) o usar Bearer desde herramientas. Las mutaciones con cookie exigen mismo origen. La instalación Compose solo publica loopback. Para acceso por red, terminar TLS en infraestructura del operador; esto no incorpora SSO ni RBAC empresarial. No confiar en cabeceras de proxy para conceder acceso local. En modo legacy la administración solo acepta el cliente loopback real.

## Secretos externos

`external_credentials: ["OPENAI_API_KEY"]` declara explícitamente una credencial que el despliegue suministra por entorno/Secret. No se copia su valor a BD. Un mismo nombre no puede tener valor administrado y referencia externa a la vez. El resto de las variables antiguas de producto no se superponen silenciosamente. Los runners reciben solo las referencias permitidas por sus contratos actuales.

## Importación explícita

Una instalación que ya tiene JSON continúa en modo legacy hasta migrar. Ejecutar en el mismo entorno y con la misma conexión/clave del control plane, tras una copia de seguridad:

```sh
python -m app.product_configuration import --config /ruta/config.json --source-config /ruta/config.json --source-env /ruta/.env
# Para mantener un Secret del despliegue fuera de BD:
# añadir --external-credential OPENAI_API_KEY
```

En Compose usar `docker compose exec app python -m app.product_configuration import ...` con archivos de origen montados temporalmente de solo lectura. En Kubernetes el ConfigMap `/etc/frog/config.json` puede ser ese origen; la identidad habitual de arranque es `/opt/frog-agent/config.json`. La importación valida y cifra en una transacción, excluye parámetros de arranque y deja los archivos originales intactos. La respuesta solo contiene metadatos. Repetir el mismo origen no revierte ediciones hechas en UI; un origen diferente tras importar se rechaza. Reiniciar, verificar conexiones y una ejecución antes de retirar los secretos de los archivos anteriores y de sus copias conforme a la política propia. No borrar el original automáticamente.

## Copia de seguridad y restauración

SQLite: detener el servicio (`docker compose stop app`), copiar **todo** el volumen de datos (BD, clave, token y marcador), proteger la copia y volver a arrancar. No copiar solo el archivo SQLite mientras hay escrituras/WAL. Restaurar el volumen en una instalación detenida con la misma versión y propietario 10001; arrancar y comprobar acceso, revisión activa y conexiones. Conservar también evidencias/workspaces externos según su configuración. El secreto cifrado sin su clave original no es recuperable.

PostgreSQL: obtener una copia consistente con `pg_dump` y conservar por separado los Secrets de conexión, clave original y token administrativo. Restaurar a una BD vacía, inyectar los mismos parámetros de arranque y arrancar **una** réplica. La prueba local incluye dump/restauración a otra BD y descifrado con la clave original; no sustituye el ensayo operativo de una instalación de producción. No rotar la clave simplemente cambiando el Secret: aún no hay operación de recifrado.

Las validaciones reproducibles son `python -m scripts.validate_h5_compose`, `python -m scripts.validate_h5_postgres` y `python -m scripts.validate_h5_kubernetes --kind <ejecutable>`. Usan datos sintéticos, proyectos/cluster propios y cleanup; no AWS. Requieren herramientas de desarrollo del host, a diferencia del quickstart del usuario.
