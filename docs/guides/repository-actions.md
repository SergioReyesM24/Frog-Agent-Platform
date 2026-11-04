# Acciones por repositorio

Con la plataforma arrancada (`python -m app run --config config.json`), abre `/repositories` y selecciona un repositorio del catálogo `repositories` de la configuración. No se necesita un ticket ni una PR previa. También puede arrancarse una configuración que solo contenga repositorios, sin pollers.

## Analizar y configurar prompts

Selecciona el repositorio y después la **Rama para el análisis**. Frog descubre las ramas publicadas mediante Git, con las credenciales de lectura configuradas para ese repositorio; funciona con GitHub y Bitbucket sin necesitar un token API adicional para listar ramas. La consulta solo se hace para el repositorio seleccionado, tiene un timeout de 30 segundos y se puede repetir con **Actualizar ramas**. Un error de acceso no se presenta como una lista vacía. Las ramas sin publicar no aparecen.

Al encolar, Frog vuelve a resolver la rama y guarda su SHA exacto antes de crear el trabajo. Si no puede verificarlo, rechaza el lanzamiento. El SHA mostrado al descubrir la rama es informativo: la identidad de la ejecución es el SHA guardado al admitirla. Si la rama avanza mientras espera, se analiza la revisión guardada. Dos solicitudes del mismo análisis en una misma rama comparten el trabajo activo; ramas diferentes pueden tener trabajos independientes. Las correcciones conservan la revisión del informe y usan la rama seleccionada como destino de la PR.

**Nuevo tipo de análisis** permite definir nombre, instrucciones, agente configurado y tiempo máximo (1–120 minutos). Los tipos propios están disponibles en todos los repositorios del catálogo y admiten personalizaciones por repositorio en **Editar**, igual que los análisis incluidos. Todas las tarjetas muestran **Editar**. En ese único editor, **Aplicar a** permite escoger la plantilla común o solo el repositorio seleccionado; **Usar valores comunes** retira una personalización y **Restablecer valores de Frog** recupera la plantilla incluida. El panel separado de prompts se ha retirado. En los seis análisis incluidos permite modificar instrucciones, agente y tiempo máximo de la plantilla común; conservan su nombre y no se pueden eliminar. Los tipos propios permiten editar también su nombre y muestran **Eliminar** directamente en la tarjeta, con confirmación antes de retirar la definición. También se puede eliminar un tipo propio desde su editor.

Los tipos y personalizaciones se guardan en las tablas SQL existentes, sin archivos ni reinicio. Editarlos afecta a las próximas ejecuciones; los trabajos encolados conservan nombre, instrucciones, agente, timeout, rama y SHA. Eliminar un tipo retira su definición y sus personalizaciones, conservando los trabajos activos, informes e historial; también se pueden solicitar correcciones desde un informe histórico de ese tipo. Los análisis propios mantienen el mismo acceso de solo lectura y las correcciones siguen siendo explícitas. La administración y los lanzamientos usan la sesión administrativa de Frog; las escrituras con cookie requieren el mismo origen.

Las acciones incluyen revisión de código, búsqueda de bugs, detección de código muerto, auditoría de experimentos obsoletos, investigación de tests inestables y optimización de CI. Estas últimas cuatro incorporan los enfoques del artículo [Maintaining software with the GPT-6 family](https://developers.openai.com/blog/maintaining-software-with-the-gpt-6-family): rastrear usos indirectos, reunir pruebas antes de eliminar código, proteger flags operativos y priorizar mejoras de CI según su impacto medible. Cada análisis se ejecuta en un worktree aislado, con acceso de solo lectura, y genera un informe Markdown descargable. El informe registra la revisión Git analizada. No modifica la rama base ni publica ramas o PRs.

Los informes distinguen entre hallazgos verificados y casos que requieren datos de CI, telemetría o configuración remota. Si esos datos no están disponibles para el agente, debe decirlo y no presentar una suposición como evidencia. La búsqueda de tests inestables prioriza causas claras y arreglos simples; la optimización de CI mantiene las comprobaciones y cobertura.

Desde **Editar** se pueden modificar la plantilla común, el agente configurado y el tiempo máximo. La opción **Solo este repositorio** guarda una personalización; **Usar valores comunes** vuelve a heredarla. Las correcciones utilizan las instrucciones y el timeout predeterminados de Frog (30 minutos), con el rol `implementer` cuando está disponible y la selección de agente configurado existente como respaldo. No tienen editor ni admiten personalizaciones desde la API de plantillas; los overrides antiguos se ignoran para futuras correcciones. Los trabajos encolados conservan el prompt que tenían al lanzarlos.

Los informes, ajustes y plantillas se guardan en la base de datos compartida: SQLite en ejecución local y PostgreSQL en Kubernetes. La base de datos es su única fuente de verdad. El historial, los eventos ordenados y el ciclo de vida de los runtimes se guardan en `RunStore`.

## Generar una PR

Abre un informe completado y pulsa **Generar PR con correcciones**. Esta es una ejecución nueva: parte del SHA analizado, aplica las correcciones, prepara el entorno de pruebas y ejecuta el perfil de validación configurado para ese repositorio. Solo tras superar las pruebas se hace commit y push. El control plane publica después la PR. Si no hay cambios o las pruebas fallan, no se publica una PR.

Las ramas generadas usan el prefijo `codex/`. El publicador crea PRs en borrador en GitHub y PRs abiertas para revisión en Bitbucket Data Center. No realiza merges. Los reintentos de publicación buscan la PR existente por rama y evitan repetir el trabajo del agente si la rama ya se publicó.

En Docker/Kubernetes, la autoría de los commits se toma de
`agent_runner.git_author_name` y `agent_runner.git_author_email`, igual que en las
tareas remotas. Los valores predeterminados identifican a Frog Agent. No depende
del usuario Git configurado en el host ni de un `.gitconfig` montado en el worker.

GitHub público se reconoce por el remoto. Para GitHub Enterprise o un servidor con un destino distinto puede declararse en la entrada del repositorio:

```json
"pull_request": {
  "provider": "github",
  "api_url": "https://github.example/api/v3",
  "owner": "equipo",
  "repository": "servicio",
  "token_env": "GITHUB_ENTERPRISE_TOKEN"
}
```

Para Bitbucket Data Center se usa `provider: "bitbucket"`, `api_url` con su URL base, `owner` con la clave del proyecto y `repository` con el slug. Si la URL base coincide con la conexión Bitbucket configurada, el remoto permite resolver el proyecto y el slug automáticamente.

Las credenciales API de publicación permanecen en el control plane. En GitHub se seleccionan con `pull_request.token_env` o `github.token_env`; Bitbucket usa `BITBUCKET_USERNAME`/`BITBUCKET_EMAIL` y `BITBUCKET_API_TOKEN`/`BITBUCKET_TOKEN`. La contraseña Git de clone o push no se usa como token de API. Se puede configurar la misma referencia de secreto en ambos sitios cuando el proveedor solo ofrece un token, pero son permisos y usos independientes.

Las acciones usan `agent_runner.backend`: `local` ejecuta en el servidor, mientras `docker` y `kubernetes` crean un worker remoto. El contrato `RepositoryActionExecutionSpec` es común a ambos runtimes. Los análisis usan acceso de solo lectura y se rechazan si cambia el snapshot Git. Las correcciones fijan el SHA del informe, ejecutan pruebas y suben la rama desde el worker; la llamada de forge ocurre en el control plane y busca una PR abierta existente antes de crearla.

En runtimes remotos, `repositories.<nombre>.credentials` define las credenciales Git de lectura. `push_credentials` puede definir otro par para las correcciones; si se omite, se reutiliza el par de lectura. Los análisis reciben credenciales de lectura y del agente elegido. Solo las correcciones reciben credenciales de escritura y variables explícitas de runtime/instalación para preparar y probar cambios. Ningún worker recibe tokens de Linear/Jira, credenciales API de GitHub/Bitbucket, `DATABASE_URL` ni credenciales Kubernetes.

Para Kubernetes, cada nombre de entorno del agente, `credentials`, `push_credentials`, runtime o registro de paquetes que necesite el worker debe tener una referencia en `agent_runner.kubernetes.secrets`. Los informes y plantillas quedan en PostgreSQL, así que no dependen del `emptyDir` del Pod del control plane.

Los Jobs se nombran de forma determinista por ejecución e intento. Tras un reinicio, el control plane adopta el Job y reproduce sus eventos antes de guardarlos como resultado y limpiarlo. Si el worker ya subió una rama pero el control plane cayó antes de guardarla, un worker nuevo reconoce esa rama determinista y la adopta; la publicación de la PR vuelve a consultar la forge y no duplica la PR.

Contratos de publicación: [GitHub Pull Requests](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request) y [Bitbucket Data Center Pull Requests](https://developer.atlassian.com/server/bitbucket/rest/v814/api-group-pull-requests/).

## Monitorización

El Kanban permite filtrar por repositorio y por **Análisis de repositorios**, además de PRs y tickets. Las identidades `owner/repository` de los proveedores se relacionan con el nombre del catálogo cuando la correspondencia es única. Desde el detalle de una acción se puede volver al informe y consultar sus logs.

El informe de Codex y Claude se obtiene de su respuesta final, separado del progreso y del diagnóstico del proceso. Sin respuesta final no se genera un informe a partir de los logs. Los comandos CLI adicionales conservan stdout como respuesta de texto. Los informes históricos ya guardados no se reescriben.

El detalle de ejecución muestra el contexto esencial primero. Los identificadores internos y los pasos se consultan en **Detalles técnicos y pasos**; la actividad del workflow también es desplegable. Los logs se abren bajo demanda y el diagnóstico del proceso permanece plegado.

Las acciones Docker/Kubernetes nuevas envían la salida del agente como eventos validados y permiten abrir su ejecución/logs desde el informe y el Kanban. Los logs persistidos siguen disponibles tras el cleanup del container/Job. Los runtimes anteriores a este soporte no permiten recuperar esa salida retroactivamente.
