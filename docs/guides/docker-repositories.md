# Pruebas de repositorios en Docker

El runtime de repositorio permite preparar dependencias y ejecutar los tests del proyecto dentro de un contenedor Linux efímero. La configuración existente sigue usando el setup local Python (`repository_runtime.mode: "local"`); el modo Docker se activa de forma explícita.

## Requisitos

- Docker Engine o Docker Desktop instalado y con el daemon Linux iniciado localmente. Los binds usan paths del host, así que un daemon remoto no puede leer los workspaces locales.
- Un `Dockerfile` en el worktree del repositorio, o una imagen de tests publicada a la que el daemon pueda acceder.
- Un `test_command` como lista argv. El comando y sus argumentos se pasan separados, sin shell.

El runtime no inicia Docker Desktop ni instala Docker, lenguajes o dependencias en el host. Si el daemon no está disponible, el paso falla con el error de Docker. No cambia silenciosamente al setup local.

## Construir desde un Dockerfile

Ejemplo de configuración global:

```json
{
  "repository_runtime": {
    "mode": "docker",
    "dockerfile": "Dockerfile",
    "build_target": "tests",
    "container_workspace": "/workspace",
    "test_command": ["python", "-m", "pytest"],
    "writable_directories": [".pytest_cache"]
  }
}
```

El `Dockerfile` puede definir una etapa `tests` con las herramientas y dependencias ya instaladas. Por ejemplo:

```dockerfile
FROM python:3.12-slim AS tests
WORKDIR /workspace
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
```

El worktree se monta en `/workspace` solo para lectura. Declara en `writable_directories` carpetas de salida que las herramientas deban escribir dentro del worktree, como `.pytest_cache`, `target` para Maven o `build` para compilación. Docker monta volúmenes anónimos de escritura sobre esas carpetas durante las pruebas; sus archivos no se guardan en el host. Los directorios de caché/dependencias (`dependency_directories`) también se montan como volúmenes, y no pueden coincidir ni solaparse con los directorios escribibles.

Si faltan los directorios de destino de esos montajes, el adaptador crea directorios vacíos temporales en el worktree antes de arrancar el contenedor. Al terminar retira únicamente los directorios vacíos que ha creado; conserva todos los directorios y archivos preexistentes. Esto permite montar volúmenes dentro del bind de solo lectura sin instalar dependencias en el host.

Usa `.dockerignore` para excluir del contexto de build artefactos y datos no necesarios; además, el runtime excluye credenciales habituales, `.git`, entornos virtuales y dependencias instaladas.

`build_target` solo aplica a builds desde Dockerfile. El target debe existir. Si el Dockerfile está en otra ruta relativa al worktree, configúrala en `dockerfile`.

## Usar una imagen preparada

Para evitar construir la imagen en cada workspace, publica una imagen que contenga el intérprete, herramientas y dependencias del proyecto, y configúrala así:

```json
{
  "repository_runtime": {
    "mode": "docker",
    "image": "registry.example.test/team/project-tests:2026-10",
    "container_workspace": "/workspace",
    "test_command": ["npm", "test"],
    "environment": ["CI"],
    "dependency_directories": ["node_modules"]
  }
}
```

Durante `prepare`, el runtime comprueba el daemon Linux y solicita `docker pull` de la imagen. Las dependencias dentro de la imagen ya están disponibles. Los directorios declarados como `dependency_directories` se montan como volúmenes Docker en sus rutas relativas bajo `container_workspace`, para herramientas que necesitan un área de escritura o caché.

La lista `environment` contiene nombres de variables, no valores. El proceso Docker hereda solo el entorno de comandos que la aplicación ya haya preparado; el contenedor recibe únicamente los nombres expresamente permitidos por la configuración y busca sus valores en ese entorno.

## Configurar por repositorio

La configuración por repositorio reemplaza el bloque global completo:

```json
{
  "repository_runtime": { "mode": "local" },
  "repositories": {
    "frontend": {
      "runtime": {
        "mode": "docker",
        "image": "registry.example.test/team/frontend-tests:2026-10",
        "test_command": ["npm", "test"],
        "dependency_directories": ["node_modules"]
      }
    }
  }
}
```

Cada bloque Docker debe incluir su propio `test_command`. La imagen del ejemplo representa una imagen preparada que ya incluye Node y las dependencias del proyecto. Usa `mode: "local"` para un repositorio que deba conservar el flujo local aunque haya un bloque Docker global.

Los tests de un workflow pueden usar comandos de otros ecosistemas, como `npm test`. Para confirmar RED/GREEN se necesita un perfil de pruebas que produzca un informe JUnit y distinga una aserción fallida de un error de instalación o colección. El perfil Python usa pytest; el perfil `junit_command` permite Node y otros runners con salida JUnit. Consulta [perfiles de pruebas](repository-test-profiles.md) para configurar el comando y la selección de archivos de regresión. La fuente del ticket, Jira o Linear, no decide el lenguaje del repositorio.

## Errores de configuración y alcance

Si falta el Dockerfile configurado y no se especificó `image`, la configuración se rechaza antes de preparar el workspace. El mensaje incluye manifiestos reconocidos como `requirements.txt`, `pyproject.toml`, `package.json`, `pom.xml` o `go.mod` y sugiere elegir una imagen preparada o añadir un Dockerfile. El runtime no genera Dockerfiles ni instala dependencias del host.

Para elegir una alternativa, revisa el manifiesto y el gestor que ya usa el proyecto:

| Proyecto | Alternativa para preparar dependencias |
| --- | --- |
| Python con `requirements.txt` | Dockerfile de pruebas como el ejemplo anterior; también está disponible el setup local Python actual si se elige `mode: "local"`. |
| Python con `pyproject.toml` | Dockerfile o imagen preparada con el gestor y lockfile del proyecto. El perfil local soporta `uv.lock` mediante `uv sync --locked`; también prioriza `requirements.lock` frente a `requirements.txt`. |
| Node con `package.json` | Dockerfile o imagen preparada que instale desde el lockfile existente; conserva `node_modules` mediante `dependency_directories`. |
| Maven con `pom.xml` | Imagen de pruebas con JDK/Maven y dependencias disponibles; declara `target` como directorio escribible. |
| Go con `go.mod` | Imagen con la versión de Go del proyecto y sus módulos preparados. |

Estas alternativas requieren una decisión explícita de configuración. El primer hito no añade instaladores locales para Node, Maven o Go ni convierte un Dockerfile de producción en uno de pruebas automáticamente.

Los tests tienen límites de 2 CPU, 2 GiB de memoria, 256 procesos y un `/tmp` temporal de 64 MiB. No reciben puertos publicados, acceso al socket Docker ni privilegios adicionales. Los contenedores y sus volúmenes anónimos se eliminan al terminar; las imágenes construidas y la caché de build se conservan en Docker para reutilizarlas.

La primera versión ejecuta un solo contenedor por repositorio. No modela Docker Compose ni dependencias de varios servicios (por ejemplo, base de datos o broker auxiliares). Los paths de Dockerfile, caché y escritura deben ser relativos al worktree, sin salir de él. La raíz del workspace sigue siendo solo lectura; configura `writable_directories` para las rutas concretas donde Maven, .NET u otra herramienta escribe resultados. Esos archivos viven solo durante el contenedor. Los reportes de tests se montan aparte desde una carpeta temporal del host.

El contrato `RepositoryRuntime` agrupa preparación y ejecución de tests dentro del contenedor. El perfil de pruebas lo recibe como dependencia; el motor y el verificador reciben `RepositoryTestProfile`, que también conoce el formato de resultados y las reglas de validación. Los argumentos del cliente Docker y las reglas de montaje viven en el adaptador. Se prefirió esta frontera a añadir opciones Docker a `prepare_python_workspace`, que mezclaría el setup Python local con reglas de contenedores.

## Validación reproducible

Las pruebas simuladas de configuración, ejecución e integración se ejecutan con:

```text
python -m pytest -q tests/repositories/test_repository_runtime.py tests/testing/test_runtime_integration.py tests/configuration/test_config_example.py
```

La prueba real es opt-in: necesita un daemon Linux local y acceso para descargar `python:3.12-slim` y pytest. Crea un repositorio temporal, instala pytest en una imagen, ejecuta RED/GREEN, comprueba los informes JUnit y que no quedan sus contenedores. Después elimina su propia imagen de pruebas; no modifica contenedores ni imágenes ajenos.

PowerShell:

```powershell
$env:FROG_DOCKER_TESTS = '1'
python -m pytest -q tests/repositories/test_repository_runtime_docker.py
Remove-Item Env:FROG_DOCKER_TESTS
```

Linux:

```bash
FROG_DOCKER_TESTS=1 python -m pytest -q tests/repositories/test_repository_runtime_docker.py
```

## Referencias de Docker

Docker documenta el uso de `.dockerignore` para reducir el contexto de build y el montaje de carpetas del host con `--mount`; los bind mounts son de lectura/escritura por defecto, por lo que este runtime marca el workspace como solo lectura. Consulta [build context y `.dockerignore`](https://docs.docker.com/reference/cli/docker/image/build/) y [bind mounts](https://docs.docker.com/engine/containers/run/).


## Tests de esta plataforma en Docker

Este repositorio incluye un `Dockerfile` con target `tests`, Git y las dependencias Python instaladas en `/opt/test-venv`. La imagen base se fija por digest y las dependencias por `requirements-docker.lock`, que debe mantenerse en sync con las versiones de `requirements.txt` y `requirements-runner.txt`. La imagen del runner instala desde `requirements-runner.txt`, que incluye `pytest` para ejecutar pruebas de repositorios; `requirements.txt` añade las herramientas de tipado para desarrollo. `compose.yaml` permite construir y ejecutar la suite en Linux:

```sh
docker compose run --build --rm tests
```

El contexto usa una lista explícita de archivos permitidos en `.dockerignore`; `.env`, `config.json`, entornos locales y caches quedan excluidos. La imagen contiene el código de tests, no recibe credenciales del host ni monta el socket Docker. Los tests que necesiten el daemon Docker o PostgreSQL externo siguen siendo opt-in y se ejecutan mediante su configuración explícita.

Para ejecutar un subconjunto durante desarrollo:

```sh
docker compose run --build --rm tests python -m pytest tests/repositories/test_repository_catalog.py tests/reviews/test_diff_locations.py -q
```
