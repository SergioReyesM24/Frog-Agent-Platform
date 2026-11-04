# Plan del laboratorio conversacional en Kubernetes

Solicitud del **31/10/2026**. Estado: **primer recorrido real ejecutado en EKS;
automatización durable del ciclo pendiente**. Diseño general:
[evaluación con agente y navegador](../architecture/browser-evaluation.md).
[Ejecuciones, resultados y límites](../validation/conversational-laboratory-2026-10-31.md).
Esta guía conserva los hitos del plan y los componentes concretos utilizados.

## Recorrido solicitado

Usar Frog para encargar a un agente la creación de una aplicación de prueba en un
repositorio independiente. La aplicación debe tener un chat conversacional que
renderice componentes interactivos y recoja datos tanto por texto como por clics.
Desplegarla en Kubernetes. Crear después un ticket con un cambio de negocio;
Frog modifica el código, publica una PR, se despliega su revisión y un agente
evalúa el resultado utilizando el front desde un navegador en Kubernetes.

La creación inicial también debe pasar por Frog: una aplicación escrita por el
operador fuera de Frog no cumple esta parte del ensayo. Se pueden preparar el
repositorio vacío, permisos y configuración como bootstrap, documentando esas
intervenciones. No confundir una conversación con el agente programador de Frog
con el chat de negocio que tendrá la aplicación generada.

Al abrir el plan no se habían fijado stack, repositorio ni escenario de negocio;
la preparación siguiente concreta esos datos para el ensayo propio.
Azure es la opción ofrecida por el usuario para las respuestas de la aplicación;
registrar modelo/deployment y endpoint efectivamente utilizados.
Las credenciales del chat de prueba son distintas en responsabilidad de las que
utiliza el agente implementador/evaluador, aunque puedan compartir proveedor.

**Preparación del 31/10/2026:** se concreta el ensayo con Python 3.12 y front
HTML/CSS/JavaScript del mismo origen, repositorio privado
`SergioReyesM24/frog-conversation-lab` y solicitudes de compra sintéticas.
La [aceptación v1](../labs/conversational-acceptance-v1.md) fija la aplicación
inicial (justificación desde 10 unidades) y el ticket posterior (desde 5).
El bootstrap del repositorio contiene solo especificación; la aplicación debe
generarla Frog. Azure Responses está accesible con la configuración existente;
no equivale a haber validado todavía el chat de la aplicación.

La entrada inicial usa análisis propio → corrección → PR mediante las acciones
de repositorio ya compatibles con EKS. Esta elección no amplía la API nativa ni
convierte esas acciones en un coordinador automático de evaluaciones.

La imagen [Dockerfile.browser](../../deploy/runners/Dockerfile.browser) deriva
del runner Frog y añade Playwright Python 1.64.1 y Chromium. El agente puede
utilizar su API desde comandos Python; no se presupone un nuevo servidor MCP.
El [manifiesto del laboratorio](../../deploy/labs/conversation.yaml) declara
namespace, cuota y red. El [despliegue concreto](../../scripts/conversation_lab_deploy.py)
construye por SHA y publica por digest, con un Secret Azure provisionado aparte.
Estos son componentes preparatorios; consultar la aceptación real antes de
dar por acreditados LC-02–09.

## Autenticación simplificada del laboratorio

El front enviará automáticamente un token al backend. Preparar un mecanismo
concreto de sesión de prueba, mismo origen cuando sea práctico, con validación
del token en los endpoints de negocio. El evaluador debe utilizar el front para
que ese recorrido ocurra realmente. Comprobar que sin token o con token inválido
el backend rechaza el acceso y que el recorrido normal del navegador funciona.

El token accesible al navegador es una credencial de prueba de alcance limitado;
este mecanismo no representa protección de producción. No colocar claves Azure
ni credenciales de Frog en el bundle, prompt, repositorio o informes. Si se usa
Azure, el backend de la aplicación recibe la clave mediante un Secret dedicado
y llama al modelo; el navegador solo accede a la aplicación. Registrar errores,
plazos y límites de llamadas/coste sin revelar valores secretos.

SSO, MFA, API Gateway y reproducción de la autenticación de la empresa quedan
fuera de este ensayo. Su adaptación se decidirá después de acreditar el recorrido.

## Escenario de negocio propuesto para concretar el ensayo

Como ejemplo, un asistente de solicitudes recoge tipo, cantidad y fecha mediante
diálogo, tarjetas de opciones y formulario de confirmación. La regla se ejecuta
en backend con resultados verificables; el modelo conduce la conversación y
propone componentes de un catálogo validado, sin decidir libremente la regla.
El front renderiza componentes definidos, no HTML arbitrario devuelto por el modelo.

Un ticket podría cambiar el umbral que obliga a pedir un campo adicional. El
evaluador probaría debajo del umbral, en el límite y por encima; escribiría en el
chat, pulsaría las opciones y confirmaría los datos. Esto es una propuesta para
seleccionar al preparar la prueba, no un requisito empresarial ya confirmado.
Fijar valores, transiciones y criterios antes de generar la aplicación y el ticket.

## Hitos de ejecución

| ID | Hito | Criterio de aceptación |
|---|---|---|
| LC-01 | Preparar repositorio, tarea inicial, escenario y acceso al modelo | Instrucciones y criterios versionados; secretos configurados sin exponerlos; vía de entrada Frog compatible con EKS identificada |
| LC-02 | Generar la aplicación mediante Frog y un Job implementador | Ejecución real CLI/modelo, pruebas, commit y PR trazables; intervenciones manuales registradas |
| LC-03 | Construir y desplegar la aplicación en Kubernetes | Imagen por digest, SHA verificado, chat funcional con respuestas reales y componentes pulsables; token validado |
| LC-04 | Dar navegador al agente evaluador dentro de Kubernetes | El propio agente abre la URL, conversa, pulsa un componente y entrega evidencia durable; no lo sustituye el navegador del operador |
| LC-05 | Fijar y ejecutar aceptación del comportamiento inicial | Criterios por recorrido y casos límite; modelo/rúbrica/presupuesto registrados; contraste humano del informe |
| LC-06 | Crear ticket de cambio y obtener PR mediante Frog | El agente modifica la aplicación existente; misma trazabilidad desde tarea a commit, sin editar a mano la solución |
| LC-07 | Desplegar y evaluar el commit de la PR | Espera a la revisión correcta; evaluación desde el front con resultado por criterio y evidencias; nuevo HEAD invalida resultado anterior |
| LC-08 | Conectar corrección automática acotada | Fallo funcional alimenta otro intento sobre la misma PR; contador durable y límite explícito; redespliegue y reevaluación del nuevo SHA |
| LC-09 | Acreditar límites, fallos, recuperación y limpieza | Caso favorable, incumplimiento y agotamiento del límite; fallo de acceso separado; sin duplicados tras retry/reinicio; artefactos preservados |

**Avance acreditado del 31/10:** LC-01–04 y LC-06/07 ejecutados con Git,
CLI/modelo, aplicación y Jobs EKS reales. LC-05 produjo un baseline desfavorable,
un primer candidato con ocho CHAT positivos y una revisión final que incorpora
el ticket completo y HUMAN-01/02. Hubo contraste humano y corrección de una
etiqueta que no cubría el primer prompt. Se conservan las limitaciones del agente;
no es calibración de precisión para producción.

**Avance del 01/11:** la [entrada manual de evaluación desde Repositorios](change-evaluations.md) guarda PR/SHA, tarea, criterios y entorno, espera la revisión desplegada y conserva resultado funcional e historial. El despliegue continúa siendo externo. La aceptación y sus límites están en [el informe de la entrega](../validation/change-evaluations-2026-11-01.md).

LC-08 sigue **pendiente dentro de Frog**: este ensayo tuvo dos implementaciones
del ticket, pero los comandos y feedback los coordinó el operador. El contador
externo de evidencia no sustituye estado durable del producto. LC-09 es parcial:
se comprobaron fallos reales, comentarios sin duplicados y limpieza de Jobs,
pero no agotamiento/cancelación/reinicio de un coordinador automático aún ausente.

El repositorio mantiene PR #1 como aplicación inicial y PR #3 como cambio sobre
ella, ambas en borrador. El commit final es
`e72d6ccb4a50e7ab5a732ab83a88fcc97a96f22e`. La PR auxiliar #4 contiene la segunda
corrección generada por Frog; el operador hizo fast-forward de la rama de #3 a
ese commit, por lo que GitHub marcó #4 como integrada en esa rama. No se actualizó
main ni se activó auto-merge del producto.

Los hitos LC-02, LC-04 y LC-06 requieren agentes reales ejecutados mediante Frog
en Kubernetes. Un prototipo manual puede reducir incertidumbre, pero no cierra
el hito correspondiente. Si la capacidad falta, implementarla y aceptarla sin
presentar un script externo como coordinación nativa de Frog.

Para LC-08 usar como propuesta tres ciclos en total (inicial más dos correcciones),
confirmando el cómputo al fijar el ensayo. Separar límite de ciclos, timeout de
despliegue, presupuesto del navegador y reintentos de infraestructura. No introducir
un defecto oculto para garantizar iteraciones: si el agente resuelve al primer
intento, conservar ese éxito y usar un caso adicional etiquetado para acreditar
el límite. No atribuir una regresión manual al agente.

Empezar con informes y revisión humana. La aprobación automática es una capacidad
deseada según política del cliente, con calibración y aceptación propias; no se
activa por tener un primer recorrido favorable. El merge queda separado.

## Evidencia y operación

Antes de operar, leer [entornos reales](real-environments.md) y las guías EKS
enlazadas allí. Usar exclusivamente `frog-dev` en `eu-west-1`, confirmar el clúster
real, kubeconfig dedicado y contexto explícito. Separar recursos, datos y
credenciales del laboratorio de instalaciones del operador y otros proyectos.
No se necesita crear un clúster adicional si el autorizado está disponible.

Conservar por ensayo: instrucciones/criterios y versiones, tarea y ejecuciones
de Frog, CLI/modelo y herramientas de navegador, commits y estado dirty de Frog,
PR y HEAD, imágenes por digest deseado/observado, despliegue y revisión de la
aplicación, intentos, resultado por criterio, capturas/trazas redactadas,
duración/coste disponible y cualquier intervención manual. Identificar la imagen
del runner realmente utilizada, no solo la última construida.

Verificar desde el Job el acceso al front, al backend a través del navegador y
al proveedor del modelo. Ajustar red, memoria y escritura temporal del navegador
sin repartir credenciales de administración a los agentes. Usar datos sintéticos
aislados por intento; revisar también escritorio/móvil, carga y errores como
aceptación de la aplicación, sin confundir esos controles con el veredicto del agente.

Probar también token inválido, modelo no disponible, entorno no listo, cambio de
SHA y reinicio durante el flujo. Un bloqueo de acceso no debe producir un falso
fallo de negocio ni una corrección automática injustificada. Las afirmaciones de
soporte local/Docker/EKS deben limitarse a los backends realmente aceptados según
AGENTS.md; este plan prioriza el recorrido completo en Kubernetes.

Guardar aceptación fechada en `docs/validation/` solo después de ejecutar;
evidencia sensible bajo `docs_local/` ignorado y respaldado. Importar resultados
antes de limpiar Jobs/entornos. Retirar únicamente recursos propios y declarar
qué permanece activo. Destruir el clúster pertenece a la operación de infraestructura,
no a la limpieza automática de una evaluación.

## Condición de cierre

El laboratorio estará acreditado cuando una aplicación generada por Frog funcione
en Kubernetes, un ticket origine su cambio mediante Frog y un agente evaluador en
Kubernetes compruebe el nuevo comportamiento usando el chat y sus componentes.
La coordinación y el bucle solo se declaran automáticos si se ejecutan así, con
límites y resultados durables comprobados. Se conservarán las limitaciones de
modelo, plataforma, autenticación y criterio de evaluación observadas.

El laboratorio de pedidos previo conserva su aceptación HTTP; no sirve como
evidencia de este nuevo recorrido. El piloto empresarial y su autenticación son
el siguiente alcance, después de revisar los resultados de este laboratorio.
