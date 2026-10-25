# Entorno dev en AWS con Terraform y EKS

Esta guía crea infraestructura AWS estable para ejecutar el MVP Kubernetes actual de Frog. Terraform administra VPC, EKS Auto Mode, ECR, RDS, IAM y sus salidas. Frog sigue creando y eliminando dinámicamente los Jobs de tareas y reviews mediante la API de Kubernetes.

No se administran Jobs de Frog con Terraform. Los manifiestos de la aplicación siguen en `deploy/kubernetes/`, fuera del stack Terraform.

## Límites y versiones

- Terraform mínimo: 1.10.0. Validado localmente con Terraform 1.16.4.
- AWS provider: 6.69.1, fijado exactamente en `versions.tf`.
- Módulos: `terraform-aws-modules/vpc/aws` 6.7.3 y `terraform-aws-modules/eks/aws` 21.26.0, ambos fijados exactamente.
- El módulo EKS fija internamente `terraform-aws-modules/kms/aws` 4.0.0. El stack no activa una clave propia para el cifrado de Secrets de Kubernetes.
- EKS usa Kubernetes 1.34 por defecto; cámbialo solo a una versión de EKS Auto Mode disponible en la región elegida.
- PostgreSQL usa el major 16 por defecto y el data source selecciona el minor más reciente que AWS ofrece para ese major en la región durante `plan`. El valor resultante queda registrado en state. Para reproducir un minor concreto, cambia el selector y usa una versión exacta disponible en AWS.

Las versiones del AWS provider y de los módulos se fijan en código y el archivo `.terraform.lock.hcl` fija los checksums del provider. No se añade backend remoto en este MVP: protege el state local y migra a state remoto cifrado/con locking antes de compartir el stack o usarlo de forma persistente.

## Prerrequisitos e identidad AWS

Instala y configura AWS CLI v2, Terraform 1.10.0 o posterior, Docker y `kubectl`. El operador debe tener credenciales AWS válidas y permisos para crear VPC/subnets/rutas/NAT/security groups, EKS y Access Entries, roles IAM y adjuntar sus políticas, ECR y lifecycle policies, RDS/Secrets Manager y el log group de CloudWatch.

EKS Auto Mode también necesita crear o usar su service-linked role de AWS. Las organizaciones con permissions boundaries o SCP deben permitir las operaciones requeridas por las políticas administradas de Auto Mode. El rol del cluster adjunta `AmazonEKSClusterPolicy`, `AmazonEKSComputePolicy`, `AmazonEKSBlockStoragePolicyV2`, `AmazonEKSLoadBalancingPolicy` y `AmazonEKSNetworkingPolicy`. El rol de nodo adjunta `AmazonEKSWorkerNodeMinimalPolicy` y `AmazonEC2ContainerRegistryPullOnly`.

El Access Entry de administrador lo recibe la identidad que aplica Terraform. Esa identidad también administra los manifiestos con `kubectl`. Frog no recibe acceso administrativo de EKS ni permisos IAM de AWS. El control plane usa su ServiceAccount y el Role/RoleBinding existentes en `deploy/kubernetes/rbac.yaml`; el runner no recibe credenciales AWS ni token de ServiceAccount.

El módulo adjunta al rol del cluster una política adicional generada para que los recursos dinámicos de Auto Mode admitan tags del proyecto. Sus acciones de creación usan `Resource = "*"` con condiciones de tags del cluster, NodeClass y NodePool; esto es necesario para que Auto Mode aplique tags personalizados, ya que sus políticas administradas no permiten esos tags por defecto. Si se deshabilitan esos tags, también se debe deshabilitar esa política adicional.

## Crear la infraestructura

Desde PowerShell, en la raíz del repositorio:

```powershell
Copy-Item infra/terraform/environments/dev/terraform.tfvars.example `
  infra/terraform/environments/dev/terraform.tfvars
```

Edita `terraform.tfvars` antes de continuar:

- Cambia `aws_region` por la región elegida.
- Sustituye `203.0.113.10/32` por uno o más CIDR IPv4 restringidos que cubran el acceso administrativo necesario. `/32` es un ejemplo para una IP; también se admiten prefijos IPv4 más amplios. No uses `0.0.0.0/0`.
- Deja `availability_zones = []` para seleccionar dos AZ disponibles o indica al menos dos AZ distintas.
- Revisa clase, almacenamiento y retención de backups de RDS.
- `postgres_skip_final_snapshot = true` descarta los datos al destruir. El ejemplo lo activa deliberadamente para el entorno desechable; ponlo en `false` si quieres snapshot final y establece entonces cómo vas a borrar ese snapshot después.

El stack usa state local en este directorio. No subas `terraform.tfvars`, state ni planes a Git.

```powershell
Set-Location infra/terraform/environments/dev
terraform init
terraform plan -out dev.tfplan
terraform show dev.tfplan
terraform apply dev.tfplan
```

Revisa el plan y el coste esperado antes de aplicarlo. Este stack crea recursos AWS facturables. `terraform apply` es una operación manual del operador; el cambio del repositorio no la ejecuta.

El `plan` consulta AWS para la identidad, AZs disponibles y el minor PostgreSQL compatible, pero `init`, `fmt` y `validate` no crean recursos AWS. `terraform apply` no necesita instalar el provider Kubernetes ni contactar con el API de EKS.

Al terminar:

```powershell
terraform output
terraform output -raw kubeconfig_command
```

Actualiza el kubeconfig con la misma identidad o perfil AWS autorizado por el Access Entry:

```powershell
$region = terraform output -raw aws_region
$cluster = terraform output -raw cluster_name
aws eks update-kubeconfig --region $region --name $cluster
kubectl get nodes
```

EKS Auto Mode inicia capacidad para el Deployment del control plane y para los Pods que no quepan en la capacidad actual. Los nodos de aplicación se ubican en subnets privadas.

## Construir y publicar las imágenes

El stack crea los repositorios `frog-control-plane` y `frog-agent-runner` en ECR, con cifrado AES-256, escaneo al subir, tags inmutables y lifecycle que conserva las diez imágenes más recientes por repositorio. Al destruir, ECR elimina también sus imágenes para que la destrucción del entorno no quede bloqueada por repositorios no vacíos.

`scripts/Publish-FrogEcrImages.ps1` inicia sesión en ECR por stdin, construye ambos Dockerfiles, publica tags basados en el commit y puede aplicar los manifiestos. Con el árbol Git limpio, el tag predeterminado es el SHA corto de 12 caracteres. Si el código está modificado, pasa una etiqueta única con `-ImageTag`; los tags de ECR son inmutables y no se pueden reutilizar.

```powershell
Set-Location <raiz-del-repositorio>
./scripts/Publish-FrogEcrImages.ps1
```

El tag aparece en la salida del script. Las URLs completas también están en `terraform output ecr_control_plane_repository_url` y `terraform output ecr_agent_runner_repository_url`. El script no usa `latest`.

## Crear Secrets fuera de Terraform

Terraform no recibe ni guarda tokens de Linear, GitHub, Azure OpenAI, Anthropic ni credenciales Git. RDS genera la contraseña maestra y la guarda en un Secret de Secrets Manager administrado por RDS; Terraform guarda el ARN, no el valor. La rotación automática está deshabilitada para que el valor copiado a Kubernetes no quede obsoleto mientras el entorno temporal siga en uso. Si se cambia la contraseña, vuelve a ejecutar el script de abajo.

Primero crea los namespaces. Luego copia la URL construida desde el Secret AWS gestionado directamente al Secret Kubernetes, sin imprimirla ni ponerla en argumentos del proceso:

```powershell
kubectl apply -f deploy/kubernetes/namespace.yaml
./scripts/Set-FrogControlPlaneDatabaseSecret.ps1
```

El script necesita AWS CLI con `secretsmanager:GetSecretValue` para ese ARN y acceso al cluster con `kubectl`. Solo imprime el nombre del Secret aplicado. La URL usa el formato `postgresql+psycopg://...` esperado por SQLAlchemy/psycopg.

Los otros Secrets se crean en los namespaces indicados por `config.dev.json`. El ejemplo utiliza estos nombres y claves:

| Namespace | Secret | Claves |
| --- | --- | --- |
| `frog` | `frog-linear` | `api-key` |
| `frog` | `frog-github` | `token` |
| `frog-runners` | `frog-agent` | `azure-key` |
| `frog-runners` | `frog-git-write` | `username`, `token` |
| `frog-runners` | `frog-git-read` | `username`, `token` |

Guarda los valores en archivos locales protegidos fuera del repositorio y usa `--from-file`, no `--from-literal`, para que el valor no aparezca en la línea de comandos. Por ejemplo, en PowerShell:

```powershell
$secretDir = 'C:\ruta\local-protegida\frog-secrets'
kubectl create secret generic frog-linear -n frog `
  --from-file=api-key="$secretDir\linear-api-key.txt" --dry-run=client -o yaml |
  kubectl apply -f -
kubectl create secret generic frog-github -n frog `
  --from-file=token="$secretDir\github-token.txt" --dry-run=client -o yaml |
  kubectl apply -f -
kubectl create secret generic frog-agent -n frog-runners `
  --from-file=azure-key="$secretDir\azure-openai-key.txt" --dry-run=client -o yaml |
  kubectl apply -f -
kubectl create secret generic frog-git-write -n frog-runners `
  --from-file=username="$secretDir\git-write-user.txt" `
  --from-file=token="$secretDir\git-write-token.txt" --dry-run=client -o yaml |
  kubectl apply -f -
kubectl create secret generic frog-git-read -n frog-runners `
  --from-file=username="$secretDir\git-read-user.txt" `
  --from-file=token="$secretDir\git-read-token.txt" --dry-run=client -o yaml |
  kubectl apply -f -
```

Para ejecutar solo tareas o solo reviews puedes omitir los Secrets que no se usan. Reviews deben usar credenciales Git de solo lectura; no montes el Secret de publicación de GitHub en `frog-runners`. Los Secrets de Linear/GitHub son referencias opcionales del control plane; ajusta las referencias del Deployment si usas otros nombres o variables `token_env`.

## Configurar y aplicar Frog

Prepara un archivo local a partir del ejemplo; `config.dev.json` está ignorado por Git:

```powershell
Copy-Item deploy/kubernetes/config.example.json deploy/kubernetes/config.dev.json
```

Edita el archivo para incluir la configuración funcional real: conexiones de Linear y GitHub, repositorio y SHA/base branch, workflows, modelo/deployment Azure, mapeo de secretos y límites. La configuración contiene nombres de variables y referencias Kubernetes, nunca los valores de las credenciales. Mantén `agent_runner.backend` y `review_runner.backend` en `kubernetes`, y el namespace `frog-runners` para ambos.

Una vez creados todos los Secrets necesarios, publica imágenes y aplica Frog. Para conservar el kubeconfig global, pasa el archivo dedicado y su contexto explícito:

```powershell
$kubeconfigPath = [System.IO.Path]::GetFullPath('docs_local/h2_20261025/private/kubeconfig.yaml')
$expectedContext = 'frog-dev-h2'
./scripts/Publish-FrogEcrImages.ps1 -Apply `
  -ConfigPath deploy/kubernetes/config.dev.json `
  -KubeconfigPath $kubeconfigPath -ExpectedContext $expectedContext
```

El script aplica namespaces y activa el Network Policy Controller de EKS Auto Mode. Antes de configurar Jobs, comprueba que el rol del NodeClass integrado ya tiene una entrada EKS tipo `EC2` con `AmazonEKSAutoNodePolicy` a nivel de cluster; si falta, se detiene sin crear ni modificar IAM. Clona el `spec` efectivo de `NodeClass/default` para conservar el mismo rol, selectors de subnets y security groups, y crea `NodeClass/frog-runners-deny` con `networkPolicy: DefaultDeny`. Después crea el `NodePool/frog-runners-deny` con capacidad on-demand, límite de 4 vCPU, consolidación solo cuando quede vacío y la etiqueta `frog.dev/network-profile=runner-default-deny`.

El publicador añade esa etiqueta como `node_selector` a las configuraciones Kubernetes de tareas, reviews y acciones. También crea un Deployment temporal en JSON y fija solo ese objeto EKS a `karpenter.sh/nodepool=general-purpose`; el manifiesto versionado del Deployment sigue genérico para kind y otros clusters. El script valida que existan el Secret de base de datos y los Secrets de runners referenciados, genera el ConfigMap `frog-config` sin valores secretos y aplica Service, Deployment, RBAC y NetworkPolicy. No añade credenciales a Terraform ni cambia los recursos IAM existentes.

El script también aplica `runners-eks-dns`, una NetworkPolicy que permite TCP/UDP 53 hacia el resolver local de Auto Mode. Su IP se deriva del output `cluster_service_cidr`: para `172.20.0.0/16` corresponde a `172.20.0.10/32`. Auto Mode no utiliza Pods `kube-dns` para este resolver; permitir solo el selector de esos Pods impide resolver nombres cuando entra en vigor la política.

El NodeClass y NodePool aislados dependen del role y selectors reales del NodeClass integrado; deja que el publicador los derive y verifique. Si aplicas otros recursos a mano, antes de `network-policy.yaml` aplica `deploy/kubernetes/eks-auto-mode-network-policy.yaml`; EKS Auto Mode requiere ese ConfigMap para hacer cumplir las NetworkPolicy.

## Validar el despliegue

Comprueba namespaces, Deployment, Service, Pods, ECR tags, RBAC y políticas:

```powershell
kubectl get namespaces frog frog-runners
kubectl -n frog rollout status deployment/frog
kubectl -n frog get deployment,service,pods
kubectl -n frog-runners get networkpolicy
kubectl get policyendpoints.networking.k8s.aws -A

kubectl auth can-i create jobs -n frog-runners --as=system:serviceaccount:frog:frog-control-plane
kubectl auth can-i get pods/log -n frog-runners --as=system:serviceaccount:frog:frog-control-plane
kubectl auth can-i get secrets -n frog-runners --as=system:serviceaccount:frog:frog-control-plane
```

Las dos primeras comprobaciones de RBAC deben responder `yes`; la lectura de Secrets debe responder `no`. El control plane solo recibe `DATABASE_URL`, Linear y GitHub si se configuran. Los workers reciben sus variables por `secretKeyRef`, no montan tokens de publicación, base de datos, kubeconfig ni token de ServiceAccount.

La regla AWS del Security Group de RDS acepta PostgreSQL desde el Security Group primario de EKS. En EKS Auto Mode ese es un límite de red del cluster, no un Security Group individual del Pod. La política Kubernetes de `frog-runners`, aplicada por el controlador Auto Mode, permite control plane, DNS y HTTPS público, y deniega ingress y destinos privados como PostgreSQL. Los Jobs tampoco tienen credenciales de base de datos. Verifica la aplicación real de la política en el cluster; no concluyas aislamiento solo por ver el YAML. El egress HTTPS de runners permite direcciones públicas en 443, sin allowlist FQDN.

En la validación real de este entorno dev se observó una ventana inicial en la que un Job recién arrancado podía conectar con RDS antes de converger la política: el NodeClass integrado usa `networkPolicy: DefaultAllow`. El publicador prepara ahora un pool separado `frog-runners-deny` con `DefaultDeny`; el NodeClass integrado permanece intacto. Hasta aplicar este cambio y pasar la prueba en un nodo nuevo asignado a ese pool, el bloqueo observado después de la convergencia no acredita aislamiento desde el primer paquete. Los Pods deben quedar en `DefaultDeny` desde el inicio y recuperar solo DNS, control plane y HTTPS que permite la NetworkPolicy actual. La regla HTTPS permite destinos públicos TCP/443 sin allowlist FQDN.

Prueba la conectividad a RDS observando la disponibilidad y los logs del control plane, no copiando la contraseña a un cliente local:

```powershell
kubectl -n frog logs deployment/frog --tail=100
kubectl -n frog describe pod -l app=frog
```

Para cada tarea y review real, observa el Job mientras se ejecuta:

```powershell
kubectl get jobs,pods -n frog-runners --watch
```

Tras finalizar, Frog debe haber importado el resultado durable y limpiado el Job y el Pod:

```powershell
kubectl get jobs -n frog-runners
kubectl get pods -n frog-runners
```

Ambos listados deben quedar sin Jobs/Pods de Frog. Si no ocurre, consulta primero logs y estado del runtime; no borres un Job terminado antes de que el control plane importe sus logs.

## Acceder al dashboard

No se crea Ingress, ALB, Route53 ni ACM. El Service es `ClusterIP`:

```powershell
kubectl -n frog port-forward service/frog 8000:8000
```

Abre `http://localhost:8000`. El acceso público del API de Kubernetes no expone ese Service.

## Golden E2E real

No se ejecuta automáticamente con este cambio. Requiere cuentas y credenciales reales de prueba y genera cambios externos:

1. Configura Linear para consultar un equipo de prueba y una etiqueta de ejecución; enlaza su proyecto con el repositorio GitHub de prueba.
2. Configura Frog con el backend Kubernetes de tareas/reviews, workflows de cambio y review, y referencias a `LINEAR_API_KEY`, `GITHUB_TOKEN`, Azure OpenAI y Git de lectura/escritura.
3. Crea un issue de prueba en Linear con la etiqueta configurada.
4. Comprueba que Frog persiste la ejecución antes de crear un Kubernetes Job en `frog-runners`.
5. Confirma que el worker usa Codex CLI/Azure, clona el repositorio, ejecuta los tests, hace commit y push, y crea una PR de GitHub.
6. Comprueba que Frog descubre la PR y crea un Job independiente de review.
7. Confirma que Codex revisa el SHA actual, que el control plane publica la review en GitHub y que actualiza el issue de Linear con el resultado final.
8. Comprueba en el panel y el estado persistido que ejecución y validación son terminales/correctas, publicación correcta, PR persistida y review/submission persistida.
9. Tras el cleanup, confirma `kubectl get jobs -n frog-runners` y `kubectl get pods -n frog-runners` sin recursos de Frog.

## Coste, destrucción y pendientes

El principal coste fijo es el control plane administrado de EKS; Auto Mode añade cómputo EC2 para el Pod del control plane y Jobs. RDS mantiene una instancia `db.t4g.micro`, almacenamiento gp3 y backups de un día. El NAT Gateway tiene coste horario y por GB; se usa un solo NAT para abaratar, con menor resiliencia entre AZ. CloudWatch conserva siete días de logs de control plane de EKS. ECR cobra almacenamiento, escaneos y transferencia; su lifecycle limita la acumulación de imágenes. También puede haber transferencia de datos a GitHub, Azure OpenAI y otros servicios.

Al terminar el E2E, detén el port-forward y elimina los workloads y Secrets de Frog. Esto solo debe hacerse cuando no haya tareas activas:

```powershell
kubectl delete namespace frog frog-runners --wait=true
terraform -chdir=infra/terraform/environments/dev destroy
```

Con `postgres_skip_final_snapshot=true`, la base y sus datos se eliminan sin snapshot. ECR tiene `force_delete=true`, así que elimina las imágenes restantes. Terraform también elimina la VPC, NAT, EKS, roles, repositorios, RDS, Secret gestionado por RDS y log group. Revisa los recursos facturables que AWS aún muestre antes de cerrar el trabajo.

Si se conserva RDS al retirar solo EKS, no aplicar directamente un destroy dirigido al módulo: el ingress inline de PostgreSQL referencia el SG primario del cluster y puede arrastrar RDS. En H2 se separó temporalmente esa única regla, se revisó/aplicó un plan normal completo con solo ese cambio (para actualizar también las dependencias persistidas), y luego se generó un nuevo destroy dirigido cuyo alcance contenía exclusivamente objetos del módulo EKS. El override se retiró al acabar; no se editó el state manualmente. [Planes, guards y resultado](../validation/h2-teardown-2026-10-25.md). Conservar RDS/NAT/ECR implica conservar sus costes.

El [golden H2](../validation/h2-eks-golden-2026-10-25.md) ya validó las integraciones reales, con admisión y reviews iniciadas por operador dentro del scope acotado. El descubrimiento automático del paso 6 debe verificarse aparte cuando se configure ese poller.

Este entorno no ofrece producción HA. Siguen pendientes: más de una réplica del control plane, claims/leases/fencing, transporte HTTP/ACK para eventos, cold resume, Helm, Ingress/ALB y storage de artifacts. Los nodos Auto Mode pueden actualizarse/reciclarse durante la vida del entorno.

## Referencias AWS

- [EKS Auto Mode: identidad IAM y políticas requeridas](https://docs.aws.amazon.com/eks/latest/userguide/auto-learn-iam.html)
- [EKS Auto Mode: habilitar NetworkPolicy](https://docs.aws.amazon.com/eks/latest/userguide/auto-net-pol.html)
- [EKS Auto Mode: etiquetar subnets](https://docs.aws.amazon.com/eks/latest/userguide/tag-subnets-auto.html)
- [AWS provider: contraseña maestra de RDS administrada por Secrets Manager](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/db_instance)
