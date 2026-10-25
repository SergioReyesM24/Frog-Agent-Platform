# H1-08 — Imagen de tarea por repositorio

Fecha: 25/10/2026. Base: `ad0e9b4`. Diseño A aceptado por el usuario; [decisión de workspace](../architecture/polyglot-workspace-decision.md).

## En qué consistía el hito

Permitir que un repositorio seleccione una imagen compatible del runner con sus herramientas, conservando el backend de tarea y los perfiles de pruebas existentes. El control plane fija la referencia de imagen en el spec antes de lanzar Docker/Kubernetes. No se añade motor por lenguaje ni transporte entre validadores.

Se consideró un bloque nuevo `repositories.<alias>.agent_runner.image` frente al escalar `runner_image`. Se eligió el escalar porque solo se sustituye la imagen; backend, credenciales y recursos siguen sus configuraciones globales. No se reutiliza `repositories.<alias>.runtime.image`, que pertenece al contenedor de tests de repositorio y tiene otro lifecycle.

Implementación acotada de código y pruebas por GPT-6 Luna con razonamiento alto, revisada por el agente principal. Documentación, ejemplo de imagen y comprobación Docker real por el agente principal.

## Cambios

- `AgentExecutionSpec.runner_image`, opcional para specs v2 históricos. `from_task` fija override por repositorio, fallback global o default para tareas remotas; valida referencias no vacías y sin whitespace, caracteres de control ni guion inicial. Un override explícito null es inválido. Local no selecciona imagen.
- Docker y Kubernetes usan la referencia guardada. El campo se persiste en el JSON existente, sin migración SQL ni cambio de schema version. Hay una sola constante de imagen default y validación compartida concreta, sin Protocols nuevos o modificados.
- Docker aplica límites globales configurables de CPU/memoria/PID, defaults `2`, `4g`, `256`, manteniendo los tmpfs y raíz de solo lectura. Kubernetes conserva sus requests/limits actuales.
- [Dockerfile.go](../../deploy/runners/Dockerfile.go) y [guía de imágenes por repositorio](../guides/project-runner-images.md). Setup y comandos explícitos se configuran en los perfiles existentes; no se infieren gestores ni se construye una imagen por ticket. Los resultados usan el canal durable existente; no se añade almacenamiento durable de archivos de build.

## Pruebas y revisión

Los tres módulos de selección/adaptadores pasaron: **68 tests y 25 subtests**. Incluyen precedencia entre repositorios, global/default, round-trip, valores inválidos, persistencia previa al runner, referencia de imagen en el bootstrap Docker y Job Kubernetes, fallback histórico y límites de recursos.

La validación conjunta del árbol de H1-08 y las regresiones preparadas de H1-09 ejecutó:

```powershell
.venv/Scripts/python.exe -m pytest tests/runtime tests/testing tests/architecture -q -W error::starlette.exceptions.StarletteDeprecationWarning
.venv/Scripts/python.exe -m mypy app
.venv/Scripts/python.exe -m ruff check app/runtime/agent_runner.py app/runtime/docker_runner.py app/runtime/kubernetes_runner.py app/runtime/task_input.py tests/runtime/test_agent_runner.py tests/runtime/test_docker_agent_runner.py tests/runtime/test_kubernetes_runtime.py
```

Resultado conjunto: **273 passed, 46 skipped, 37 subtests passed** en 49,46 s. Los saltos corresponden a pruebas opt-in; no se presentan como ejecutadas. Mypy: sin errores en **153 archivos**; Ruff aprobado. Log local: `docs_local/pytest-h108-runtime-2026-10-25.txt`. Revisados diff y enlaces locales.

## Docker real: comprobación limitada de la toolchain

Docker Engine 29.1.2. Se construyó `frog-agent-runner:h108-go-20261025` con el Dockerfile añadido, base local `frog-agent-runner:native-20261023` (ID `sha256:6b9d0daa639526b85d6dedca68a8722ae0a5bcfc057ff30dd7bced07cb0f5375`) y `golang:1.27.3-bookworm@sha256:972b4110ba0f47539a975c31e52c64765e1ff19f2d74469ae4a595c6676e80a5`. Imagen derivada: config ID `sha256:350c32e191c739dfca5584132dbfd029b9685a3b023b1addec508796448bf380`. Se comprobó la versión con `go version`, además de contrastar [descargas oficiales](https://go.dev/dl/?mode=json).

Se ejecutó sin red, sin credenciales ni binds, UID 10001, raíz de solo lectura, tmpfs del runner y límites 2 CPU/4 GiB/256 procesos. En un módulo temporal dentro del contenedor: test de suma con implementación incorrecta (exit 1 y aserción identificada), corrección del código, `gofmt`, `go test ./...` (exit 0) y `go build ./...` (exit 0). Go efectivo: **1.27.3 linux/amd64**; Node efectivo heredado: **20.20.2**. El contenedor fue efímero y eliminado mediante `--rm` solo en esta comprobación manual, no en el lifecycle durable de tareas.

La base local es anterior a este cambio de selección; esta prueba acredita el Dockerfile y toolchain, no el bootstrap nuevo de extremo a extremo. No ejecuta un agente real, dependencias externas, JUnit Go, PR ni review. Los goldens Node/TypeScript y Go siguen pendientes de H1-10/11. La imagen base común no se modifica ni se publica ninguna imagen en registry externo.

## Límites

Se guarda una referencia de imagen: tags mutables no fijan contenido; usar digest para reproducibilidad. Specs históricos sin campo mantienen fallback global. Reviews y acciones manuales no heredan el override por repositorio. Los archivos/caches de build son efímeros. CGO, arquitecturas distintas y dependencias privadas no se acreditan con esta prueba. Para producción se reconstruye una imagen compatible con el código Frog desplegado; una imagen arbitraria de toolchain no sirve como runner completo.
