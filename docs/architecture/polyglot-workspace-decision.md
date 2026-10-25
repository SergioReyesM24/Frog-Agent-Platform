# H1-07 / D09 — Workspace del piloto con imagen por proyecto

Decisión del 25/10/2026. El usuario acepta la opción A de [H1-06](polyglot-execution-options.md): imagen derivada por proyecto, manteniendo la imagen común sin Go.

## Decisión para el piloto

Edición, preparación, RED/GREEN y build se ejecutan en el mismo runtime de tarea y sobre el mismo checkout. No se entrega el workspace a un segundo runtime de validación. Los cambios sin commit permanecen visibles para el agente y los perfiles de pruebas existentes; no se fuerzan commits para demostrar RED/GREEN.

Por ello no se implementa transporte de snapshots, almacenamiento de blobs ni un nuevo modelo o Protocol. D09 queda resuelta para este piloto como **sin transferencia entre runtimes**; la reconstrucción portable de cambios sin commit queda diferida hasta que exista un consumidor separado. Esto ajusta el alcance original de H1-07 al diseño aceptado y no acredita que ese transporte exista.

## Alternativas examinadas si se separa la validación

| Alternativa | Ventaja | Complejidad que no resuelve por sí sola |
|---|---|---|
| SHA base + patch completo y contenido adicional | Aprovecha Git y evita enviar archivos sin cambios | Debe incluir nuevos/eliminados, binarios y modos; definir aplicación exacta, baseline disponible y destino de enlaces. Un diff textual solo no basta |
| Archivo de contenido con manifiesto | Puede reconstruir el contenido sin aplicar patches | Debe preservar eliminaciones respecto al baseline, modos/enlaces y verificar manifiesto; mayor volumen, extracción segura y exclusión de contenido sensible |

Ninguna aporta valor al piloto actual frente a usar el mismo checkout. No se elige ni implementa una de ellas sin esa necesidad. Si se adopta B en el futuro, D09 se reabre antes de código: identidad por checksum de contenido/manifiesto, ejecución e intento, reconstrucción exacta, vínculo del resultado al snapshot, límites de tamaño, rutas seguras, permisos/enlaces/binarios admitidos, exclusión de secretos, caducidad y limpieza tras persistencia deberán quedar acordados. El manejo de enlaces y permisos entre Windows y Linux no se presume equivalente.

## Qué conserva y qué no conserva el sistema actual

`WorktreeSnapshot`, en `app/repositories/git/workspace.py`, guarda HEAD, rutas cambiadas, diff y hashes. Detecta mutaciones, incluidas huellas de enlaces, pero no conserva blobs ni contenido suficiente de archivos nuevos/binarios. No se utiliza como formato de transporte ni se cambia su contrato.

El spec durable fija el SHA inicial y la observación de la rama remota. Recovery observa/adopta el mismo contenedor o Job existente y no reconstruye su filesystem desde un hash. Si desaparece el runtime, los cambios sin commit se pierden: la ejecución se interrumpe y no se anuncia una reanudación exacta. Los commits publicados pueden continuar por el recorrido Git existente. No se añaden volúmenes compartidos, Docker-in-Docker ni acceso administrativo al worker.

H1-08 fija también la imagen elegida del intento antes del lanzamiento, para no cambiar de herramientas al variar la configuración del servidor. Los resultados se importan mediante el canal durable existente, y se conserva la protección RED/GREEN y de tests del workflow. No se crea un checksum portable ficticio para esos resultados.

## Validación y límites

Se revisaron `WorktreeSnapshot`, `AgentExecutionSpec`, input remoto, lifecycle de tareas y guías de runtimes/perfiles. Cambio documental; enlaces locales y diff comprobados, sin pruebas de comportamiento nuevas. H1-09 verifica fallos y recuperación; los goldens Node/TypeScript y Go siguen pendientes de H1-10/11. El piloto comparte entorno entre agente y tests y no ofrece el aislamiento adicional del diseño B.
