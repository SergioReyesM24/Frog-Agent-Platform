# Tipos de análisis propios y ramas descubiertas — 29/10/2026

## Recorrido y fronteras

`/repositories` permite descubrir ramas publicadas del repositorio seleccionado, elegir una y crear/editar/eliminar tipos propios con nombre, instrucciones, agente configurado y timeout. Se reutilizan `GitWorkspace`, `RepositoryActions`, `RepositoryActionStore` y los runtimes existentes. Sin nuevos Protocols, proveedores ni tablas. La definición común y los overrides siguen en SQL; los trabajos guardan su propia instantánea.

Se compararon un catálogo separado y las plantillas existentes; se amplían estas últimas. El formato remoto conserva los tipos incluidos y añade identidades cerradas `custom-<32 hex>`. Un análisis propio tiene el mismo acceso de solo lectura. La eliminación transaccional conserva jobs e informes; pueden solicitarse correcciones desde un informe histórico.

La admisión fija el SHA antes de guardar/encolar; Git debe verificar la rama. La deduplicación de trabajo activo considera repositorio, tipo y rama. Avanzar la rama o editar/eliminar una definición después no cambia una ejecución admitida. La consulta de ramas usa Git y credenciales existentes, bajo demanda por repositorio y con timeout de 30 segundos; no requiere APIs de forge ni carga todos los repositorios al abrir la página. Los cambios y lanzamientos usan la administración existente y protección de origen para cookies.

## Validación

- Tests de repositorios/ramas/recuperación/arquitectura: la primera corrida conjunta obtuvo 66 PASS, 4 subtests PASS y un fallo en el nuevo fixture administrativo (token sintético inferior al mínimo de 32 caracteres). Se corrigió el fixture sin alterar validación de producto; el test de autenticación/origen pasó después. La ejecución final del módulo de acciones completo obtuvo 21 PASS.
- Pruebas del worker de análisis con tipos incluidos y propios: 2 PASS, Git y worktrees reales y agente sintético; sin llamadas a modelos ni publicación externa.
- Frontend completo: 56 PASS en 10 archivos. Incluye descubrir/seleccionar rama, payload de lanzamiento, crear/editar/eliminar tipo y conservación de informes. TypeScript/Vite build PASS.
- Mypy: PASS en 166 archivos usando el entorno `.venv` del repositorio. Ruff de archivos afectados conserva solo las tres capturas BLE001 previas de `actions.py`; no se silencian reglas.
- Chrome real, servicio y Git temporales: creación, recarga y eliminación de tipo, selección de rama y editor móvil sin overflow ni errores JS. Sin lanzar agentes. Capturas privadas en `docs_local/custom-actions-{branches,editor,mobile}.png`; harness en `docs_local/preview_custom_actions.py` y `check_custom_actions.cjs`. El servicio temporal fue detenido.
- Diff revisado y `git diff --check` PASS; se conservan los cambios previos del checkout.

## Instalación local

Runner reconstruido: `frog-agent-runner:local-20261029-analysis-types`, identidad `sha256:2ac23c7ab4975e74be33f08a07055bac1931726a9a80cd22f3c75cfe35db8707`. Se comprobó dentro del contenedor el contrato de análisis propios. Configuración SQL revisión 5 activada. Se verificó ausencia de trabajo activo y se reinició el backend para cargar el código. `/health` devuelve `ok`; el endpoint de ramas devolvió 14 heads reales de `Prueba-codex` en GitHub.

No se lanzó trabajo real, no se creó ninguna PR, no se llamó a modelos ni AWS. El ensayo del proveedor real fue GitHub; Bitbucket conserva Git/credenciales compartidas pero no se presenta un ensayo real nuevo contra una instancia Bitbucket. No acredita publicación alpha ni otro hito del roadmap.


## Ajuste de controles tras feedback

Los seis análisis incluidos y los propios muestran `Editar tipo` desde su tarjeta. Para los incluidos se edita la plantilla común existente (instrucciones/agente/timeout), conservando su identidad y nombre. Solo los tipos propios ofrecen eliminación, visible directamente en la tarjeta y también en el editor, siempre con confirmación. El backend conserva el rechazo de borrado de tipos incluidos. No se modificó el backend en este ajuste.

Frontend dirigido: 6 PASS. TypeScript/Vite build PASS. Chrome con Git/SQL sintéticos: siete tarjetas editables, edición de código muerto guardada, eliminación confirmada del tipo de prueba y seis tarjetas incluidas conservadas, sin errores JS ni agentes ejecutados. No se borró la categoría creada por el propietario. Assets recompilados para el servidor local; basta recargar `/repositories`.


## Editor único

Se retira el panel `Prompts y agentes` y las tarjetas pasan a mostrar `Editar`. El editor reúne plantilla común, personalización por repositorio y restauración de valores heredados; los tipos propios conservan edición de nombre en la definición común. El acceso `Configurar correcciones desde informes` conserva la edición de correcciones sin añadir otra tarjeta de análisis. Se elimina el estado y los handlers del antiguo formulario. No se modifica el backend ni la persistencia.

Frontend dirigido: 7 PASS; TypeScript/Vite build PASS. Chrome con SQL/Git temporales: panel duplicado ausente, siete botones `Editar`, personalización persistida tras recarga y herencia restaurada desde el editor; móvil sin overflow ni errores JS. Sin agentes ni cambios a los tipos reales del propietario. Assets actualizados en el servidor local; no requiere reinicio.


## Correcciones con valores fijos

Por petición del propietario se retira el acceso a configurar correcciones. La operación conserva el prompt incluido, timeout de 30 minutos y selección del rol implementer/respaldo configurado existente. Para nuevas admisiones no se leen overrides comunes ni por repositorio de correcciones; sus filas históricas no se eliminan y los trabajos ya admitidos conservan su instantánea. La escritura de plantillas de correcciones se rechaza en el servicio, incluida la restauración vía API, y el catálogo editable omite esa operación. Los análisis siguen siendo editables y la solicitud explícita de PR desde un informe continúa disponible.

Validación: 3 pruebas dirigidas de correcciones PASS (incluida fila legacy y rechazo HTTP), 8 de frontend PASS, mypy PASS en 166 archivos, TypeScript/Vite build y diff check PASS. Instancia local reiniciada sin trabajo activo; health y exclusión de correcciones del catálogo editable comprobadas. Sin nuevos Protocols, agentes reales ni PRs creadas.


## Consolidación para candidata del 29/10

Antes de subir los diffs: 72 pruebas dirigidas de repositorios, runtime remoto, API/documentación y arquitectura PASS; frontend completo 59 PASS en 10 archivos; mypy PASS en 166 fuentes; build TypeScript/Vite PASS. Ruff de los módulos nuevos/modificados comprobados PASS, con las tres capturas BLE001 previas de `actions.py` documentadas y conservadas. Diff revisado y staged diff check PASS. Escaneo de valores de secretos conocidos de la instalación en todos los blobs añadidos/modificados: sin coincidencias; configuración operativa y datos ignorados fuera del commit.

La exportación limpia incluye ahora la guía de acciones por repositorio y actualiza la guía pública a `/frog/`, conservando aliases heredados. El ZIP se prepara a partir de blobs del commit y su manifest, sin historial privado, credenciales, directorios de datos ni evidencia local. La entrega sigue siendo una candidata privada en rama de Prueba-codex; no autoriza publicación alpha ni una release.
