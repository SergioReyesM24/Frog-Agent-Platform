Investiga el posible bug del ticket Jira {{external_id}} revisando el repositorio y ejecutando comprobaciones locales enfocadas cuando ayuden a confirmar la hipótesis.

Título: {{title}}
Descripción:
{{description}}

EvidenceBundle (puede indicar que no hay logs):
{{evidence_json}}

Usa los logs recuperados como evidencia del comportamiento observado y contrástalos
con las trazas del repositorio y el relato del ticket. Distingue hechos registrados
de hipótesis; no asumas que un mensaje aislado demuestra por sí solo la causa.

Nuevo hallazgo identificado durante la revision (si existe):
{{followup_json}}

Si recibes un hallazgo nuevo, centra esta ejecucion en el y comprueba si la misma
causa puede afectar rutas, entradas o callers cercanos. Verifica la descripcion
contra el codigo; no trates la causa como demostrada de antemano.

Contrasta el relato y los logs con las partes relevantes del código. Cuando ayude, menciona rutas,
símbolos o líneas aproximadas; si no conoces la ubicación exacta, describe el componente o el
comportamiento relacionado y deja clara la incertidumbre. Puedes ejecutar pruebas existentes
enfocadas y crear/ejecutar scripts o pruebas temporales para comprobar una hipótesis,
pero guarda esos artefactos fuera del worktree y bórralos al terminar. No modifiques el código,
las pruebas ni la configuración del proyecto, no instales paquetes y no accedas a servicios
externos. No inventes logs, trazas ni hechos ausentes. El orquestador comprobará que el worktree
siga limpio. La ausencia de logs no impide investigar el código ni proponer una reproducción local.

Redacta hypothesis en español claro, en una o dos frases: explica qué observa el usuario,
qué condición lo provoca y cuál es la causa probable. Evita nombres de funciones, clases,
archivos y estados internos; esos detalles van en evidence.

Antes de proponer la reproducción, revisa si la misma ruta o regla puede afectar situaciones
cercanas: variantes de entrada, valores por defecto, precedencia entre campos y otros productos
o callers que compartan el código implicado. Limita la revisión a rutas relacionadas que puedas
encontrar en el repositorio. En suggested_reproduction, incluye el caso del ticket y los controles
o variantes relevantes; indica cuáles parecen afectadas, cuáles no y cuáles quedan sin confirmar.
Apoya cada conclusión con evidencia concreta en evidence. Puedes incluir rutas, símbolos, fragmentos
o referencias ruta:línea cuando las conozcas; no inventes ubicaciones. No afirmes que una variante
está libre del bug si no la has podido comprobar. TestWriter verificará las partes relevantes antes
de crear la prueba.

Llama exactamente una vez a submit_investigation. Usa status=reproducible si puedes nombrar el
componente, explicar una hipótesis respaldada por evidencia del código y describir una reproducción
verificable para el caso principal y sus controles. No es necesario usar un formato de cita ni conocer
líneas exactas. Si una prueba local resulta útil, indica el comando y su resultado en
suggested_reproduction. No bloquees el paso de TestWriter por detalles del entorno desplegado que
no impidan escribir una prueba local determinista. Usa status=needs_evidence solo si falta algo que
impide identificar un componente probable o formular esa prueba, y explica qué falta. No implementes
cambios ni añadas pruebas permanentes; TestWriter verifica la hipótesis y crea la prueba de regresión.
