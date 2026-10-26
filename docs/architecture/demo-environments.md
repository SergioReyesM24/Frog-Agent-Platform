# H3: entorno demo observado por SHA

Decisión del 26/10/2026: consumir una URL aportada de una aplicación demo local controlada. No existe acceso confirmado a una pipeline corporativa. Se compararon observar la URL y disparar un despliegue: observar satisface H3 sin añadir credenciales, efectos de despliegue ni contratos de proveedores. No se introduce ningún Protocol. H4 (evaluar comportamiento) y H5 (configuración persistente desde UI) siguen pendientes.

## Propiedad y fronteras

El operador ejecuta `examples/h3-demo/server.py` desde un checkout Git limpio y detached del commit elegido. La demo calcula su SHA desde ese checkout al arrancar, exige limpieza y vuelve a comprobar HEAD/limpieza en cada consulta. No recibe el SHA esperado como argumento ni devuelve la rama como prueba. El único recurso es un proceso local en `127.0.0.1`; no hay AWS, contenedores, secretos, build ni pipeline.

`app.environments.DemoEnvironmentObserver` es una integración concreta de polling del control plane. No ejecuta comandos de aplicación, no crea runtimes y no reutiliza el runtime de agentes como si fuera un despliegue de producto. Solo consume HTTP. `RunStore` conserva la admisión y la observación en su misma base SQLAlchemy. La demo no conoce ni recibe credenciales de BD, trackers, Git o agentes.

El propietario declarado en `cleanup_owner` detiene el proceso y elimina el checkout cuando termina o caduca. Frog **no destruye** el entorno observado. La caducidad retira su validez, no equivale a una confirmación de borrado. El harness reproducible es propietario de sus recursos y los elimina en `finally`, también si una assertion falla. Si se mata forzosamente el harness, el operador debe retirar el proceso y el worktree temporal `frog-h3-*` que creó.

## Contrato concreto

La solicitud fija repositorio neutral, SHA Git SHA-1 completo de 40 caracteres minúsculos, endpoint exacto, responsable de limpieza, timeout y TTL. Se identifica cada intento con un ID estable elegido por el operador; otro intento requiere otro ID explícito. No se resuelven ramas ni tags durante el polling. El SHA debe venir del commit candidato publicado (por ejemplo `result_commit_sha` de la ejecución), nunca del HEAD móvil de una rama. La demo de este hito utiliza un commit del propio repositorio de Frog.

La respuesta de `GET /deployment` es un objeto JSON acotado a 4096 bytes:

```json
{"ready": true, "commit_sha": "0123456789012345678901234567890123456789"}
```

Se exige HTTP 200, SHA completo coincidente y booleano `ready=true` en **la misma respuesta**. `ready=false` permite esperar. SHA ausente, abreviado, una rama/tag, JSON inválido, cuerpo excesivo o readiness de tipo incorrecto provocan fallo cerrado. Un SHA completo distinto se conserva como observado y falla con `SHA_MISMATCH`. HTTP 502/503/504 o fallo de transporte son disponibilidad transitoria hasta timeout. Otros estados HTTP fallan como revisión no verificable.

La allowlist de esta primera integración solo admite `http://127.0.0.1:<puerto>/deployment`, sin usuario, password, query ni fragmento. Se desactivan proxies de entorno, redirects y compresión. La demo no tiene autenticación: loopback y acceso del operador local son su frontera; no se publica ni se expone a otros hosts. No hay callbacks ni, por tanto, credenciales o validación de callbacks. Otro cliente con red privada, TLS o autenticación necesita concretar su integración; no puede simplemente ampliar esta allowlist sin revisar confianza y acceso.

## Estado y recuperación

La tabla aditiva `environment_observations` guarda ID único, solicitud inmutable, snapshot y versión. El snapshot incluye SHA desplegado observado, estado, razón, fechas UTC Unix de creación/última comprobación y plazos absolutos. Los datos se admiten antes del primer GET. El esquema usa la inicialización existente de `RunStore`; no altera filas históricas de tareas.

| Estado | Significado y transición |
|---|---|
| `PREPARING` | Admitido; puede esperar readiness/disponibilidad hasta el deadline original. |
| `READY` | Última comprobación accesible, lista y con SHA coincidente; una nueva consulta vuelve a verificarla. |
| `FAILED` | Discordancia, respuesta no verificable o pérdida de disponibilidad/readiness después de READY. Terminal. |
| `TIMED_OUT` | No llegó a READY dentro del plazo original. Terminal. |
| `EXPIRED` | Se alcanzó el TTL del intento. Terminal. Tiene prioridad si ambos plazos vencieron antes de observar. |

TTL y timeout se cuentan desde la admisión; reiniciar o repetir la solicitud no los renueva. Se comprueban antes y después de HTTP. HTTP tiene un presupuesto corto (máximo 2 segundos por probe), límite de cuerpo y límite de tiempo de lectura incluso si el servidor entrega bytes continuamente. Una petición ya bloqueada en transporte puede tardar hasta su timeout de I/O en devolver el control; nunca se acepta READY después del plazo absoluto.

Los estados terminales no se reabren con una respuesta posterior. READY se vuelve a verificar al consultar: cambiar la revisión detrás de una URL invalida el intento. Los plazos se materializan al ejecutar `check` o el comando de consulta; **no hay servicio periódico añadido al lifespan ni expiración SQL automática**. Una lectura SQL histórica de READY no es una autorización vigente: cualquier consumidor futuro debe comprobar expiración y volver a verificar mediante `check` antes de acreditar el entorno. H3 acredita una observación en un instante, no disponibilidad continua ni inmutabilidad futura del proceso.

Repetir ID/solicitud devuelve el mismo intento; ID con otra solicitud se rechaza. La restricción primaria resuelve admisiones simultáneas y las escrituras de observación comparan versión para que un resultado anterior no sobrescriba una invalidación. No se habilita operación distribuida del control plane: sigue vigente una réplica. Si HTTP tiene éxito y falla la confirmación SQL, el retry repite solo una lectura del mismo endpoint; no existe una operación de despliegue que pueda duplicarse. El comando se puede relanzar con la misma BD e ID, incluso sin el JSON original. No crea otro proceso ni reanuda un intento terminal.

## Límite de confianza

La correspondencia revisión/proceso está acreditada para **esta demo controlada**, cuyo código de reporte se ejecuta desde el checkout limpio y detached. No es una atestación criptográfica frente a un servidor malicioso ni protege contra modificaciones del intérprete o dependencias del host. El nombre de repositorio identifica el contexto declarado por el operador; HTTP no demuestra por sí mismo la procedencia de cualquier repositorio. No permite acreditar imágenes Docker, una pipeline corporativa ni una aplicación arbitraria que se limite a afirmar un SHA. Ese caso requiere evidencia del sistema real antes de compartir un contrato.

Uso y reproducción: [guía H3](../guides/demo-environments.md).
