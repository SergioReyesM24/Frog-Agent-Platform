# Aceptación local de la configuración y auditoría de activación

## Confirmación del propietario

El 27/10/2026 el propietario da por completada la comprobación de configuración con el ZIP compartido y aclara que ha probado la aplicación en local, sin Docker ni Kubernetes. Se registra como completada esa comprobación humana. La última candidata compartida es `frog-0.1.0-alpha.1-setup-visual.zip`, fuente `a46d70eb7606e4907a20dab490d644f538f00959`, SHA-256 `d9c5cbeec935abc3f31f9ede836d2d5ba76291fc348f098ade071f33491286e3`.

La confirmación no identifica el modo de almacenamiento (administrado/legacy), los cambios concretos que exigieron reinicio, ni una duración o recorrido ticket → PR. No se inventan esos datos. H5-06 conserva pendiente su medición específica; la validación de configuración local sí queda aceptada. No se infiere una validación humana Docker/Kubernetes, publicación de la alpha ni autorización de infraestructura.

## Resultado de la auditoría

La sensación de que algunos cambios exigen reiniciar tiene fundamento en el código actual, independientemente del runtime elegido:

1. En modo administrado, `ProductConfiguration.save` guarda una revisión editable. `configuration()` entrega `active_configuration`; el asistente lee `editable_configuration()`. `restart_required` compara las revisiones. Incluso un consumidor que vuelva a llamar a `load_configuration` recibe la revisión activa, no el borrador guardado.
2. `activate()` se llama desde `initialize_product_configuration` al arrancar la composición. Sustituye la revisión activa y el entorno de credenciales. No hay activación en caliente por campo.
3. `/api/setup/apply` solicita `server.should_exit`. `run_application` espera el cierre ASGI, vuelve a inicializar y crea otra aplicación y sus workers en el mismo proceso. El comando único elimina el relanzamiento manual, pero conserva el reinicio interno y la breve interrupción del listener.
4. Agentes/modelos/endpoints, credenciales, trackers/forges, proyectos/repositorios, JQL, intervalos, perfiles y runtimes administrados quedan pendientes hasta Aplicar. Que las tareas usen procesos locales no cambia ese mecanismo. Cambios de base de datos, ubicación de datos, clave, token administrativo o listener pertenecen al entorno de arranque y requieren relanzar con esos valores externos.
5. Probar conexiones y descubrir proyectos/repositorios utiliza los datos del formulario o la configuración editable. Puede tener éxito antes de aplicar y no demuestra que los pollers vivos ya utilicen esos datos. Tema, filtros de búsqueda y apertura de paneles son cambios del navegador y no requieren reiniciar el backend.
6. En legacy, `load_configuration` vuelve a leer el JSON, pero los pollers y conexiones ya compuestos conservan sus valores. Las rutas de edición de repositorios y guardado del asistente llaman a `repository_actions.reload_configuration` únicamente en legacy; esa recarga específica explica que algunas operaciones cambien sin un reinicio global. No garantiza la activación uniforme de todos los ajustes.

Fuentes revisadas: `app/configuration.py`, `app/product_configuration.py`, `app/__main__.py`, `app/web/setup.py`, `app/repositories/actions.py`, `app/web/configuration_admin.py`, `frontend/src/setup.tsx` y `frontend/src/PlatformApp.tsx`, además de arquitectura y guía de configuración. No se accedió a la configuración operativa ni se reinició la instalación del propietario.

## Comprobación reproducible

```powershell
.\.venv\Scripts\python.exe -m pytest tests/configuration/test_product_configuration.py::test_active_configuration_is_stable_until_restart_and_removed_credentials_do_not_reappear tests/web/test_configuration_admin.py::test_managed_form_saves_to_database_without_env_and_requires_restart tests/web/test_setup_activation.py -q --tb=short
```

Resultado: **8 passed en 10,93 segundos**. Comprueban revisión guardada frente a activa, credenciales retiradas tras activación, paso del asistente a operación, solicitud de recomposición, autenticación/origen, bloqueo ante trabajo registrado y recarga de credenciales legacy conservando el entorno del despliegue. Evidencia privada: `docs_local/configuration-activation-audit-tests.txt`.

Esta auditoría no implementa recarga en caliente. El siguiente cambio de producto debe separar los ajustes que pueden fijarse para nuevas ejecuciones de la actualización de conexiones/pollers y de los parámetros de arranque, preservando la configuración de las ejecuciones admitidas y la recuperación de trabajo. Se registra como mejora pendiente, sin introducir un gestor genérico ni un Protocol.
