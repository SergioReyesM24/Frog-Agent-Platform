# Evaluación de cambios mediante un agente y un navegador

Acuerdo de producto del **31/10/2026**. Describe el objetivo y el primer ensayo
solicitado; no certifica una implementación ni una ejecución ya realizada.
Plan de aceptación: [laboratorio conversacional en Kubernetes](../guides/conversational-laboratory.md).

## Objetivo y caso de uso

Frog recibe una tarea (por ejemplo, una incidencia de Jira), encarga a un agente
el cambio y publica una PR. Después evalúa el comportamiento de la aplicación
desplegada para esa revisión usando otro trabajo de agente con herramientas de
navegador. El evaluador conoce la tarea, sus criterios de aceptación y el cambio;
actúa como un usuario y entrega un informe con evidencias por criterio.

El caso empresarial que motiva esta capacidad es una aplicación conversacional:
recoge campos mediante diálogo y renderiza componentes interactivos dentro del
chat. Evaluar exige escribir, pulsar opciones, comprobar datos y seguir el flujo
de negocio a través del front. El acceso real pasa por autenticación y API Gateway.
Esa integración corporativa se estudiará después del laboratorio propio.

El agente evaluador puede usar Codex, Claude Code u otro CLI que se integre
efectivamente con las herramientas necesarias. Esto es un objetivo de producto,
no una afirmación de compatibilidad validada con todos ellos. Empezar con un CLI
y modelo ya configurados, y registrar exactamente la combinación ensayada.

## Disparador, despliegue y evaluación

No se fija que aprobar una PR sea siempre el disparador. Son decisiones separadas:

| Decisión | Opciones según instalación |
|---|---|
| Cuándo solicitar evaluación | Creación/actualización de PR, aprobación humana o acción manual |
| Quién despliega | CI/CD existente, operador que aporta un entorno o una operación concreta configurada |
| Cuándo puede empezar el navegador | Entorno accesible, listo y vinculado al SHA esperado |
| Qué hacer con un resultado favorable | Informe, condición de revisión o aprobación automática expresamente configurada |

No implementar todas las variantes para el primer ensayo. En la empresa, la rama
ya dispara un entorno efímero y Frog debería aprovecharlo. En el laboratorio se
preparará una operación concreta para construir y desplegar el commit generado.
La coordinación automática de esa operación es trabajo pendiente; una ejecución
manual debe identificarse como tal y no acredita automatización de extremo a extremo.

Se compararon exigir que Frog despliegue cualquier aplicación y separar la
solicitud de evaluación de la obtención de un entorno listo. Se elige lo segundo:
permite reutilizar infraestructura existente sin crear un framework de despliegue.
El acuerdo inicial no definió nuevos Protocols, interfaces de proveedor ni contratos de API.

## Entorno de aplicación y entorno del evaluador

```mermaid
flowchart TD
    F[Frog: coordinación y estado durable] --> I[Job implementador: CLI y Git]
    I --> P[PR y commit candidato]
    P --> D[Operación de build y despliegue]
    D --> A[Aplicación efímera: front y backend]
    F --> E[Job evaluador: CLI y herramientas de navegador]
    E --> B[Navegador real]
    B -->|URL del entorno| A
    E --> R[Informe y evidencias por criterio]
    R --> F
```

El navegador abre el front desplegado para la PR. No necesita otra copia local
del front dentro del Job. CLI y navegador pueden convivir en el mismo Pod; un
proceso o contenedor auxiliar es una elección a validar, no un requisito del
dominio. El CLI por sí solo no aporta navegación: hay que suministrar navegador,
dependencias y herramientas, y acreditar su uso por el agente dentro de Kubernetes.

La URL debe ser accesible desde la red del navegador y utilizar el recorrido de
acceso relevante para la aplicación. Un port-forward del ordenador del operador
no proporciona automáticamente acceso al Job. En el laboratorio puede bastar
un Service interno; en la empresa habrá que verificar dominios, gateway y login.

El control plane conserva identidades, intentos, resultados y publicación.
El implementador recibe Git y credenciales del modelo necesarias. El evaluador
recibe acceso de prueba a la aplicación y al modelo, sin escritura Git para la
evaluación. Las credenciales de despliegue y administración Kubernetes permanecen
fuera de ambos agentes. Se mantienen las [fronteras runtime](agent-runner.md).

## Identidad, criterios y veredicto

Cada evaluación debe vincular tarea, repositorio, PR, SHA completo, entorno,
imagen desplegada, ejecución del evaluador y versión de criterios/herramientas.
Verificar la revisión antes y después del recorrido; si la URL sirve otro commit
o cambia durante el intento, el resultado no acredita el candidato. Conservar
evidencia del sistema de despliegue además del SHA declarado por la aplicación.

Los criterios se fijan antes del ensayo y permanecen fuera del alcance de edición
del implementador. El evaluador puede decidir cómo explorar, pero no redefinir
qué significa resolver la tarea. Un criterio ambiguo o sin evidencia suficiente
requiere revisión; no debe convertirse en aprobado por la confianza del agente.

Combinar comprobaciones objetivas (campos, componentes, valores, transiciones)
con juicio semántico cuando el diálogo lo requiera. Registrar modelo, instrucciones,
rúbrica y variabilidad; no exigir coincidencia literal de una respuesta conversacional
si el requisito es su significado. Una explicación convincente del agente no
sustituye la evidencia observable. Medir resultados frente a casos etiquetados y
revisión humana antes de adoptar aprobación automática.

Separar cumplimiento funcional, incumplimiento funcional, fallo de infraestructura,
timeout e inconcluso. Login fallido, navegador sin acceso o despliegue no disponible
no justifican por sí solos una corrección del código de negocio. Comparar baseline
y candidato cuando aporte evidencia; no es obligatorio duplicar cada recorrido.

El informe conserva resultado por criterio, acciones realizadas, esperado/observado,
capturas o trazas pertinentes, revisión, limitaciones, duración y coste disponible.
Proteger sesiones y tokens; redactar secretos en evidencias, definir acceso,
retención y límites antes de ejecutar. Importar los resultados durables antes de
limpiar el Job. Publicación y reintentos deben ser idempotentes, según AGENTS.md.

## Corrección acotada y aprobación

Si hay incumplimiento funcional, devolver las evidencias al implementador,
actualizar la misma PR, desplegar el nuevo SHA y evaluar de nuevo con los mismos
criterios. No elegir solo el mejor intento ni ocultar los fallos anteriores.

El usuario solicita un límite configurable con ejemplo de tres intentos. Para el
primer ensayo se propone **tres ciclos completos en total**, contando el cambio
inicial y hasta dos correcciones; fijar ese cómputo explícitamente en la configuración
del ensayo antes de ejecutarlo. El contador y los plazos no se reinician al
reiniciar Frog ni al repetir una petición. Los reintentos de infraestructura
necesitan su propio límite y presupuesto; no deben producir ciclos ilimitados.

Al cumplir los criterios, aplicar la política configurada: informar o aprobar la
PR. Aprobación humana, aprobación automática y merge son decisiones diferentes;
no se autoriza auto-merge por este diseño. Una nueva revisión invalida la vigencia
del resultado anterior y exige la comprobación/revisión que determine la política.
Frog debe verificar el HEAD actual antes de publicar o aprobar, también en retries.

Al agotar el límite, detener la tarea afectada, conservar PR e historial y solicitar
intervención humana mediante su resultado. No detener otras tareas ni toda la
instalación. Cancelación y recovery no pueden duplicar PRs, efectos de negocio,
despliegues o publicaciones; usar datos y referencias aislados por intento.

## Estado actual y trabajo pendiente

### Primera entrada manual en producto (01/11/2026)

La [guía de evaluaciones de cambios](../guides/change-evaluations.md) describe la
entrada desde Repositorios y su contrato concreto. Se compararon un runtime
separado para evaluaciones y reutilizar las acciones de repositorio. Se elige
reutilizar su cola, preparación Git, ejecución de solo lectura, logs y recovery,
con una admisión de evaluación propia e inmutable. Esto evita duplicar lifecycle
y no introduce ningún Protocol, cliente universal ni framework de despliegue.

`app/evaluations` posee criterios, resultado funcional, espera del entorno,
vigencia e historia; `RepositoryActions` posee la ejecución del agente. Los
adaptadores de forge conservan su interpretación de la PR. El worker verifica el
entorno antes/después, y el control plane valida de nuevo la estructura antes de
importar su resultado. El contexto del repositorio/PR se trata como evidencia
no fiable y no puede redefinir las instrucciones ni los criterios fijados.

La aceptación concreta y sus límites se registran en
[el informe del 01/11](../validation/change-evaluations-2026-11-01.md). No equiparar
la presencia del código ni las pruebas simuladas con una aceptación de runtime.

La [demo H4](demo-evaluation.md) acredita su suite HTTP concreta. El
[laboratorio de pedidos](orders-laboratory.md) acredita corrección real mediante
agente, PR, despliegue EKS y evaluación HTTP externa. Su revisión visual fue hecha
por el operador; no acredita un evaluador autónomo con navegador dentro de un Job.
Ambos conservan su política informativa e historia de aceptación.

La [ejecución del 31/10](../validation/conversational-laboratory-2026-10-31.md)
acredita ahora la aplicación creada mediante Frog, el ticket de cambio y la
evaluación por otro agente con Chromium dentro de un Job EKS. La imagen derivada
añade Playwright Python; el agente lo usa desde comandos, sin un nuevo servidor
MCP ni un nuevo Protocol. El informe final incluye ocho CHAT y dos comprobaciones
suplementarias favorables, con limitaciones e intentos incompletos conservados.

El prototipo del 31/10 usaba tipos de análisis propios para ejecutar y guardar la evaluación:
eran acciones de repositorio con reporte, no un modelo general de evaluación ni
un estado funcional tipado. SUCCESS indica que terminó el agente, no que el
producto haya pasado. El operador coordinó despliegues, disparos y feedback,
incluido un segundo commit generado por Frog sobre la misma PR de cambio.

La entrada manual del 01/11 añade admisión durable, espera del entorno y
resultado funcional estructurado. Quedan pendientes los disparadores automáticos,
el despliegue coordinado, el bucle automático acotado y sus pruebas de
cancelación/reinicio/agotamiento. También hace falta mejorar la fiabilidad de los
guiones del evaluador: hubo esperas incorrectas y errores de API de Playwright que
el agente corrigió y dejó registrados. La primera evaluación candidata no recibió
el ticket completo; la revisión humana identificó una omisión de alcance que se
incorporó expresamente a la evaluación final. No se estima precisión ni se habilita
aprobación automática con este ensayo. No reutilizar
las tablas o allowlists de la demo de suma como contrato general. Elegir el
camino de entrada compatible con Kubernetes. Desde el 02/11 la API nativa admite
Kubernetes; su aceptación de creación de tareas no acredita la automatización de evaluación.

La siguiente aceptación es el laboratorio propio; no cierra el piloto empresarial,
ni acredita SSO, API Gateway corporativo, todos los CLIs o aprobación automática.


## Entrega integrada del 03/11: tareas nativas y entorno fijo

Se comparó encadenar evaluación dentro del callback de publicación y reconciliar el resultado durable desde el worker de evaluaciones. Se elige reconciliar: un fallo de forge/evaluación no retiene el Job implementador ni cambia el resultado de implementación. El spec de la tarea conserva criterios, contexto y política elegida antes de ejecutar; el worker busca publicaciones exitosas con esa política y usa una identidad determinista por ejecución. Un reinicio vuelve a encontrar el trabajo sin otro dispatcher, tabla de tareas ni Protocol.

La primera integración cubre tareas nativas, PR publicada por Frog y URL fija configurada por repositorio. Los eventos externos de actualización de PR, URLs dinámicas y la notificación de CI se incorporan en EV-03. El modo manual sigue disponible. Las políticas se configuran en `repositories.<alias>.evaluation.automation` con `trigger: manual|pull_request` y el nombre de `environment`; no hay auto-approve ni auto-merge. Cambiar configuración no aplica retroactivamente automatización a tareas antiguas. Los criterios se aportan al crear la tarea y no se reconstruyen desde la respuesta del implementador.


## EV-03: recibos de despliegue del CI

Se comparó exigir `/deployment` a cada aplicación con aceptar la identidad declarada por el pipeline autorizado. Se añade un modo CI por entorno: el pipeline envía PR, SHA, URL, digest de imagen, identificador y caducidad usando una credencial exclusiva del repositorio/entorno. La URL debe coincidir exactamente con una plantilla administrativa que solo sustituye `{pull_request}` y `{head_sha}`. El modo fijo conserva su comprobación HTTP de SHA.

El CI es la autoridad de identidad en este modo: Frog no deduce el SHA de HTML ni verifica por sí mismo el contenido de la imagen. La recepción autentica y persiste un recibo inmutable; un replay con contenido diferente se rechaza. Publicar otro despliegue sobre la misma URL del mismo entorno invalida el recibo anterior. Los recibos caducan y una evaluación no puede quedar vigente si su despliegue fue sustituido o caducó. No se acepta una URL desde las instrucciones del implementador.

La evaluación puede admitirse antes de la notificación, con estado WAITING_FOR_DEPLOYMENT y deadline durable. La instantánea de admisión conserva la política y el PR/SHA; una resolución guardada mediante CAS fija una sola URL/imagen/recibo antes de encolar. El bootstrap del runner contiene solo la identidad resuelta, sin configuración ni credencial del CI. La recepción de despliegues reutiliza el worker y la persistencia de evaluaciones; no se crea otro dispatcher, proveedor genérico ni Protocol.

## EV-04: primera entrega de capturas durables

Se comparó introducir un almacén de objetos con guardar PNG pequeños en la misma
BD que sus referencias. Se elige SQL para esta entrega acotada: una implementación
concreta `ScreenshotStore`, mediante SQLAlchemy, con los límites por evaluación
abajo. Evita coordinar archivos locales con SQL o añadir credenciales/servicios
para poder usar la función. No se añade un Protocol ni un backend S3 hipotético.
La aceptación de PostgreSQL/EKS y el almacenamiento de objetos siguen pendientes.

La política `environment.evidence` queda fijada en la admisión. Por compatibilidad
está deshabilitada por defecto; se activa por entorno desde el formulario. El
runner entrega al agente un helper Python Playwright síncrono en un directorio
temporal fuera de Git. `capture(page, criterion_id, label)` captura el viewport
con máscaras de contraseñas, `[data-frog-private]`, `[data-sensitive]` y selectores
configurados. Usa datos sintéticos. El helper ayuda a ocultar campos, pero un
agente que controla el navegador no permite garantizar redacción de todos los
píxeles ni demostrar que una imagen no fue fabricada. La calidad requiere revisión.

El recolector importa archivos también cuando el workflow falla. Docker y
Kubernetes transportan cada PNG mediante `evaluation_screenshot` en el canal
ordenado existente, antes del resultado terminal. El control plane comprueba
ejecución/spec, política, criterio, base64, PNG/CRC, dimensiones y presupuesto.
Elimina metadatos PNG auxiliares y rechaza imágenes animadas. Guarda bytes y
referencia con identidad por ejecución/criterio/descripción/hash. Solo persiste
metadatos en el evento durable, nunca el base64. Si la imagen se guarda y falla
el evento, el replay adopta la imagen existente sin ampliar su caducidad. Local
usa el mismo recolector/almacén; no pasa rutas locales a runtimes remotos.

Límites: 30 PNG, 512 KiB por PNG, 8 MiB en total por evaluación, hasta 4096 por
lado y ocho millones de píxeles. Retención configurable de 1–30 días (7 por
defecto), contando desde la primera importación. El worker retira los bytes
caducados, conserva metadatos históricos y las lecturas rechazan inmediatamente
el contenido caducado con 410, aunque el purgador no esté activo. Los frames en
logs temporales del runtime desaparecen con su cleanup; no se presenta esta
retención lógica como borrado seguro de backups, páginas libres de SQLite o logs
de infraestructura externos.

Con capturas habilitadas, cada criterio con PASS o FAIL necesita una imagen
vigente al importar el resultado. INCONCLUSIVE puede carecer de ella si no pudo
abrirse el navegador; se conserva la explicación textual. El informe histórico
no cambia de veredicto porque luego caduque una captura. API y galería exigen la
misma administración autenticada que las evaluaciones. No hay URLs públicas.

Quedan fuera de esta primera entrega las trazas ZIP/HAR de Playwright: contienen
tráfico/estado de sesión y necesitan su propia política de filtrado, presupuesto
y retención. Los logs textuales existentes continúan disponibles. Las capturas
durables se aceptan en [el registro del 04/11](../validation/visual-evidence-2026-11-04.md).
