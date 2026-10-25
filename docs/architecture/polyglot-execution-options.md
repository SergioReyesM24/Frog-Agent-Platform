# H1-06 — Entorno de proyecto para Node/TypeScript y Go

Fecha: 25/10/2026. Piloto confirmado en [H1-05](polyglot-pilot.md). El usuario acepta la opción A, imagen derivada por proyecto. El alcance de workspace queda registrado en [H1-07 / D09](polyglot-workspace-decision.md).

## Necesidad y estado actual

El agente debe editar un proyecto, preparar dependencias y ejecutar sus tests/build. Go debe funcionar sin incorporarlo al runner común. Esto no exige por sí mismo separar el proceso del agente y los tests en dos runtimes.

La inspección del código y las guías encuentra:

- `Dockerfile.runner` incluye Python, Node y los CLI; no Go. Una imagen arbitraria de Go no contiene el bootstrap ni los componentes Frog necesarios para ejecutar una tarea completa.
- `RemoteTaskSettings.image` es global. `DockerAgentRunner.launch` y `KubernetesAgentRunner.launch` la utilizan para crear el runtime. No existe selección de imagen del agente por repositorio.
- `RemoteTaskInput` conserva comandos y perfiles, pero fuerza `repository_runtime.mode = local` y omite `repositories.<alias>.runtime`. Local significa ejecutar dentro del proceso/entorno del worker remoto, no volver al host del control plane.
- `RepositoryRuntime` ofrece preparación y tests; su implementación Docker requiere un daemon y bind mounts accesibles desde el proceso que la invoca. No representa un servicio de validación remota. Reenviar ese bloque al worker no basta y no justifica montar `docker.sock`.
- `JUnitCommandProfile` admite preparación explícita y comandos con `{junit_report}` y `{test_paths}`. Go no queda integrado solo por instalar su compilador: hay que configurar generación JUnit, selección de paquetes/tests y clasificación RED/GREEN con evidencia. Los errores de compilación/setup no son un RED válido.
- `WorktreeSnapshot` contiene HEAD, diff y hashes de archivos cambiados para detectar mutaciones; no transporta el contenido de archivos nuevos ni un workspace reconstruible.

Fuentes locales: [runtimes](agent-runner.md), [Docker de repositorio](../guides/docker-repositories.md), [perfiles](../guides/repository-test-profiles.md), [input remoto](../../app/runtime/task_input.py), [runtime de repositorio](../../app/repositories/runtime.py), [perfil JUnit](../../app/testing/profiles.py), [snapshot Git](../../app/repositories/git/workspace.py).

## Dos diseños concretos

| Aspecto | A — Imagen del runner derivada por proyecto | B — Validación separada, coordinada por el control plane |
|---|---|---|
| Imagen | Deriva de una versión compatible y fijada del runner Frog; añade Go y las herramientas del proyecto. La imagen común permanece igual | El agente usa la imagen común; un contenedor/Job de validación usa la toolchain del proyecto |
| Edición | El CLI puede invocar `gofmt`, compilador y tests sobre su workspace | El CLI no dispone de Go localmente. Para usar herramientas necesita operaciones remotas adicionales; ejecutar tests aparte no aporta LSP ni formateo al editor |
| Dependencias | Setup explícito del perfil dentro del mismo runtime, con lockfiles y presupuesto; herramientas preinstaladas en imagen cuando corresponda | Setup explícito dentro del validador; cachés y dependencias viven allí, con su propio presupuesto |
| Workspace | Agente, RED/GREEN y build ven el mismo checkout y cambios sin commit | Cada validación necesita contenido inmutable reconstruible, incluidos archivos nuevos/eliminados y cambios binarios; no basta un SHA |
| Aislamiento | Un contenedor/Job por tarea; agente y tests comparten credenciales accesibles y recursos del runtime | Credenciales y recursos separables; el validador puede recibir solo contenido y acceso mínimo a dependencias |
| Cancelación y recovery | Reutiliza el lifecycle de la tarea. Se debe fijar imagen/configuración para que un retry no cambie entorno | Hay que coordinar tarea y validaciones pendientes/activas; adoptar en vez de duplicar, conservar resultados y cancelar ambos |
| Resultados y limpieza | Perfiles y eventos existentes; resultado durable antes de cleanup del runtime. Sin entrega de workspace a un segundo runtime | Resultado asociado a checksum de snapshot, ejecución e intento; persistir antes de limpiar Job, contenido y artefactos |
| Coste de mantenimiento | Construir/publicar imágenes compatibles del proyecto y seleccionar imagen por repositorio | Transporte de contenido, almacenamiento temporal, autorización, endpoints, lifecycle adicional y correlación de resultados |

Ambos diseños mantienen el control plane como dueño de la persistencia y publicación. Ninguno requiere DB, tracker, kubeconfig, socket Docker ni credenciales administrativas en el agente. B no vuelve seguro por sí solo el código del repositorio: también requiere límites y configuración explícita del validador.

## Recomendación para este piloto

**A, imagen derivada por proyecto**, por su interfaz menor y porque cubre edición con herramientas y validación sobre los mismos cambios sin commit. No hay una necesidad confirmada de separar tests del proceso del agente ni de alojar repositorios que prohíban esas imágenes. B queda justificado si el piloto exige ese aislamiento, imágenes de validación independientes o herramientas que no puedan coexistir con el runner Frog.

Para un solo repositorio ya se puede seleccionar globalmente `agent_runner.image`; eso no acredita selección por repositorio ni soporte polyglot concurrente. H1-08 debe resolver esa selección explícita, fijar el entorno del intento y cubrir recuperación sin cambiar el comportamiento por lenguaje. La configuración de imagen debe venir del administrador del repositorio, no de instrucciones del agente. No se propone generar Dockerfiles ni construir imágenes arbitrarias desde el worker.

Reutilizar `TaskRuntimeBackend` para el lifecycle completo y los perfiles para setup/tests. No ampliar `RepositoryRuntime` con lifecycle de Jobs ni introducir un servicio genérico de ejecución para este piloto. No se crea ni modifica un Protocol en H1-06.

## Acuerdo necesario y efecto sobre D09

Antes de H1-08 debe acordarse A o B. Si se elige A, H1-07 debe registrar expresamente por qué no se transporta el workspace entre validadores durante este piloto y qué alcance de D09 se difiere; no debe fingir que `WorktreeSnapshot` es portable ni construir un subsistema de snapshots sin consumidor. El SHA inicial y los límites de recovery existentes siguen vigentes: un runtime perdido no conserva cambios sin commit.

Si se elige B, H1-07 debe resolver el transporte completo antes de código: SHA + patch/contenido adicional frente a archivo de contenido, integridad, rutas, permisos/enlaces, secretos, límites/caducidad y vínculo exacto de resultados. No se aprueba de antemano un modelo ni un nuevo protocolo.

## Validación de H1-06

Comparación basada en lectura de contratos, implementaciones y guías actuales, con inspección acotada de GPT-6 Luna con razonamiento alto y revisión del agente principal. Sin cambios de producción, dependencias ni infraestructura; no se ejecutan modelos externos ni APIs de proveedores. No se ejecutan tests de comportamiento por este cambio documental. Los goldens y soporte real siguen pendientes de H1-10/11.
