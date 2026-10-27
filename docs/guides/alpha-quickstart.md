# Alpha self-hosted: instalación sin .env

Versión candidata `0.1.0-alpha.1`. Público: equipos técnicos que pueden operar Docker, Git y sus credenciales. Recorrido local acreditado en Docker Desktop para Windows con contenedores Linux. Requiere Docker Engine/Compose v2 disponibles, acceso a registros de imágenes/paquetes y un puerto 8000 libre. El host del usuario no necesita Python, Node, PostgreSQL ni compilar el frontend.

```sh
docker compose up --build -d
docker compose ps
```

Abrir `http://127.0.0.1:8000/setup`. Leer el token administrativo generado en el volumen y pegarlo en el login. En PowerShell puede llevarse directamente al portapapeles, sin publicarlo en la conversación ni los logs:

```powershell
docker compose exec -T app cat /var/lib/frog/admin-token | Set-Clipboard
```

El asistente permite seleccionar Codex y proveedor, comprobar API/CLI y guardar la API key cifrada. Se puede dejar el modelo OpenAI vacío para el predeterminado del CLI o seleccionar uno accesible para esa credencial. Azure necesita endpoint, deployment y su clave. Comprobar la conexión Azure realiza una petición pequeña al modelo; puede consumir cuota. Las otras comprobaciones consultan la lista de modelos. La imagen Compose incorpora Codex 0.162.1; Claude requiere construir y seleccionar expresamente una imagen propia, con sus términos.

Configurar repositorio demo autorizado, rama base, comando de pruebas y Git/forge en los formularios. Jira y Linear son entradas opcionales. Guardar y pulsar **Empezar** o **Aplicar cambios** en el asistente: la revisión pendiente se activa junta y se conserva tras reinicios. SQLite, clave y token están en el volumen `frog-data`; no se escriben archivos `.env`/`config.json`. El panel avanzado sirve para configurar routing y API nativa según el [contrato HTTP](native-tasks-api.md). Para el ejemplo nativo, copiar sus **campos de producto**, omitir `server`/`database_path`, usar imagen `frog-agent-runner:0.1.0-alpha.1` y guardar `FROG_NATIVE_API_TOKEN` en el panel de credenciales. Ese token es distinto del administrativo y del de modelos.

Para Claude Code, el paso CLI permite indicar la URL base del gateway compatible con Anthropic, su API key y un modelo/alias opcional. No pegar la operación `/v1/messages` como endpoint. La comprobación con modelo envía una petición pequeña que puede consumir cuota; sin modelo consulta `/v1/models`. Se usa autenticación API key (`x-api-key`), por lo que el gateway debe admitirla. En instalación manual, Claude debe estar instalado en el host; la imagen Compose predeterminada sigue incluyendo solo Codex.

Enviar una tarea a la API con una clave idempotente y consultar su `execution_id`; repetir la misma petición conserva tarea e intento. El workflow decide si hay pruebas, commit, push y PR. Un resultado SUCCESS no promete una PR si no se configuró publicación. Para un primer ticket → PR se requieren además permisos reales de Git/forge y credencial de modelo. La prueba de instalación H5 utiliza Git/HTTP/Docker reales y un agente sintético: no mide onboarding humano ni vuelve a acreditar un modelo alojado.

El control plane usa el socket Docker del host para lanzar runners. Es una capacidad administrativa del daemon: operar solo en un host autorizado. Compose limita la publicación a loopback; la conexión desde el runner usa `http://host.docker.internal:8000`, comprobada en Docker Desktop. En Linux hay que configurar acceso al socket (`DOCKER_GID`), resolución/ruta al host y un listener alcanzable desde el runner; no se anuncia esa combinación como instalación ya validada por este ensayo. No ampliar el listener a una red compartida sin preparar acceso/TLS. Solo una réplica.

`docker compose stop` conserva los datos. `docker compose down` también conserva el volumen; `down --volumes` **los elimina**, incluida la clave. Consultar [administración, migración y backups](product-configuration.md) antes de operar datos que deban conservarse. La distribución Kubernetes inicial mantiene los [manifiestos existentes](kubernetes.md); Terraform/AWS no son requisitos de este quickstart.

La alpha prepara tareas/reviews con contratos y trazabilidad; no ofrece planificación autónoma de producto ni merges automáticos. H3/H4 evalúan únicamente la demo HTTP controlada, con SHA y suite fijados. No hay certificación de cualquier stack, HA, SSO/RBAC empresarial ni evaluación genérica de aplicaciones. La publicación y el ensayo de onboarding externo siguen pendientes hasta revisar el candidato.

## Instalación manual sin Docker

Se puede usar la UI y el runtime local con Python 3.12, Git y el CLI elegido instalados en el host. El frontend ya viene compilado. Desde una carpeta nueva de la candidata, en PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c requirements-docker.lock -r requirements.txt
.\.venv\Scripts\python.exe -m app run
Get-Content .\data\admin-token | Set-Clipboard
```

En `/setup`, iniciar sesión y cambiar el bloque `agent_runner` a `{"backend":"local"}` desde Credenciales y configuración avanzada → Ajustes avanzados. Guardar, configurar el CLI/endpoints/credenciales y los repositorios. Para activar, pulsa **Empezar** o **Aplicar cambios** desde la UI sin reiniciar la aplicación; si hay tareas en curso se esperará a que terminen. El mismo proceso pasa del asistente al servicio operativo, sin relanzar el comando. SQLite y cifrado no necesitan `.env` en modo administrado. El CLI y las herramientas de tests se ejecutan en este host; deben estar disponibles allí. La API nativa de esta versión sigue requiriendo Docker: este recorrido manual no acredita el mismo onboarding nativo completo. Los trackers y las acciones de repositorio conservan sus runtimes locales.

En Alcance, Jira permite varias asociaciones de proyecto a repositorio. Para varios repositorios dentro de un proyecto, usar componentes distintos; una issue debe tener exactamente un componente para resolverla. El modo automático genera el JQL con esos proyectos. Los filtros personalizados existentes se conservan y se editan en opciones avanzadas. Puedes consultar los proyectos Jira y equipos/proyectos Linear por nombre desde sus botones de carga. El catálogo inferior muestra repositorios disponibles: no selecciona por sí solo cuál corresponde a una issue. Buscar/filtrar conserva selecciones; las listas largas tienen scroll interno. Cambiar proyectos, repositorios, JQL o intervalos no invalida la conexión ya probada; cambiar endpoint/credenciales sí la invalida.

Al volver a `/setup` se abre directamente la sección de proyectos; no hay que repetir las comprobaciones de conexiones guardadas. Cambiar un endpoint o una credencial invalida su comprobación. Los catálogos muestran hasta 50 coincidencias: usa la búsqueda para localizar el resto sin perder selecciones.
