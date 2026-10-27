# H5: configuración del producto en el control plane

Decisiones del propietario, 26/10/2026: licencia MIT para el core; preparar copia pública limpia conservando intactos historial y evidencias privados. Publicar sigue sujeto a revisar el candidato concreto. Implementación: `app/product_configuration.py`, tabla `product_configuration` de `RunStore`, administración web y resolución mediante `load_configuration`. SQLite/Compose y PostgreSQL/kind están comprobados con los harnesses H5; no se modifica la configuración operativa del usuario ni AWS.

## Inventario y autoridad

Se han contrastado `config.example.json`, `config.native-api.example.json`, `.env.example`, `app/configuration.py`, carga de arranque en `app/__main__.py`, asistentes y sus escrituras en `app/web/setup.py`, consumidores de `load_configuration`, `open_run_store`, imágenes y guías local/Kubernetes. No se ha leído ni importado automáticamente la configuración operativa del usuario.

| Clase | Campos y propietario |
|---|---|
| Producto editable | Agentes/roles, modelo y endpoint, trackers/forges y endpoints, repositorios y bindings, ramas, workflows/routing, perfiles/comandos de validación, runtime de tareas/reviews, imágenes, timeouts, retención y límites funcionales. Conservan sus validadores y factories actuales. |
| Secretos editables | API keys de modelos, Jira/Linear, GitHub/Bitbucket, credenciales Git, evidencia y registros de paquetes; también URLs de índices que contienen autenticación. Se guardan cifrados. Las referencias `*_env` siguen identificando su uso; no se incluyen valores en config/spec/respuestas. |
| Arranque externo a BD | Ubicación/conexión/autenticación de la BD, clave de cifrado, credencial de administración y listener/datos necesarios para iniciar. No se aceptan desde el formulario de producto ni se importan como secretos editables. |
| Secretos administrados por despliegue | Nombres/keys de Secrets y selección de namespace/context/placement pertenecen a configuración; sus valores y kubeconfig/credenciales administrativas permanecen fuera de la BD y de los runners. No se amplía RBAC para leer Secrets. |
| Recursos locales | Directorios de datos/caché/workspace y persistencia de la clave necesitan una ubicación estable del host o volumen; no se convierten en identidad durable de un runtime remoto. |

La BD es autoridad única de los campos administrados. No habrá superposición silenciosa con `.env` o `config.json`. Una instalación existente conserva su modo legacy hasta una importación explícita; después, editar esos archivos no modifica la configuración administrada. Una instalación nueva usa SQLite automáticamente y no requiere `.env`. PostgreSQL conserva la misma capacidad mediante SQLAlchemy; no se añade otro motor.

## Alternativas y frontera elegida

Se compararon inyectar un nuevo servicio de configuración en todos los trackers/forges/runtimes y mantener la operación semántica existente `load_configuration(path)` con una resolución concreta del modo administrado. Se prefiere la segunda: conserva la pequeña interfaz de lectura ya usada y concentra autoridad/migración en el módulo propietario. El módulo de configuración delegará persistencia/cifrado a código concreto del control plane; no se añaden Protocols ni un registry de proveedores. El modo administrado se selecciona en arranque, no desde specs remotos ni ramas de dominio por proveedor.

Las operaciones del asistente seguirán componiendo y validando diccionarios mediante sus reglas actuales. La confirmación guardará configuración y cambios de secretos en **una transacción**, evitando el par actual de escrituras independientes JSON/`.env`. Omitir un secreto lo conserva; sustitución o eliminación son explícitas. Las lecturas para UI solo indican presencia. La conexión y clave se resuelven fuera de la BD; una clave ausente/incorrecta en una instalación con datos falla sin regenerarla.

La activación sustituye la composición completa de pollers/credenciales de forma coherente. Desde el 27/10/2026, `python -m app run` permanece como entrada única: una instalación vacía sirve administración; después de guardar, `/api/setup/apply` solicita el cierre ASGI y el bucle de arranque reconstruye la aplicación en el mismo proceso. `setup` se conserva como entrada explícita de administración y también puede pasar al modo operativo al aplicar. No se activan cambios dentro de workers vivos. Se comparó una recarga parcial de cada proveedor con reutilizar el cierre/arranque existente; la segunda mantiene una frontera menor y las reglas de recuperación actuales.

Aplicar exige la misma autenticación/origen que editar. Rechaza configuración inicial incompleta y tareas presentes en el registro en memoria. No incorpora un protocolo nuevo de drenaje/admisión: sigue siendo un reinicio del servicio, con las mismas limitaciones de interrupción local y recuperación remota del reinicio externo. Aplicar cuando no haya trabajo en curso. El listener deja de estar disponible brevemente; una identidad efímera por composición permite a la UI confirmar que ha vuelto la instancia nueva, sin confundir guardar con activar. El timeout de espera de UI es de 60 segundos, no cancela la activación. Ctrl+C sin solicitud de aplicar termina el programa; no genera un bucle de reinicios. Los parámetros externos de arranque siguen requiriendo el mecanismo del despliegue.

La proyección del asistente resuelve las credenciales una vez por petición y reutiliza ese resultado para todo el catálogo. No mantiene una caché global de secretos. Esto evita abrir conexiones SQL, descifrar y volver a aplicar ACL de Windows por cada referencia de cada repositorio. La edición conserva conexiones guardadas sin afirmar que se hayan vuelto a verificar; modificar endpoint/credenciales invalida únicamente la comprobación afectada. Los ajustes avanzados se consultan al abrir su panel y las listas dibujan hasta 50 coincidencias buscables sin perder selecciones.

## Importación, acceso y distribución

La importación es una operación explícita y repetible, con identidad/huella de origen: valida todo antes de confirmar, cifra credenciales y no borra archivos fuente. Repetirla no sobrescribe ediciones posteriores. Se retiran nombres reservados de arranque y se conservan referencias de Secrets externas. Solo tras verificar el estado se documenta cómo retirar credenciales de los archivos antiguos.

La administración exige autenticación mínima antes de exponerla fuera de local y protección frente a escrituras de otro origen. La credencial administrativa es distinta de tokens de modelos, API nativa y runtime. No se imprime en logs ni se reenvía al runner. La clave local y credencial de arranque se generan una vez en archivos protegidos; en Kubernetes son Secrets del control plane. Copia de seguridad/restauración conserva datos y clave originales.

Compose debe reutilizar las imágenes actuales, empaquetar control plane/frontend y permitir acceso al runner Docker. Conserva el servicio de tests. El candidato público se prepara desde paths versionados seleccionados, sin `.git`, configuración operativa, `docs_local`, datos ni evidencias privadas; se valida su instalación limpia antes de pedir publicar. El repositorio privado y su historial permanecen intactos. La revisión de licencias de dependencias conserva sus propios avisos; MIT del core no relicencia dependencias, modelos ni CLIs externos.
