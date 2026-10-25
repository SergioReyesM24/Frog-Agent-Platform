# Imagen del agente por repositorio

Las tareas remotas pueden usar una imagen Frog derivada que contenga las herramientas del proyecto. El backend sigue siendo global (`agent_runner.backend`); `repositories.<alias>.runner_image` sustituye únicamente la imagen de esa tarea, tanto para Docker como para Kubernetes.

```json
{
  "agent_runner": {
    "backend": "docker",
    "image": "registry.example.test/frog/runner:release",
    "cpus": 2,
    "memory": "4g",
    "pids_limit": 256,
    "timeout_seconds": 7200
  },
  "repositories": {
    "web": {
      "runner_image": "registry.example.test/team/web-runner:release"
    },
    "service-go": {
      "runner_image": "registry.example.test/team/go-runner:release"
    }
  }
}
```

Es un fragmento: se conservan URL, rama, credenciales, rutas y comandos de cada repositorio. Para fijar también el contenido utiliza referencias `registry/repository@sha256:<digest>` reales en lugar de tags mutables. Se guarda la referencia elegida, no se resuelve un tag contra el registry durante admisión. Cambiar el contenido de un tag puede cambiar herramientas aunque su texto sea idéntico.

## Selección y persistencia

Al preparar una ejecución se elige `runner_image` del repositorio, después `agent_runner.image` y finalmente el default existente. La referencia queda dentro de `AgentExecutionSpec` antes del lanzamiento. Docker/Kubernetes usan esa referencia guardada, aunque cambie la configuración del servidor. Los specs v2 históricos sin ese campo conservan el fallback global; no se migran ni se reescriben sus filas.

Un retry explícito de una tarea nativa crea un intento nuevo y puede seleccionar una imagen nueva; la ejecución anterior conserva la suya. Una continuación de conversación conserva la imagen del spec inicial. Recovery adopta el runtime existente: cambiar la imagen configurada no autoriza a reemplazarlo ni a reconstruir sus cambios sin commit. El backend/namespace original debe seguir disponible.

Esta selección cubre tareas Jira, Linear y nativas. No cambia las imágenes ni contratos independientes de reviews y acciones manuales. La configuración procede del administrador; no se aceptan imágenes elegidas por el agente mediante instrucciones del ticket. El modo local no lanza una imagen.

## Construir una imagen Go derivada

[Dockerfile.go](../../deploy/runners/Dockerfile.go) copia una toolchain Go en una imagen compatible del runner Frog. No modifica `Dockerfile.runner` ni instala Go en la imagen común. El default Go se fija por digest; el runner base debe construirse con la versión Frog que despliega el servidor. Ajusta versión/arquitectura al proyecto.

```powershell
docker build -f Dockerfile.runner -t frog-agent-runner:project-base .
docker build --build-arg RUNNER_IMAGE=frog-agent-runner:project-base -f deploy/runners/Dockerfile.go -t team-go-runner:release deploy/runners
```

Para despliegue, publica la imagen en tu registry y configura su digest. No se construye por ticket ni se acepta una imagen Go arbitraria sin Python, CLI y bootstrap Frog. El ejemplo conserva usuario `runner`, entrypoint y componentes de la imagen base. Usa caches en `/tmp` y temporales ejecutables en `/workspace`; fija `GOTOOLCHAIN=local` para no descargar otra toolchain automáticamente. El ejemplo usa `CGO_ENABLED=0`: proyectos con CGO requieren sus bibliotecas y una imagen adaptada, aún sin evidencia en este piloto.

La versión Go del ejemplo se contrastó con [descargas oficiales de Go](https://go.dev/dl/?mode=json); la validación registra la imagen y versión efectivamente usadas. No se anuncia soporte para versiones arbitrarias.

## Setup, comandos y dependencias

Reutiliza [perfiles de pruebas](repository-test-profiles.md). `repository_profile.prepare_command` declara argv de setup, por ejemplo `npm ci` para el lockfile Node o `go mod download` con `go.mod`/`go.sum`. No se infieren gestores ni se instalan herramientas en el host. Dependencias privadas requieren configuración mínima explícita; no se reenvían tokens de tracker, DB ni acceso administrativo.

Para bugs, el comando configurado debe aceptar `{junit_report}` y `{test_paths}` y producir JUnit con fallos de aserción distinguibles de errores de setup/compilación. `go test` solo no satisface ese contrato. El proyecto debe proporcionar/configurar el comando de conversión y selección de tests; ese recorrido se acredita en el golden Go, no por instalar el compilador. Para Node ocurre lo mismo con el reporter JUnit del runner elegido. Build y formateo pueden ejecutarse con las herramientas de la imagen; no se añade un motor por lenguaje.

En remoto, `repository_runtime.mode = local` significa ejecutar en el worker con su imagen y checkout. El bloque Docker de validación de repositorio se mantiene para su recorrido local documentado; no se monta `docker.sock` para activarlo dentro de otro contenedor.

## Recursos, resultados y límites

Docker permite límites globales `cpus` (positivo y finito, default 2), `memory` (entero positivo en bytes o unidad b/k/m/g, default `4g`) y `pids_limit` (entero positivo, default 256). Mantiene raíz de solo lectura y tmpfs actuales: workspace 8 GiB, `/tmp` 1 GiB y home 512 MiB. Kubernetes conserva requests/limits de `agent_runner.kubernetes`; los campos de límites Docker no se añaden a la configuración Kubernetes. Timeout sigue siendo global por tarea.

Los perfiles generan reportes temporales y el workflow importa resultados por el canal durable existente antes de limpiar el runtime. Los archivos de build y caches no se convierten en artefactos descargables durables: desaparecen al eliminar el contenedor/Pod. Conserva los resultados necesarios mediante los contratos actuales; no se añade object storage en este hito.

El agente y los tests comparten entorno y credenciales accesibles. Este diseño no ofrece aislamiento entre ambos ni recuperación de cambios sin commit tras perder el runtime. [H1-07](../architecture/polyglot-workspace-decision.md) documenta esos límites. Los goldens completos Node/TypeScript y Go se registran por separado en H1-10/11; una prueba de toolchain no acredita el recorrido con agente, PR y review.
