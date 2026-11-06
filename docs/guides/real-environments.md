# Entornos y aceptación con ejecuciones reales

Este runbook reúne el arranque y la validación de Frog. Los comandos PowerShell se ejecutan desde la raíz del repositorio. La arquitectura de referencia es [AgentRunner](../architecture/agent-runner.md) y [configuración de producto](../architecture/product-configuration.md). Se reutilizan los entrypoints existentes, sin añadir otro gestor de entornos.

## Qué cuenta como validación

Una aceptación real usa el servidor de Frog, su BD, Git remoto, el CLI/modelo configurado y el backend que se está validando. Un navegador contra datos interceptados o un agente sintético solo acredita esa prueba simulada. Mantener los tests de regresión, pero completar el recorrido real antes de declarar validado un cambio de comportamiento.

Para cambios en análisis: iniciar sesión, seleccionar repositorio y rama publicados, lanzar el análisis desde `/repositories`, comprobar el SHA admitido, observar la ejecución en `/runs`, abrir el informe, descargarlo y consultar los logs. Confirmar que el informe contiene la respuesta final y que el progreso/diagnóstico sigue disponible en logs. Repetir el recorrido en escritorio y móvil, comprobando lectura, scroll, controles y mensajes de carga/error. Una PR requiere probar además correcciones, tests, push y publicación en el repositorio de pruebas autorizado; un análisis de solo lectura no acredita ese recorrido.

No ejecutar pollers de otros proyectos por accidente. Una instancia de pruebas debe tener datos propios y únicamente las integraciones necesarias. No arrancar dos control planes sobre la misma BD. No copiar una BD activa como si fuera un backup consistente. Las credenciales se introducen en `/setup` o se reutilizan mediante las operaciones existentes de configuración, siempre cifradas y sin imprimirlas.

## Identificar código y herramientas

```powershell
git rev-parse HEAD
git status --short
python --version
node --version
docker version
docker compose version
aws --version
kubectl version --client
terraform version
```

Guardar commit y cambios pendientes: una imagen construida con un árbol modificado no equivale al commit limpio. Compilar el frontend antes de empaquetar o verificar cambios visuales:

```powershell
npm --prefix frontend ci
npm --prefix frontend run build
npm --prefix frontend test
```

## Local: control plane y agente en el host

Requisitos: Python 3.12, Git, dependencias y el CLI elegido en PATH. El [quickstart](alpha-quickstart.md) documenta la instalación del usuario.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c requirements-docker.lock -r requirements.txt
$env:FROG_CONFIGURATION_MODE = 'database'
$env:FROG_DATA_DIR = [IO.Path]::GetFullPath('docs_local/acceptance-local/data')
$env:ORCHESTRATOR_HOST = '127.0.0.1'
$env:ORCHESTRATOR_PORT = '8091'
.\.venv\Scripts\python.exe -m app run
```

En otra consola, copiar el token sin mostrarlo:

```powershell
Get-Content docs_local/acceptance-local/data/admin-token | Set-Clipboard
Invoke-RestMethod http://127.0.0.1:8091/api/health
```

Abrir `http://127.0.0.1:8091/setup`. Configurar modelo, credenciales y repositorio real autorizado; guardar y aplicar. En ajustes avanzados, `agent_runner` y `review_runner` deben usar `{"backend":"local"}` para acreditar ejecución local. No añadir campos de Docker al bloque local. La API nativa admite los tres runtimes; para probarla configurar `native_api` y sus rutas explícitas. Para análisis local usar las acciones de repositorio.

Mantener `config.json` como identidad por defecto del CLI cuando se reutilizan workflows relativos a la raíz; `FROG_DATA_DIR` aísla los datos sin mover los workflows. Ver [administración](product-configuration.md) para importar una instalación legacy. Detener con Ctrl+C y conservar BD, clave y token juntos. Las variables de este apartado son propias de la consola de pruebas; retirarlas antes de arrancar la instalación habitual.

## Docker: instalación completa con Compose

Requisitos: Docker Engine/Compose v2 con contenedores Linux, Git/registro accesibles y puerto 8000 libre. Elegir un nombre de proyecto de pruebas y conservarlo para todos los comandos. Compose aísla su volumen por proyecto; los tags de imagen siguen siendo globales en Docker, así que no reconstruir un tag utilizado por una prueba simultánea que necesite otra versión.

```powershell
$validationProject = 'frog-acceptance'
docker compose -p $validationProject up --build -d
docker compose -p $validationProject ps
docker compose -p $validationProject exec -T app cat /var/lib/frog/admin-token | Set-Clipboard
Invoke-RestMethod http://127.0.0.1:8000/api/health
```

Abrir `http://127.0.0.1:8000/setup`, configurar y aplicar credenciales/repositorio reales. El runner debe usar la imagen recién construida `frog-agent-runner:0.1.0-alpha.1` y la URL de control plane alcanzable desde el contenedor. El quickstart usa `http://host.docker.internal:8000` en Docker Desktop; validar conectividad si el host/puerto son distintos. No sustituirla por `127.0.0.1` dentro del runner. Consultar [Docker AgentRunner](docker-agent-runner.md).

Para reconstruir solo un runner de desarrollo con tag único:

```powershell
$validationTag = 'acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
docker build -f Dockerfile.runner --target runner -t "frog-agent-runner:$validationTag" .
docker image inspect "frog-agent-runner:$validationTag" --format '{{.Id}}'
```

Seleccionar esa imagen en la configuración de la instancia de pruebas y aplicar antes de lanzar trabajo nuevo. Reconstruir solo el control plane no actualiza el código que ejecuta un worker. La imagen predeterminada incluye Codex; para Claude se necesita el target `runner-with-claude` y su configuración real.

Observar contenedores durante el análisis y verificar resultado durable antes del cleanup:

```powershell
docker ps --format '{{.Names}} {{.Image}} {{.Status}}'
docker compose -p $validationProject logs --tail 100 app
docker compose -p $validationProject stop
```

Los logs pueden contener datos privados del repositorio: conservarlos localmente. `stop` conserva recursos/datos. `down` retira los contenedores del proyecto conservando el volumen; no usar `down --volumes` como limpieza rutinaria.

## EKS: identidad, infraestructura e imágenes

Seguir [AWS/EKS con Terraform](aws-eks-terraform.md) y [Kubernetes](kubernetes.md). Por instrucción del propietario, todas las operaciones AWS de este proyecto usan `eu-west-1`; no desplegar en otra región. El entorno dev utiliza perfil `frog-dev` y nombre `frog-dev`; comprobarlos frente al state y AWS actuales. No inferir que el cluster existe a partir de una evidencia histórica.

```powershell
$env:AWS_PROFILE = 'frog-dev'
$validationRegion = 'eu-west-1'
aws sts get-caller-identity --profile frog-dev --region $validationRegion
aws eks list-clusters --profile frog-dev --region $validationRegion
terraform -chdir=infra/terraform/environments/dev output
```

Si la sesión ha caducado, ejecutar en la terminal del operador:

```powershell
aws login --profile frog-dev --region eu-west-1 --remote
```

Abrir el enlace nuevo y pegar el código solo en esa terminal. `--remote` evita el callback localhost; no corrige por sí solo un error de la página de autenticación. Ante un 400, probar una sesión privada con el enlace nuevo y comprobar región y sesión de consola. Referencias: [login](https://docs.aws.amazon.com/cli/latest/reference/login/) y [diagnóstico oficial](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in-troubleshoot.html). Repetir STS antes de mutar recursos; no guardar códigos, tokens ni salida de debug en evidencias públicas.

Si falta infraestructura, usar el state existente y revisar un plan actual. No restaurar backups antiguos del state ni aplicar planes históricos. La autorización de despliegue dada en la conversación sigue vigente; comprobar que el plan corresponde al entorno solicitado y no destruye recursos compartidos. Si propone un alcance distinto, resolverlo antes de aplicar.

```powershell
terraform -chdir=infra/terraform/environments/dev init
terraform -chdir=infra/terraform/environments/dev plan -out acceptance.tfplan
terraform -chdir=infra/terraform/environments/dev show acceptance.tfplan
terraform -chdir=infra/terraform/environments/dev apply acceptance.tfplan
```

Crear kubeconfig dedicado sin cambiar el global:

```powershell
$validationKubeconfig = [IO.Path]::GetFullPath('docs_local/acceptance-eks/kubeconfig.yaml')
New-Item -ItemType Directory -Force (Split-Path $validationKubeconfig) | Out-Null
$validationCluster = terraform -chdir=infra/terraform/environments/dev output -raw cluster_name
$validationContext = 'frog-acceptance-eks'
aws eks update-kubeconfig --profile frog-dev --region $validationRegion --name $validationCluster --kubeconfig $validationKubeconfig --alias $validationContext
kubectl --kubeconfig $validationKubeconfig --context $validationContext get nodes
```

Antes de aplicar Frog, preparar los Secrets de control plane/BD y runners según la guía AWS. No reconstruir la clave de una BD existente. El archivo ignorado `deploy/kubernetes/config.dev.json` contiene referencias, nunca valores de credenciales. Con los Secrets preparados y el target comprobado:

```powershell
$validationTag = 'acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
./scripts/Publish-FrogEcrImages.ps1 -ImageTag $validationTag -Apply -ConfigPath deploy/kubernetes/config.dev.json -KubeconfigPath $validationKubeconfig -ExpectedContext $validationContext
kubectl --kubeconfig $validationKubeconfig --context $validationContext -n frog rollout status deployment/frog --timeout=300s
kubectl --kubeconfig $validationKubeconfig --context $validationContext -n frog get pods
kubectl --kubeconfig $validationKubeconfig --context $validationContext -n frog port-forward service/frog 8093:8000
```

Esperar a que termine `terraform apply` antes de ejecutar el publicador: este consulta el state local, que permanece bloqueado durante el apply. El publicador verifica el endpoint contra Terraform, publica ambas imágenes y prepara el placement/políticas propios de EKS. Si el cambio afecta al worker, no aplicar únicamente un `kubectl set image` del control plane mientras la configuración durable sigue seleccionando un runner anterior. Un cambio exclusivo del frontend puede desplegar solo una imagen nueva del control plane. En modo administrado, revisar y aplicar también la imagen de runner en `/setup`; un ConfigMap nuevo no sustituye automáticamente la configuración SQL activa.

Abrir `http://127.0.0.1:8093`, iniciar sesión con el administrador del despliegue y ejecutar el recorrido real. En otra consola observar los Jobs con kubeconfig/context explícitos:

```powershell
kubectl --kubeconfig $validationKubeconfig --context $validationContext -n frog-runners get jobs,pods --watch
```

Confirmar imagen efectiva, Job/Pod real, SHA, resultado e informe en SQL/UI y cleanup posterior del runtime. No borrar Jobs terminados antes de importar el resultado. Conservar EKS/RDS compartidos salvo instrucción expresa de retirada; documentar los recursos facturables que quedan activos. Este runbook no ejecuta `terraform destroy` ni borra namespaces compartidos.

## Evidencia y cierre

Guardar un informe fechado en `docs/validation/`, con comandos, versiones, entorno, repositorio/SHA, IDs de ejecución, identidad de imágenes, resultado real, capturas de lectura/escritorio/móvil y comprobación de cleanup. Secretos, kubeconfig, bases y logs privados permanecen en `docs_local/` u otra ubicación protegida e ignorada.

Separar resultados reales de regresiones simuladas, describir fricción observada como usuario y registrar cualquier entorno bloqueado. Un build correcto o un HTTP 200 de health no acredita una ejecución de agente. Si AWS no permite autenticarse, EKS sigue pendiente aunque local y Docker hayan pasado.
