# Lanzar tareas con los agentes de Frog

Esta documentación está incluida en tu copia de Frog. Describe el contrato **1** de la API nativa, no una API para definir modelos o proveedores nuevos. El workflow seleccionado utiliza los agentes configurados por el operador.

## Versión de la documentación

La página muestra la revisión Git de la instalación o la revisión embebida en la copia exportada. Una copia sin metadatos muestra «Revisión no disponible», sin atribuirle una versión inventada. El SHA-256 del documento y del esquema permite identificar su contenido incluso sin Git. Conserva esta documentación con la misma revisión del código; no depende de un sitio web con la versión más reciente.

## Antes de empezar

**Disponibilidad:** «Nueva tarea» y esta API admiten local, Docker y Kubernetes/EKS. El servidor selecciona el runtime; el usuario elige repositorio y workflow. Local utiliza el CLI/modelo y las herramientas del host, con un repositorio y worktrees aislados por intento, sin requerir imagen ni trackers. En EKS se crea un Job por intento y el resultado y los logs se conservan en Frog después de limpiar el Job.

En una instalación administrada, los ajustes se encuentran en **Configuración → Credenciales y configuración avanzada → Ajustes avanzados → Configuración JSON**; no existe un apartado independiente llamado «API». El bloque `native_api` define `token_env`, `scope` y `repositories`; `routing.by_source_and_type.native_api` publica los workflows permitidos. La credencial nativa para clientes externos se guarda en ese panel de credenciales como `FROG_NATIVE_API_TOKEN`, separada de la credencial administrativa. Guarda los cambios y pulsa **Aplicar cambios**. Los repositorios, workflows y la imagen del runner deben estar preparados antes de habilitar la entrada.

El operador debe configurar `native_api` con un token propio, un scope y los repositorios permitidos; publicar aliases de workflow en `routing.by_source_and_type.native_api`; y aplicar la configuración. Local requiere Git, el CLI autenticado y las herramientas de pruebas del host. Docker y Kubernetes requieren una imagen con las herramientas y CLI del workflow y sus credenciales permitidas. Jira y Linear no son necesarios.

Las tareas locales en cola sobreviven a un reinicio. Un intento local en curso se interrumpe al perder su control plane y el hijo cancela al detectar la pérdida de su propietario. No se relanza automáticamente; un reintento explícito crea otro intento. Docker y Kubernetes mantienen la adopción del runtime admitido.

En el Kanban, abre **Nueva tarea**, selecciona repositorio/workflow y escribe título e instrucciones. Frog usa tu sesión de la plataforma: no tienes que copiar ni introducir un token de API. Si no hay sesión o ha caducado, inicia sesión en Frog y vuelve al Kanban. La aceptación pone la tarea en cola; no significa que haya terminado ni que se haya publicado una PR. El token nativo independiente se reserva a scripts e integraciones externas.

## Autenticación y opciones permitidas

Los clientes externos usan `Authorization: Bearer <token-del-cliente>`. La interfaz usa automáticamente la cookie HttpOnly de la sesión de Frog; las escrituras con sesión requieren un `Origin` coincidente con la instalación. Se siguen aplicando las restricciones de scope, repositorio y workflow. No se permite el acceso anónimo. Consulta `GET /frog/tasks/options` para obtener los aliases permitidos de `repositories` y `workflows`. No se devuelven credenciales ni rutas internas de workflows. La API está deshabilitada si la instalación no ha configurado la admisión nativa.

## Crear una tarea y su primera ejecución

```sh
curl "$FROG_URL/frog/tasks" \
  -H "Authorization: Bearer $FROG_NATIVE_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: solicitud-paginacion-001' \
  --data '{"title":"Añadir paginación","instructions":"Implementa y prueba paginación en informes.","repository":"reports-service","workflow":"change"}'
```

`POST /frog/tasks` devuelve **202 Accepted** después de persistir la admisión:

```json
{"task_id":"nt_…","execution_id":"…","status":"QUEUED","attempt":1}
```

El body admite únicamente `title` (1–300 caracteres), `instructions` (1–100000), `repository` y `workflow` (1–200 cada uno). Los textos se recortan y no pueden quedar vacíos. El body completo está limitado a 128 KiB. Los aliases deben estar publicados en esa instalación; no se aceptan URLs Git, archivos de workflow, comandos, modelos, tokens ni variables de entorno arbitrarios.

`Idempotency-Key` es obligatoria para crear y reintentar: entre 1 y 128 caracteres ASCII imprimibles tras recortar extremos. Repite **la misma clave y el mismo body** si se pierde la respuesta; recibirás la misma admisión durable, sin otra tarea ni otro runtime. La misma clave con un body diferente devuelve 409. Una clave nueva es trabajo nuevo. El formulario conserva la clave cuando falla una petición y el contenido no cambia; tras recargar, un resultado incierto debe comprobarse en el tablero antes de reenviar como tarea nueva.

## Consultar, cancelar y reintentar

| Método y endpoint | Resultado |
| --- | --- |
| `GET /frog/tasks/options` | Aliases autorizados de repositorios y workflows |
| `GET /frog/tasks` | Tarjetas de ejecuciones nativas del scope/repositorios autorizados; hasta 100 actuales y 100 recientes |
| `GET /frog/tasks/{task_id}` | Tarea y su historial de intentos |
| `GET /frog/executions/{execution_id}` | Estado, workflows, validación, publicación y reportes durables |
| `GET /frog/executions/{execution_id}/logs` | Logs por paso |
| `POST /frog/executions/{execution_id}/cancel` | Solicitar cancelación de trabajo en cola o activo |
| `POST /frog/tasks/{task_id}/executions` | Nuevo intento explícito cuando el anterior es terminal; requiere clave nueva y body vacío o `{}` |

Una repetición del POST de creación no crea un nuevo intento. Repetir una clave de reintento devuelve ese mismo intento. Las listas públicas del dashboard siguen omitiendo tareas nativas; el Kanban añade las tarjetas autorizadas mediante `GET /frog/tasks` con la sesión de Frog.

## Estados, fallos y configuración

Estados de ejecución: `QUEUED`, `RUNNING`, `SUCCESS`, `FAILED`, `CANCELLED`, `INTERRUPTED`. Revisa también validación y publicación: `SUCCESS` no garantiza una PR. La publicación depende del workflow y del forge configurado; Frog no fusiona automáticamente.

| HTTP | Significado |
| --- | --- |
| 401 | Token ausente o incorrecto |
| 403 | Scope o repositorio no autorizado |
| 404 | Tarea/ejecución inexistente o API nativa deshabilitada |
| 409 | Conflicto de idempotencia o intento aún activo |
| 413 | Body superior a 128 KiB |
| 422 | Body, clave o alias inválido, o rama base inexistente |
| 503 | Admisión pausada al aplicar configuración o preflight no disponible |

Durante Aplicar, Frog espera al trabajo actual conservando sus credenciales. Una admisión nueva puede recibir 503 con `Retry-After`; reintenta con la misma clave. Este contrato conserva el límite actual de un scope nativo y un proceso/réplica de control plane. Las tareas usan los mecanismos existentes de persistencia, recuperación y limpieza por identidad de runtime.

Si la rama base no existe, el `detail` de 422 identifica la rama y el repositorio y explica qué ajuste corregir. La rama del workflow tiene prioridad sobre la del repositorio. No se admite trabajo en cola para ese fallo; tras corregir y aplicar se puede reintentar el formulario con la misma clave. Guardar el catálogo conserva una rama base explícita. Los errores Git de acceso, conexión o timeout producen un 503 de preparación seguro, sin stderr, URLs privadas ni credenciales; no afirman que haya activación pendiente. El formulario conserva sus campos y muestra el `detail` del servidor. Ante una respuesta no JSON usa un mensaje con el HTTP recibido.

El esquema JSON de creación se ofrece en esta página; cuando la API está habilitada se puede descargar su OpenAPI desde `/api/documentation/native-tasks/openapi.json`. La documentación y el esquema JSON siguen disponibles antes de configurar el servicio.


### Kubernetes/EKS

Conserva `agent_runner.backend: "kubernetes"`, su imagen, URL del control plane y bloque `kubernetes` de la instalación. Añade `native_api` y las rutas nativas como en Docker. Las credenciales de Git y del agente se referencian en `agent_runner.kubernetes.secrets`; no añadas el token nativo a esos Secrets ni a las variables del runner. El control plane mantiene una sola réplica. Tras un reinicio adopta el Job del mismo intento; cancelar desde Frog detiene ese Job. Un cambio de backend con intentos pendientes requiere restablecer su configuración original antes de recuperarlos.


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

Esta entrega usa una URL fija y el contrato `/deployment` existente. El CI o el operador siguen desplegando el SHA de la PR; Frog lo espera y verifica. No construye ni despliega la aplicación automáticamente, no recibe URLs arbitrarias de la tarea ni crea entornos por PR. La notificación de CI y los destinos efímeros quedan en EV-03 del roadmap.

El worker reconcilia publicaciones durables con una identidad de evaluación por ejecución: los reenvíos/reinicios adoptan la evaluación existente y no retienen el pod implementador. Los fallos de acceso a la PR antes de admitir la evaluación se registran y reintentan; la tarea conserva su SUCCESS y muestra que la preparación está pendiente. El plazo de disponibilidad del entorno empieza al admitir la evaluación y se conserva después del reinicio. El nuevo mecanismo cubre tareas nativas; no infiere criterios de Jira/Linear ni evalúa automáticamente cambios externos posteriores en la PR. Un nuevo intento explícito conserva los criterios y puede tener su propia evaluación.

API administrativa para el detalle integrado: `GET /api/change-evaluations/tasks/{execution_id}` y `POST` sobre la misma ruta con `?environment=candidate` para el modo manual. El body no permite sustituir criterios; las llamadas requieren la autorización administrativa existente. No se autoriza aprobar ni fusionar la PR.
