# Cierre y endurecimiento de Agent Conversations

HEAD auditado de main: `8fe17554cdbbd3adc3e5664dd1e53de48eef4e09`.
El árbol contenía cambios concurrentes de polling, runtime y UI, conservados.

## Auditoría SQL antes de modificar código

1. El caller persiste `task_executions` antes del lanzamiento. `run_persisted_execution` llama a `ensure_agent_conversation`: una transacción inserta conversación (initial/last/active apuntan a esa execution), turn y mensaje user inicial. Un fallo revierte las tres inserciones y no se lanza el runtime.
2. El bootstrap guarda política portable y credenciales efímeras por operaciones propias. Ninguna sustituye la identidad de conversación ni su checkpoint. Si DB falla antes de launch no hay runtime; si launch sucede y falla attach, recovery usa el nombre determinista para adoptar.
3. `apply_runner_event` importa checkpoint y proyección de historial en la misma transacción: valida sobre, integridad, límites y correspondencia con execution/continuation; inserta o actualiza binario y metadata. Primero checkpoint, después historial. Si PostgreSQL falla revierte la importación, no avanza el ACK durable de evento y el supervisor preserva el runtime. El transporte sigue siendo logs, no HTTP/ACK.
4. `finish_task_execution` confirma el estado terminal que informó el runtime aunque la captura del checkpoint haya fallado; no convierte un intento terminado en RUNNING indefinido. Los errores al persistir eventos siguen pausando la observación y preservando el runtime para recovery.
5. `finalize_conversation_turn` exige execution terminal; actualiza la conversación en una transacción. Si el checkpoint está disponible, lo asocia y habilita resume. Si no, limpia el claim y elimina la referencia a estado anterior del proveedor, de modo que un follow-up nunca reusa silenciosamente una sesión desactualizada. La salida assistant de una execution fallida puede existir como salida real del agente y se muestra con el estado del turno.
6. Solo después se ejecuta cleanup y se persiste runtime_cleaned_at. Si cleanup funciona y falla su confirmación, recovery lo repite idempotentemente. Mientras cleanup siga pendiente, availability bloquea otro turno.
7. Un follow-up hace CAS en `create_conversation_turn` sobre active NULL + last/provider/checkpoint esperados. Claim, nueva task_execution QUEUED, turn y mensaje user son una transacción. La escritura CAS va primero para SQLite. Un fallo revierte todo: no queda active apuntando a una execution inexistente al confirmar. El runtime se lanza después del commit.

Las FKs existentes protegen initial execution, turns→execution/session, messages→execution/session y checkpoint→execution. La unicidad execution+role evita mensajes duplicados. CAS ya limita un turno activo por conversación. Faltan una validación explícita de coherencia sesión/execution al aceptar una continuation y cobertura negativa; no es necesario reconstruir tablas SQLite para duplicar CAS con otra restricción.

El checkpoint actual se referencia únicamente desde la transacción de finalización después de persistirlo. La API no entrega su binario. Hoy availability solo comprueba existencia/tamaño; un payload corrupto se rechaza en submit, pero GET aún puede anunciarlo disponible. Hoy no existe GC y no se registra versión real del CLI. Estos son los cambios necesarios; se conserva el resto del lifecycle.

## Resultado del endurecimiento

La inspección de SER-16 confirmó dos fallos: `RunRegistry.workflow_event` rechazaba `agent_activity` pese a tener su tratamiento, y el runner rechazó el checkpoint porque el transcript contenía una credencial registrada. El primero se corrigió admitiendo ese evento. El segundo deja la conversación no reanudable por seguridad, pero ya no deja el estado durable en RUNNING; la UI explica que debe relanzarse la tarea. El frontend de conversación ahora presenta el repositorio configurado y organiza mejor mensajes, actividad y logs.

La ejecución SER-16 existente no tiene checkpoint guardado y su CLI vivía en el contenedor terminado, así que este cambio no puede recuperar aquella sesión. El backend recuperará el runtime terminal al reiniciar el servidor, cerrará el estado y limpiará el contenedor. `npm run build` terminó correctamente; no se ejecutó la suite de pruebas.
