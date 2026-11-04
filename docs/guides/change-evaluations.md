# Evaluar una PR desde Repositorios

La entrada manual conserva la PR, su revisión, el contexto de la tarea, los
criterios y el entorno antes de lanzar un agente evaluador. El resultado es
informativo: no aprueba, fusiona ni corrige automáticamente la PR.

## Configurar un entorno

En **Repositorios → Configurar evaluación**, elegir el entorno, el disparador,
el agente y cómo localizar el despliegue. Guardar y pulsar **Aplicar configuración
de evaluación**. El formulario conserva los demás ajustes del repositorio y
detecta ediciones concurrentes; ante un conflicto, recargar antes de guardar.
También se puede editar el bloque en los ajustes avanzados. Para el modo de URL
fija, el destino debe ser accesible desde el control plane y el navegador del runner:

```json
{
  "evaluation": {
    "environments": {
      "candidate": {
        "url": "http://conversation-candidate.frog-conversation-lab.svc.cluster.local:8080",
        "agent": "investigator",
        "timeout_minutes": 15,
        "readiness_timeout_seconds": 300
      }
    }
  }
}
```

La URL es una decisión administrativa; quien crea una tarea no puede sustituirla.
En modo fijo, la aplicación debe responder `GET <url>/deployment` con
`{"ready": true, "commit_sha": "<SHA completo>"}`. La comprobación tiene timeout,
límite de tamaño y no sigue redirecciones. Es un contrato concreto de este primer
recorrido. El modo CI descrito abajo permite evaluar servicios sin ese endpoint.

El runner debe disponer del navegador y de sus herramientas. Para el laboratorio
se utiliza la imagen derivada de [Playwright/Chromium](conversational-laboratory.md),
reconstruida desde el runner actual y seleccionada por digest. Una imagen de CLI
sin navegador no acredita este recorrido. La instalación sigue siendo de una
réplica; no se introduce coordinación distribuida.

## Recorrido en el front

1. Iniciar sesión como administrador de la instalación.
2. En **Repositorios**, seleccionar el repositorio y pulsar **Evaluar cambio**.
   Un informe de corrección con PR también ofrece **Evaluar este cambio**.
3. Introducir el número de PR y pulsar **Consultar cambio**. Revisar el título,
   enlace y SHA que se muestran. Esta entrega exige una PR abierta cuyo HEAD
   esté publicado en una rama del mismo repositorio configurado; no admite forks.
4. Seleccionar el entorno, completar el contexto del ticket y escribir un
   criterio de aceptación por línea. La descripción de la PR sirve de punto de
   partida; el operador debe incorporar los requisitos completos de la tarea.
5. Pulsar **Lanzar evaluación**. El servidor vuelve a comprobar el HEAD y guarda
   el contexto y los criterios con su huella. Las peticiones repetidas con la
   misma identidad adoptan la solicitud original; no crean otro agente.
6. Seguir el estado, abrir las evaluaciones anteriores, leer el informe por
   criterio, descargar Markdown o consultar **Ver ejecución y logs de evaluación**.
   Tras un resultado terminal, **Preparar nueva evaluación** permite admitir otro
   intento explícito; repetir una petición cuyo resultado se desconoce conserva
   su identidad y adopta el intento original.

El despliegue sigue correspondiendo al CI/CD o al operador. Frog espera que el
entorno configurado anuncie el SHA admitido; no construye ni despliega por pulsar
este botón. El evaluador abre ese front remoto desde su propio navegador, usando
sesiones y datos sintéticos. No necesita levantar otra copia del front.

## Estados y significado

| Dato | Significado |
|---|---|
| `WAITING_FOR_DEPLOYMENT` | Espera un recibo del CI para el repositorio, entorno, PR y SHA admitidos. |
| `WAITING_FOR_ENVIRONMENT` | Espera durable con plazo fijado al admitir la solicitud. |
| `QUEUED`, `RUNNING` | Estado de la acción del agente en la cola existente. |
| `COMPLETED` | Se recibió y validó el resultado estructurado de todos los criterios. |
| `FAILED` | Fallo de acceso, preparación, ejecución, timeout o resultado inválido; no acredita cumplimiento. |
| `STALE` | PR/revisión distinta o despliegue CI sustituido/caducado; conserva el resultado histórico. |
| `PASS`, `FAIL`, `INCONCLUSIVE` | Veredicto funcional independiente del éxito del proceso. |

Un criterio fallido determina `FAIL`; si no hay fallos pero falta evidencia para
algún criterio, determina `INCONCLUSIVE`. Solo todos los criterios favorables
producen `PASS`. No se aceptan identificadores desconocidos, duplicados, criterios
omitidos ni resultados sin esperado, observado y evidencia textual. El servidor
calcula el agregado, no confía en una etiqueta global escrita por el modelo.

La revisión del entorno se comprueba inmediatamente antes y después del agente,
además de la espera inicial. La revisión de la PR se vuelve a consultar al
terminar y al abrir un resultado histórico. Si la forge no está accesible, la
vigencia queda desconocida; un fallo de esa consulta no borra evidencia obtenida.

## Persistencia y límites

`change_evaluations` separa la admisión inmutable de una proyección actualizable
mediante versión. La acción del evaluador usa el mismo identificador durable,
el SHA fijado y la cola de acciones de repositorio. El reinicio recupera acciones
remotas según su runtime; una ejecución local interrumpida permanece fallida y
exige una nueva solicitud explícita. El plazo de entorno no se reinicia.

API administrativa: `GET /api/change-evaluations/options?repository=...`,
`GET /preview?repository=...&pull_request=...`, `POST /api/change-evaluations`,
`GET /api/change-evaluations?repository=...` y `GET /api/change-evaluations/{id}`.
El POST requiere `id` hexadecimal de 32 caracteres, `repository`, `pull_request`,
`expected_head_sha`, `environment`, `task_context` y `criteria` con `id` y
`description`. La identidad no se reutiliza con un cuerpo diferente.

La evidencia textual y los logs siguen disponibles. Las capturas solo quedan
retenidas si se habilita la política descrita abajo; archivos arbitrarios en
`/tmp` no se importan. El endpoint de identidad
declara la revisión de la aplicación y no demuestra por sí solo la procedencia de
su imagen. En aceptación EKS se conserva también el digest observado del Pod.
La calidad semántica sigue dependiendo del agente y la revisión humana; el JSON
válido no prueba que cada afirmación sea cierta.

Siguen pendientes los disparadores de actualizaciones externas de PR, la
corrección sobre la misma PR con tres ciclos totales, límites de llamadas/coste,
trazas completas del navegador y las políticas de aprobación. Esta entrega no
acredita SSO ni API Gateway corporativos ni todos los proveedores de CLI/forge.


## Vincular una tarea nativa y evaluar automáticamente

En Nueva tarea, añade **Criterios de aceptación**, uno por línea. La API nativa admite el campo opcional `acceptance_criteria`, una lista de hasta 30 textos (3000 caracteres por criterio, 15000 en total). Con criterios, título e instrucciones admiten hasta 12000 caracteres en conjunto para conservar el objetivo íntegro en el evaluador. La tarea guarda esos criterios antes de ejecutar; los retries los conservan junto a su política original.

Configura por repositorio el bloque siguiente junto a los entornos existentes:

```json
"evaluation": {
  "automation": {"trigger": "pull_request", "environment": "candidate"},
  "environments": {
    "candidate": {
      "url": "https://preview.example.test",
      "agent": "investigator",
      "timeout_minutes": 15,
      "readiness_timeout_seconds": 300
    }
  }
}
```

`trigger: "manual"` es el valor predeterminado. En ese modo, el detalle de la tarea permite elegir un entorno y pulsar **Evaluar esta tarea**, reutilizando el objetivo y los criterios guardados. Con `pull_request` los criterios son obligatorios: al terminar correctamente y publicar la PR, Frog solicita la evaluación automáticamente. La tarea muestra la PR, espera del entorno, estado y resultado funcional. No es necesario volver a escribir sus requisitos.

El CI o el operador siguen desplegando el SHA de la PR. Frog admite tanto URL fija con `/deployment` como recibos del CI con una URL por PR. No construye ni despliega la aplicación al evaluar, ni acepta destinos propuestos por el implementador.

El worker reconcilia publicaciones durables con una identidad de evaluación por ejecución: los reenvíos/reinicios adoptan la evaluación existente y no retienen el pod implementador. Los fallos de acceso a la PR antes de admitir la evaluación se registran y reintentan; la tarea conserva su SUCCESS y muestra que la preparación está pendiente. El plazo de disponibilidad del entorno empieza al admitir la evaluación y se conserva después del reinicio. El nuevo mecanismo cubre tareas nativas; no infiere criterios de Jira/Linear ni evalúa automáticamente cambios externos posteriores en la PR. Un nuevo intento explícito conserva los criterios y puede tener su propia evaluación.

API administrativa para el detalle integrado: `GET /api/change-evaluations/tasks/{execution_id}` y `POST` sobre la misma ruta con `?environment=candidate` para el modo manual. El body no permite sustituir criterios; las llamadas requieren la autorización administrativa existente. No se autoriza aprobar ni fusionar la PR.

## Despliegues efímeros notificados por el CI

En el formulario, elegir **El CI comunica el despliegue de cada PR**, indicar
una plantilla de URL por línea y una referencia de credencial exclusiva
`FROG_DEPLOYMENT_...`. Introducir un token aleatorio de al menos 32 caracteres y
guardar el mismo valor como secreto del pipeline. Frog lo cifra, solo muestra
su presencia y no lo entrega a los runners. Cada repositorio/entorno necesita
su propia referencia y valor, distintos de las otras credenciales.

Ejemplo del destino en configuración:

```json
"preview": {
  "agent": "investigator",
  "timeout_minutes": 15,
  "readiness_timeout_seconds": 900,
  "ci": {
    "token_env": "FROG_DEPLOYMENT_APP_PREVIEW_TOKEN",
    "url_templates": ["https://pr-{pull_request}.preview.example.test"],
    "max_age_seconds": 3600
  }
}
```

Solo se sustituyen `{pull_request}` y `{head_sha}`; la URL enviada debe coincidir
exactamente con una plantilla renderizada. Se rechazan credenciales, query y
fragmento en la URL. El navegador del runner debe poder acceder al destino y
completar la autenticación de prueba de la aplicación.

Después de que el despliegue esté listo, el pipeline envía
`POST /api/change-evaluations/deployments` con `Authorization: Bearer <secreto CI>`
y un JSON como este (sustituir identidades y fechas por las reales):

```json
{
  "repository": "app",
  "environment": "preview",
  "deployment_id": "pipeline-284-attempt-1",
  "pull_request": 42,
  "head_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "url": "https://pr-42.preview.example.test",
  "image_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "deployed_at": "2026-11-04T10:00:00+00:00",
  "expires_at": "2026-11-04T11:00:00+00:00"
}
```

El CI es la autoridad que declara qué SHA e imagen sirven esa URL: Frog no
verifica el contenido de la imagen ni exige `/deployment` en este modo. Usar el
digest inmutable de la imagen desplegada. `deployed_at` refleja cuándo terminó
el despliegue, con zona horaria; el reloj admite hasta 60 segundos de adelanto.
La caducidad debe ser futura y estar dentro de `max_age_seconds` desde ese instante
(60–86400 segundos; por defecto 3600). El CI debe enviar el aviso solo cuando el
front esté disponible; recibir un 202 no comprueba su conectividad.

El recibo puede llegar antes o después de la solicitud de evaluación. Frog lo
persiste, vincula una única identidad a la evaluación y conserva el plazo original
tras reiniciar. La resolución no cambia los criterios ni la admisión original.
Los reintentos reutilizan el mismo `deployment_id` y el mismo cuerpo: 202 adopta
el recibo existente; reutilizar el identificador con otros datos devuelve 400.
Durante una activación puede responder 503 con `Retry-After`; reintentar también
ante errores transitorios de transporte, conservando esa identidad.

Un despliegue posterior que reutilice la misma URL del mismo repositorio/entorno
sustituye al anterior. Un aviso retrasado con `deployed_at` más antiguo queda
`SUPERSEDED`; un replay no lo reactiva. Dos identidades distintas con la misma
URL e instante se rechazan. La expiración o sustitución deja el resultado histórico
sin vigencia. Si el agente ya estaba ejecutándose, Frog conserva su observación
hasta importar informe y logs antes de cerrar la evaluación como `STALE`.

El formulario usa `GET/PUT /api/change-evaluations/configuration` con autorización
administrativa; el PUT exige `If-Match` con la revisión leída. El endpoint del CI
solo admite su bearer por repositorio/entorno, sin fallback a la sesión de admin.
Esta integración conserva un único control plane; no acredita coordinación entre
varias réplicas ni webhooks generales de GitHub/Bitbucket.

## Conservar capturas por criterio

En **Repositorios → Configurar evaluación**, marcar **Conservar capturas por
criterio**, elegir días de conservación y, si procede, añadir selectores CSS
para ocultar información (uno por línea). Guardar y Aplicar. Se aplica solo a
las evaluaciones nuevas; no genera imágenes retroactivamente ni modifica
políticas ya admitidas. Ejemplo del campo dentro del entorno:

```json
"evidence": {
  "enabled": true,
  "retention_days": 7,
  "mask_selectors": ["[data-customer-details]"]
}
```

La imagen del runner debe contener Playwright/Chromium para este recorrido. El
agente recibe un helper de captura y sus instrucciones; no necesita configurar
S3, recibir credenciales de almacenamiento ni subir archivos por su cuenta. El
helper captura el viewport, oculta contraseñas y elementos `data-frog-private`,
`data-sensitive`, además de los selectores configurados. Un selector inválido
puede impedir la captura: comprobarlos con la aplicación real. Usar cuentas y
datos de prueba; las máscaras no garantizan que todos los datos sensibles estén
ocultos. Las descripciones también deben ser sintéticas.

En el informe de la evaluación aparece **Evidencia visual** con miniaturas,
criterio, descripción, dimensiones, caducidad, huella SHA256, ampliación y descarga
PNG. También se muestra en el detalle integrado de las tareas. Se requiere sesión
administrativa para listar o abrir las imágenes; no se publican enlaces anónimos.

Cada criterio PASS/FAIL requiere una captura cuando la política está habilitada.
Si el navegador no puede arrancar, el agente puede informar INCONCLUSIVE sin
inventar imágenes. Si ya había capturas y después falla el workflow, se intenta
conservarlas con el resultado fallido. Un runtime que desaparezca antes de emitir
sus archivos no permite recuperarlos; no se promete captura ante OOM o pérdida
del pod. Las capturas acompañan al criterio y no sustituyen su evaluación textual.

Presupuesto por evaluación: hasta 30 imágenes, 512 KiB cada una y 8 MiB en total.
Se aceptan PNG RGB/RGBA de 8 bits, no animados, hasta 4096 píxeles por lado y ocho
millones de píxeles. Se eliminan metadatos auxiliares del PNG. Si se supera el
presupuesto, reducir viewport o número de capturas; no se acepta un PASS/FAIL
con evidencia obligatoria incompleta.

Frog guarda los PNG en su BD, junto a la evaluación y la ejecución. El reinicio
y cleanup del runner no los borran. A los 1–30 días configurados (7 por defecto),
las imágenes dejan de servirse y el worker retira los bytes, conservando criterio,
descripción y huella. Un replay no extiende el plazo ni restaura bytes expirados.
Las copias de seguridad y los logs externos requieren su propia retención.

API administrativa: `GET /api/change-evaluations/{id}/screenshots` devuelve
metadatos y `GET /api/change-evaluations/{id}/screenshots/{image_id}` sirve PNG;
`?download=true` descarga. Devuelve 401 sin autorización, 404 si la imagen no
pertenece a esa evaluación y 410 si caducó. Las respuestas de imagen usan
`private, no-store`. Las trazas completas ZIP/HAR y S3 están pendientes.
