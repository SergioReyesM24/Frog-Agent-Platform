# Formulario lateral y diagnóstico de arranque Docker

28/10/2026. Revisión del intento nativo `ce1523f1-c959-41b4-81fe-5111dbfd7dcc`: FAILED, unos 305 segundos, sin workflows/logs/eventos durables, validación NOT_RUN y publicación NOT_PUSHED. El contenedor ya estaba limpiado; no se puede recuperar de él el traceback exacto.

Se confirmó que la configuración activa heredada apuntaba ambos runners a `http://host.docker.internal:8080`, mientras Frog estaba escuchando en 8000. La descarga de entrada tiene un límite predeterminado de 300 segundos, coherente con la duración del intento y la ausencia de eventos. Es el diagnóstico del fallo previo al workflow; no se atribuye al modelo ni a las instrucciones de crear un archivo.

Se guardó una copia privada de los ajustes y se corrigieron ambas URLs a 8000 en la BD. Aplicación en caliente: revisión 3 activa, sin otros borradores previos, sin crear tareas. Una consulta HTTP desde la imagen Docker configurada al puerto 8000 devolvió salud OK. No se relanzó la tarea ni se alteró su historial.

Docker ahora conserva un diagnóstico acotado y redactado del stderr cuando termina con error antes de emitir un mensaje de fallo propio; si no hay stderr, conserva el código de salida. Se mantiene la recuperación cuando falla la lectura de logs y se respetan errores ya presentes como OOM. Esto evita cerrar futuros fallos de bootstrap con error vacío tras retirar el contenedor.

El formulario del Kanban se sustituye por un panel lateral modal con título/instrucciones, selectores y acciones en el pie. No desplaza el tablero. Se cierra tras 202, restaura el scroll y conserva el borrador al cancelar o fallar la admisión. Escape cierra primero un selector abierto y después el panel. Las opciones buscables se dibujan dentro de la capa modal para seguir siendo interactivas. La idempotencia y sesión de Frog se conservan; no hay cambios de contrato ni Protocols nuevos.

Validación:

- **48 pruebas frontend PASS**, TypeScript/build Vite PASS. Se cubren borrador tras fallo/cierre, cierre tras aceptación, limpieza de scroll, selectores dentro del dialog y Escape.
- **66 pruebas runtime/API nativa PASS, 22 subtests PASS**, incluidos stderr redactado y fallback de código de salida. Mypy: 166 fuentes sin errores; Ruff del runtime PASS.
- Chrome real, servidor/servicio sintéticos: posición del tablero antes/después idéntica, selección dentro de modal, Escape, borrador conservado, cierre tras admisión, móvil 390 px sin desbordamiento y sin errores JavaScript. Capturas clara/oscura/móvil inspeccionadas en `docs_local/task-drawer-*.png`. Ningún agente real ejecutado en este smoke.

Evidencia privada: `docs_local/task-drawer-{tests-final,runtime-tests,mypy}.txt`, `docs_local/check_task_drawer.cjs` y copia protegida `docs_local/runner-endpoints-before-*.json`. No se distribuye configuración operativa ni se crean recursos AWS.
