# H4: aceptación HTTP determinista de la demo

Decisión del 26/10/2026: ampliar la demo controlada de H3 con suma de enteros y evaluar HTTP. Se compararon un comando concreto y un framework de evaluadores: un comando cubre el caso real con menor interfaz. No se añaden Protocols. Se reutilizan `RunStore`, el observador H3, su lectura HTTP acotada y `ReviewSource`/`ReviewPublisherPort` existentes para comentarios de PR. No se usa el runtime de agentes como entorno de aplicación.

## Suite y política fijadas antes del ensayo

`demo-sum-v1` contiene cuatro casos: `(2,3)=5`, `(0,0)=0`, `(-2,-3)=-5` y `(-2,3)=1`. Solo usa enteros sintéticos, sin datos personales, credenciales ni contenido corporativo. Una repetición por caso, cuatro peticiones funcionales, máximo diez segundos desde la admisión durable y timeout de I/O máximo de dos segundos por petición. Se exige 4/4 para PASS. El hash de suite cubre versión, casos, repeticiones, presupuesto, umbral y política; cualquier cambio requiere otra versión.

La política es siempre **informativa**: no concede aprobación, bloquea merge, cambia el workflow ni automatiza un merge. No se necesita juicio semántico para una suma; H4-07 se resuelve como no requerido, sin inventar un LLM judge. Adoptar una política bloqueante requeriría un corpus representativo y decisión posterior del propietario, no los tres fixtures de esta demo.

## Admisión y ejecución

`python -m app.demo_evaluation` recibe BD, ID de evaluación e ID de observación. La observación durable aporta repositorio, endpoint y SHA esperado; el cliente no introduce otra URL o credenciales. La evaluación se admite antes de HTTP, con ID único y solicitud inmutable. La tabla aditiva `demo_evaluations` guarda esa solicitud, creación UTC y resultado. Un mismo ID con otro entorno/suite se rechaza. Un resultado final no se sobrescribe ni vuelve a ejecutar; un reintento tras fallo de confirmación SQL repite solo GET del mismo intento y conserva el plazo original. Una actualización condicional impide sobrescribir un resultado ya confirmado por otro observador. Sigue vigente la restricción de una réplica.

El comando exige H3 READY, comprueba SHA y readiness en **cada respuesta funcional**, y vuelve a verificar H3 después. Una revisión no verificable o un entorno invalidado nunca produce PASS, aunque las assertions coincidan. La allowlist loopback, rechazo de redirects/proxies/compresión, límite de 4096 bytes y límite de lectura continua pertenecen a la función concreta `read_demo_json` compartida con H3, sin duplicar reglas de transporte.

| Resultado | Significado |
|---|---|
| PASS | Cuatro assertions correctas, misma revisión verificable y dentro de plazo. |
| FUNCTIONAL_FAILURE | Respuesta válida y revisión correcta, pero falla al menos una assertion. |
| INFRASTRUCTURE_FAILURE | Transporte/estado HTTP impide completar las peticiones funcionales. |
| TIMEOUT | Agotado el presupuesto durable o timeout HTTP. |
| INCONCLUSIVE | Entorno no listo, revisión/readiness no verificable, respuesta inválida o entorno invalidado. |

El resultado conserva suite/hash, repositorio, entorno, intento, SHA, razón cerrada, duración, hora y hasta cuatro assertions con ID y enteros acotados. No se guardan cuerpos, cabeceras, excepciones ni logs de la aplicación. El tamaño de evidencia está acotado por ese esquema fijo. Los registros de auditoría e idempotencia se conservan sin caducidad automática, como los de admisión nativa; la retención a largo plazo requiere mantenimiento administrativo de la BD y su backup. Los listados devuelven como máximo 100 registros recientes; ese límite de consulta no elimina historial.

## Consulta y publicación

`/evaluations` presenta el resumen histórico y enlaces a `/api/evaluations/{id}`. Las rutas son solo de lectura y restringidas al cliente loopback real de ASGI, sin confiar en `X-Forwarded-For`. El despliegue de una UI remota autenticada queda en H5; no publicar estas rutas mediante un proxy que convierta usuarios remotos en loopback. Los valores se escapan antes de HTML. La caducidad se proyecta con el TTL original, y la página nunca presenta el resultado como aprobación vigente.

Un replay del comando devuelve el resultado histórico por SHA; no certifica disponibilidad actual. Antes de otra evaluación se requiere un intento nuevo y una observación válida. Como en H3, un registro PASS antiguo no demuestra que la URL siga sirviendo la misma aplicación.

La publicación a PR es una operación explícita en el control plane. El CLI concreto de GitHub recibe referencias a token de entorno, repositorio, PR y URL del dashboard; no entrega credenciales a la demo. La regla compartida obtiene un snapshot fresco en **cada retry**, exige coincidencia de repositorio y valida el snapshot mediante el proveedor. Usa un marcador estable por evaluación y `upsert_comment` existente. Si HEAD difiere del SHA evaluado, actualiza el resumen a STALE; no reutiliza un PASS como aprobación de otro HEAD. No se emiten reviews de aprobación ni estados de CI bloqueantes. No hay supervisor de publicación continua: se refresca al ejecutar la operación. Un fallo tras escritura remota se recupera leyendo/adoptando el comentario con el mismo marcador. La demo no tiene issue de tracker; no se fabrica uno ni se envían comentarios a Jira/Linear.

## Comparación y límites

Baseline y candidate solo son comparables con repositorio, hash de suite y configuración idénticos, y ambas evaluaciones completas PASS/FUNCTIONAL_FAILURE. Otra suite se rechaza; timeout, infraestructura o inconcluso producen comparación INCONCLUSIVE. Aumentar casos aprobados es IMPROVEMENT; disminuirlos, REGRESSION; el mismo número, UNCHANGED. No hay tolerancia ni selección del mejor retry.

El harness usa tres repositorios Git temporales con commits distintos: baseline recorta operandos negativos (2/4), candidate suma correctamente (4/4), regresión resta (1/4). Son variantes etiquetadas y controladas, no cambios producidos por un modelo ni medición estadística del piloto. Demuestran detección de mejora/regresión mediante aplicación y HTTP reales. Los recuentos cero de falsos positivos/negativos solo describen esos tres ejemplos; no estiman precisión para producción. El propietario del harness limpia sus procesos y repositorios en `finally`. No se usa AWS.
