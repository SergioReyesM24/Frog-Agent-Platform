# Configuración simplificada y activación desde UI

Fecha: 27/10/2026. Base revisada: `60c7425` de `main`, checkout inicialmente limpio. Alcance solicitado: selección de proyectos/filtro automático, entrada única de arranque, edición sin repetir conexiones intactas, menor complejidad visual/latencia y fallo de credenciales Bitbucket. Sin cambios de infraestructura, publicación, proveedores genéricos ni Protocols.

## Cambios y decisiones

- `run_application` mantiene un único proceso y recompone solo después del cierre ASGI. Primera instalación: administración → guardar → Empezar → workers. Edición posterior: guardar → Aplicar cambios. `setup` sigue disponible y puede pasar a operación. Ctrl+C sin aplicar termina. Legacy refresca únicamente valores de `.env` introducidos por Frog y conserva la prioridad del entorno del despliegue.
- `/api/setup/apply` y `/activation` usan la autenticación administrativa y las comprobaciones de origen existentes. Aplicar rechaza instalación administrada incompleta y ejecuciones presentes en `RunRegistry`. La identidad de composición permite distinguir la vuelta del servicio de una respuesta de la instancia anterior. La UI espera hasta 60 segundos; el timeout no cancela el reinicio. La operación reutiliza cierre/recuperación, sin introducir drenaje atómico de admisiones: se debe aplicar sin trabajo en curso. No se promete continuidad de tareas locales durante reinicios ni se modifica un spec ya admitido.
- La UI abre Proyectos y repositorios en instalaciones existentes. Conexiones guardadas no se presentan como recién verificadas; al cambiar endpoint o credenciales se invalida la comprobación correspondiente. Asociaciones existentes y catálogo se muestran plegados. Filtros/intervalos y configuración JSON quedan en opciones avanzadas. Las listas dibujan hasta 50 coincidencias; la búsqueda usa el catálogo completo y mantiene las selecciones. El JSON avanzado se solicita al abrir su panel.
- Jira Data Center: catálogo mediante `GET /rest/api/2/project`, con la autenticación Bearer ya usada por su adaptador. Modo `jql_mode=projects`: el módulo Jira valida/deduplica/ordena las claves asociadas y genera el JQL. Se recalcula también al cargar el poller, para cubrir cambios de bindings desde el JSON avanzado. Los filtros históricos conservan `custom`; el modo automático es predeterminado en nuevas configuraciones. La etiqueta de activación sigue siendo un filtro adicional. No se añaden ni se acreditan autenticación/search de Jira Cloud.
- Linear: consultas separadas de equipos/proyectos GraphQL, con paginación independiente `first/after/pageInfo`, rechazo de errores GraphQL parciales, cursores repetidos y límite explícito de 100 páginas. Mantiene API key/Bearer del proveedor. Los nombres ayudan a seleccionar IDs; la entrada manual se conserva. No utiliza JQL, no incorpora un poller universal ni cambia las reglas de binding existentes.
- `/options` resuelve el entorno editable una vez por petición y lo reutiliza por repositorio. El número de aperturas de `ProductConfiguration` desde esa proyección es constante (dos, independientemente de 500 repositorios), frente al patrón anterior de aperturas/descifrados/ACL por referencia. No hay caché global de secretos ni cambio del cifrado.
- Bitbucket: `BitbucketWorkspace` entrega `BitbucketCredentials` al adaptador específico existente. Ese adaptador realiza la única conversión a `GitCredentials`. Antes se convertía en el workspace y el adaptador intentaba acceder a `.token` en las credenciales neutrales.

APIs contrastadas con documentación primaria: [proyectos Jira Data Center](https://developer.atlassian.com/server/jira/platform/rest/v10005/api-group-project/), [GraphQL Linear](https://linear.app/developers/graphql), [paginación Linear](https://linear.app/developers/pagination). La consulta de catálogos se realiza bajo demanda, con permisos del token; no bloquea la carga inicial ni sustituye la selección explícita del usuario.

## Validación reproducible

Comandos desde la raíz, con dependencias instaladas:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/web tests/configuration tests/integrations/forges/bitbucket/test_bitbucket_review.py -vv -o faulthandler_timeout=30
.\.venv\Scripts\python.exe -m pytest tests/integrations tests/architecture -vv -o faulthandler_timeout=45
.\.venv\Scripts\python.exe -m mypy app
.\.venv\Scripts\python.exe -m scripts.validate_setup_activation
cd frontend
npm test -- src/setup.test.tsx src/RunsPage.test.tsx src/ConversationPage.test.tsx
npm run build
```

- Web/configuración/review Bitbucket: **155 passed**, **10 subtests**.
- Integraciones/arquitectura: **250 passed**, **50 subtests**, con un fallo por la firma antigua del fixture de continuación Linear (`claude_code_settings`). Se actualizó para reenviar el argumento explícito y se reforzó con aserciones de endpoint/modelo en el entorno de continuación. Revalidación completa de ese archivo: **1 passed** en 3,70 segundos. No se presenta como una repetición verde de todo el grupo; los otros 250 casos ya habían pasado. El código de producto de Linear no necesitó cambios.
- Frontend del alcance: **15 passed** en tres archivos. Incluye reapertura sin checks, invalidación de la conexión editada, modo automático y búsqueda de un repositorio fuera de las primeras 50 filas de un catálogo de 500.
- Mypy: **164 archivos sin errores**. Ruff de todos los módulos Python modificados, nuevos tests y harness: **PASS**.
- Harness real: **PASS**, dos activaciones con mismo PID, primera configuración y edición posterior, revisión activa confirmada y acciones de repositorio disponibles. Evidencia privada `docs_local/setup-apply-smoke-d395ca1b/{result.json,server.log}`. El harness usa BD/HTTP/proceso reales y un catálogo sintético; termina únicamente su hijo. No clona repositorios ni llama a modelos/trackers/forges.
- Regresión Bitbucket: adaptador real + `git credential fill` local, sin transporte externo, comprueba usuario/contraseña en el entorno y la respuesta del helper. El resto de pruebas de Bitbucket conserva sus comprobaciones existentes.
- Vista de navegador con catálogo sintético, conexiones guardadas y descubrimiento Jira simulado: sin errores JavaScript; nombres de proyectos recibidos y edición disponible sin checks repetidos. Capturas privadas `docs_local/setup-simplification-{light,dark}.png`. Se inspeccionó el diseño compacto en claro. No acredita acceso a las cuentas reales del usuario.

La primera ejecución ampliada conjunta se interrumpió al no tener progreso suficientemente detallado en la salida redirigida; no se presenta como un pase. Se separaron los grupos y se activó el diagnóstico de timeout. Los resultados completos por grupo se registran en `docs_local/setup-suite-diagnostic.txt` y `docs_local/setup-integrations-diagnostic.txt`; la corrección del fixture en `docs_local/setup-linear-revalidation.txt`. Los logs de fallo se conservan privados: las representaciones de mocks pueden contener entorno heredado y no deben publicarse como evidencia sin sanitizar.

La compilación del cambio se hizo desde una copia con fuentes seleccionadas y blobs de la base, para no incorporar cambios concurrentes ajenos en `PlatformApp`, fondo visual, CSS global ni sus pruebas. Esos cambios se conservan en el checkout. No se modifica la configuración operativa del usuario ni se usan sus credenciales para la validación.

## Copia exportada para el propietario

Commit de implementación: `38081738c7072f3eee5e29e6dbcfe703eeb17bb8`, subido a `main`. Exportación de 391 archivos seleccionados más manifest desde blobs de ese commit. La copia conserva las fuentes/estáticos de esta implementación y excluye el trabajo visual concurrente sin commit, historial, configuración operativa y evidencias privadas.

Desde la raíz de esa copia se ejecutaron los archivos `tests/web/test_setup_activation.py`, `tests/web/test_project_discovery.py`, `tests/web/test_pointer_glow.py`, `tests/integrations/forges/bitbucket/test_bitbucket_workspace.py` y `tests/integrations/trackers/linear/test_linear_composition.py`: **19 passed en 11,29 segundos**. Incluye el test del fondo original que no estaba en el checkout concurrente, comprobando la coherencia de la exportación. Evidencia privada: `docs_local/setup-export-validation.txt`.

ZIP: [frog-0.1.0-alpha.1-setup-unified.zip](https://github.com/SergioReyesM24/Prueba-codex/blob/codex/frog-onboarding-alpha-1/frog-0.1.0-alpha.1-setup-unified.zip), rama privada `codex/frog-onboarding-alpha-1` de `Prueba-codex`. Tamaño: **2.495.453 bytes**. SHA-256: `0d2c3aae83d711486574a9494fd43c23a5158ccccd1d1f3a2368bb8b2944cacf`. Blob remoto leído y hash verificado: **PASS**. `main` del repositorio de pruebas permanece intacto. Sin release ni publicación de la alpha. Recibo privado: `docs_local/setup-unified-upload.txt`.
