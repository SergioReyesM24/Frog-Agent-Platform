# Kubernetes MVP

La distribución inicial conserva estos manifiestos, sin añadir Helm. En modo administrado H5, el Secret `frog-control-plane` requiere `database-url` (inyectado como `FROG_DATABASE_URL`), `config-encryption-key` (Fernet original) y `admin-token` (aleatorio, mínimo 32 caracteres). No guardar estos valores en YAML versionado. El Deployment ya selecciona `FROG_CONFIGURATION_MODE=database`; la UI guarda en PostgreSQL, aunque el ConfigMap siga montado de solo lectura. Consultar [administración y migración](product-configuration.md) para importar expresamente el ConfigMap anterior, mantener referencias externas y restaurar datos/clave. Cambiar producto se activa con Aplicar desde la UI, esperando al trabajo actual sin reiniciar el Deployment. Cambiar parámetros externos de arranque requiere `kubectl -n frog rollout restart deployment/frog`; una réplica y estrategia Recreate. Este cambio se prueba en kind local y no recrea EKS ni recursos AWS.

Se utiliza el [cliente Python oficial](https://github.com/kubernetes-client/python) y [Jobs batch/v1](https://kubernetes.io/docs/concepts/workloads/controllers/job/). El runtime no ejecuta kubectl; administración/tests pueden usarlo para manifiestos y port-forward.

## Configuración y despliegue

Construir Dockerfile.runner y Dockerfile.control-plane; publicar una imagen por versión, nunca por ticket. Fusionar [config.example.json](../../deploy/kubernetes/config.example.json) con repositorios, workflows, agentes y conexiones actuales. Es un fragmento, no una instalación lista con proveedores configurados.

Seleccionar `agent_runner.backend: "kubernetes"`. Ese backend ejecuta también las acciones manuales de `/repositories` como Jobs `repository-action`. Si se omite `review_runner.backend`, las reviews heredan el backend de tareas. Cada bloque `kubernetes` configura namespace, context opcional para desarrollo, un `node_selector` opcional, image_pull_policy, image_pull_secrets, secrets (variable → name/key), requests, limits y max_concurrent_jobs (4 por defecto). El selector se copia al Pod de cada Job; si se omite, el scheduler aplica las reglas normales del cluster.

Para una acción manual, las referencias worker pueden separar lectura y escritura Git:

```json
"repositories": {
  "service": {
    "url": "https://github.example/team/service.git",
    "local_path": "/var/lib/frog/repositories/service",
    "base_branch": "main",
    "credentials": {"username_env": "GIT_READ_USER", "password_env": "GIT_READ_TOKEN"},
    "push_credentials": {"username_env": "GIT_WRITE_USER", "password_env": "GIT_WRITE_TOKEN"},
    "pull_request": {"provider": "github", "token_env": "GITHUB_TOKEN"}
  }
}
```

Mapea `GIT_READ_*`, `GIT_WRITE_*` y la credencial del agente bajo `agent_runner.kubernetes.secrets`. Expón `GITHUB_TOKEN` al Deployment del control plane; no lo añadas a Secrets de `frog-runners`. Si se usa el mismo secreto en ambas fronteras, decláralo explícitamente en cada configuración.

Reviews heredan imagen, URL, timeout y bloque Kubernetes de tareas. Un bloque Kubernetes explícito de review **lo reemplaza completo**, permitiendo separar Git de lectura/escritura. Usar mismo namespace/límite en ambos. Dentro del cluster se usa ServiceAccount; fuera, kubeconfig. Ninguna credencial Kubernetes se reenvía al Pod.

1. Aplicar namespace.yaml y rbac.yaml bajo deploy/kubernetes.
2. Proveer PostgreSQL operado con backups. Crear Secret frog-control-plane en frog con clave database-url (postgresql+psycopg://...). No usar SQLite/PVC. Añadir referencias env explícitas para tracker/forge habilitados al Deployment; las plantillas, informes y resultados de acciones se guardan en esa base de datos.
3. Crear Secrets de agentes y Git en frog-runners. Añadir a `agent_runner.kubernetes.secrets` los nombres usados por `agents`, `repositories.<nombre>.credentials`, `push_credentials` y el runtime de pruebas que necesite el worker. No montar el Secret del control plane, ni usar envFrom en runners.
4. Crear ConfigMap frog-config con clave config.json del archivo fusionado. Mantener cachés temporales bajo /var/lib/frog.
5. Ajustar imágenes publicadas y aplicar Deployment, Service y NetworkPolicy.
6. Conservar replicas=1, estrategia Recreate y un proceso uvicorn.

El listener usa ORCHESTRATOR_HOST=0.0.0.0 y ORCHESTRATOR_PORT configurable (8000 por defecto). Si cambia, actualizar Service, probes y URL del runner. URL habitual: http://frog.frog.svc.cluster.local:8000. Timeout de Job predeterminado: 7200 segundos. Una vez creado el Job debe descargar el bootstrap antes de expirar el token (15 minutos). La espera por concurrencia ocurre antes de emitirlo.

No hay Ingress. Acceder con `kubectl -n frog port-forward service/frog 8000:8000` e iniciar sesión con el token administrativo suministrado por Secret. Administrar producto en `/setup`; el ConfigMap de solo lectura es únicamente un origen de importación explícita. PostgreSQL conserva estado y configuración durables; la clave y los parámetros de arranque permanecen externos. Recuperar pendientes con el backend/namespace original antes de cambiarlo.

Cada Job usa `emptyDir`, por lo que el filesystem desaparece al finalizar el Pod. La continuidad de una tarea vive en los commits ya publicados a su rama Git remota: antes de crear el Job, el control plane persiste el `start_commit_sha` exacto y el HEAD remoto esperado en `AgentExecutionSpec`. Las acciones de repositorio fijan el SHA analizado; si el Job de corrección desaparece después del push, el siguiente intento comprueba y adopta la rama determinista existente antes de ejecutar otro agente. No se publican PRs desde el worker. Para los invariantes comunes a Docker y Kubernetes, consulta la [arquitectura de AgentRunner](../architecture/agent-runner.md).

## Red

La base deniega ingress de runners y permite DNS kube-dns, HTTP al Pod del control plane y HTTPS público excluyendo rangos privados, loopback y link-local. No abre PostgreSQL ni egress genérico interno. Requiere un CNI que aplique NetworkPolicy; kindnet predeterminado **no acredita aislamiento**.

Añadir CIDRs reales de Pods/Services/nodos a las exclusiones si no son RFC1918. Verificar aplicación antes/después de DNAT. NodeLocal DNSCache puede requerir excepción específica. Para Git/Azure privados añadir solo sus IPs/puertos necesarios. La base no hace allowlist de dominios HTTPS públicos: requiere política FQDN/egress gateway del cluster. IPv6 externo queda denegado.

## Validación

Suite normal sin cluster:
`python -m pytest -q tests/runtime/test_kubernetes_runtime.py`.

Para kind sobre Docker Linux/Docker Desktop:

```sh
kind create cluster --name frog-mvp --image kindest/node:v1.34.0
kind load docker-image frog-agent-runner:TEST --name frog-mvp
export FROG_KUBERNETES_IMAGE=frog-agent-runner:TEST
# Opcional: cargar también la imagen para el smoke de Deployment/RBAC/PostgreSQL
export FROG_CONTROL_PLANE_IMAGE=frog-control-plane:TEST
export FROG_KUBERNETES_HOST_IP=HOST_IP_ALCANZABLE_DESDE_PODS
python -m pytest -q tests/runtime/test_kubernetes_integration.py
```

Usar kubeconfig de pruebas, nunca producción. En PowerShell usar $env:NOMBRE = 'valor'. En Docker Desktop obtener la IP del host dentro de un contenedor con `python -c "import socket; print(socket.gethostbyname('host.docker.internal'))"`. En Linux/kind configurar el gateway alcanzable desde nodos.

Los tests levantan listeners temporales HTTP/Git en el host y los conectan por ClusterIP/Endpoints. PostgreSQL corre en cluster y el driver lo accede por port-forward. Requieren Git, kubectl, imagen cargada y permisos para namespaces temporales. El fixture usa git:// sin autenticación y omite la validación HTTPS de review solo allí. No hay credenciales reales.

Se verifican eventos, pruebas, commit/push, resultado durable, análisis manual en Job, review/submission/diff, adopción sin runtime_id confirmado, restart con Job vivo o terminado offline, y ausencia de Jobs/Pods de runner. OOM/deadline/API se cubren además con fakes. Los fixtures usan identidad administrativa de desarrollo. El smoke aplica RBAC/Deployment/Service reales, consulta permisos efectivos de Jobs/logs y denegación de lectura de Secrets, y valida el esquema de NetworkPolicy con dry-run. No acredita el aislamiento de red: kindnet no lo aplica.

Asegurar retención de logs hasta importar el resultado: la rotación o pérdida de logs puede impedir recovery y requerir intervención.

El [golden EKS del 25/10/2026](../validation/h2-eks-golden-2026-10-25.md) validó Codex/Azure + Linear/GitHub reales, continuación, reviews dirigidas, recuperación, red y cleanup. Distingue los pasos de operador y los límites del tracker/harness; no acredita operación con múltiples réplicas.

Para desplegar este MVP en Amazon EKS con infraestructura reproducible, consulta la [guía de Terraform para AWS/EKS](aws-eks-terraform.md).

## Siguiente hito

Antes de replicas > 1: claims transaccionales con owner/fencing, leases/renovación, recuperación tras expiración, admisión/polling coordinados, exclusión de supervisores/publicadores y pruebas split-brain. Deduplicación y ensure externos actuales ayudan con retries pero no sustituyen esa coordinación.

## Índices Python privados

Declara `python_package_indexes` en producto o en el repositorio y crea previamente el Secret del índice en el namespace del worker. Por ejemplo, `agent_runner.kubernetes.secrets` puede contener:

```json
{
  "PIP_PRIVATE_USERNAME": {"name": "python-index", "key": "username"},
  "PIP_PRIVATE_PASSWORD": {"name": "python-index", "key": "password"}
}
```

Las entradas del índice usan esas dos referencias como `username_env` y `password_env`. El control plane selecciona únicamente las referencias requeridas y Kubernetes inyecta `secretKeyRef`; no se leen valores de Secrets ni se amplía RBAC. Una referencia requerida sin mapping impide admitir el worker. Agentes/tests no reciben credenciales de instalación y los análisis/reviews no reciben las nuevas referencias. Las correcciones conservan su selección de credenciales y configuración de runtime. Consulta [perfiles de pruebas](repository-test-profiles.md#private-python-indexes).
