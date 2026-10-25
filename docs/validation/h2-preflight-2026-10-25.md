# H2 preflight — EKS

Fecha: 25/10/2026. Este informe acredita la preparación anterior al despliegue: consultas de solo lectura con `frog-dev` y un plan local nuevo, sin `apply`. Después de revisar esta preparación, el usuario autorizó desplegar los recursos necesarios con las plantillas y scripts existentes, manteniendo la cuenta en FREE y sin convertirla a Paid. H2-01 conserva pendientes las comprobaciones de permisos efectivos, acceso al endpoint y protección del state; el despliegue y su consumo se documentarán por separado.

## Camino existente y perfil

- La guía [AWS/EKS con Terraform](../guides/aws-eks-terraform.md) describe el stack ya versionado: VPC, EKS Auto Mode, ECR, RDS, IAM y CloudWatch. El recorrido de creación es `terraform init`, `terraform plan -out dev.tfplan`, inspección con `terraform show dev.tfplan` y, solo tras revisión, `terraform apply dev.tfplan`.
- No hay un script versionado que cree el cluster en un solo paso. `scripts/Publish-FrogEcrImages.ps1` publica las imágenes y puede aplicar los manifiestos después del despliegue de infraestructura; no crea EKS.
- El historial local de PowerShell muestra que el despliegue de Frog usó el perfil `frog-dev`: `aws login --profile frog-dev`, selección de `AWS_PROFILE=frog-dev`, operaciones Terraform y `aws eks update-kubeconfig`. No se imprimieron otras líneas del historial.
- El `terraform.tfvars` local configura `environment=dev`, `cluster_name=frog-dev`, `aws_region=eu-west-1`, Kubernetes 1.34 y una instancia RDS `db.t4g.micro`. Se omitieron los valores de red y cualquier dato de cuenta.
- Terraform configura la región desde `var.aws_region`; por tanto, el `us-east-1` predeterminado del perfil no sustituye la región `eu-west-1` del stack. La guía pasa explícitamente región y nombre del cluster al comando de kubeconfig.

## Autenticación y contexto local

- AWS CLI 2.37.4 y Terraform 1.16.4 están instalados. Tras `aws login --profile frog-dev`, STS confirma autenticación. El plan se ejecutó con `AWS_PROFILE=frog-dev` y región explícita `eu-west-1`; no se publicó el identificador de cuenta.
- El account plan está en estado **FREE/ACTIVE**. AWS incluye Amazon EKS, EC2, ECR, RDS, VPC, CloudWatch, IAM y Secrets Manager en la lista de servicios disponibles para el Free Tier. `ListClusters` también respondió en `eu-west-1`. No se invocó `CreateCluster`, por lo que esto acredita disponibilidad del servicio, no permisos efectivos de creación. No se cambió el account plan ni se modificaron permisos IAM. Véase [servicios disponibles en Free Tier](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html) y [condiciones del Free account plan](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html).
- Hay variables locales configuradas para Azure OpenAI, GitHub/Linear y Git; solo se comprobó la presencia de sus nombres, no su validez, alcance ni autorización desde el runner EKS.
- En `infra/terraform/environments/dev/` existen `terraform.tfvars`, `dev.tfplan`, `terraform.tfstate` y `terraform.tfstate.backup`. Del tfvars solo se leyeron `environment`, `cluster_name`, `aws_region`, versión Kubernetes y clase RDS; no se imprimieron los datos de red. El state activo tiene formato v4, serial 318, 0 recursos y 0 outputs. El backup tiene serial 240 y 56 recursos, incluidos un VPC, un EKS, un RDS y dos repos ECR; sus outputs indican `eu-west-1`/`frog-dev` y coinciden con la cuenta activa, pero no se usaron como state de entrada. No se leyeron valores del plan ni atributos del state/backup. La guía confirma backend local y pide proteger el state; para compartir el stack o usarlo persistentemente se requiere state remoto cifrado con locking.

## Validación offline

- `terraform fmt -check -recursive infra/terraform`: PASS, sin archivos que requieran formato.
- `terraform -chdir=infra/terraform/environments/dev validate`: PASS, configuración válida.
- El preflight Terraform Test de CIDR pasó 8 casos y `git diff --check` pasó; véase la sección de validación del CIDR más abajo.
- `terraform plan -input=false -no-color -out h2-preflight-20261025.tfplan`: PASS, creado localmente desde el state activo vacío. El archivo está ignorado por Git y no se debe publicar. Plan JSON: formato 1.2; base commit `e613543` más la versión de trabajo de `variables.tf` (SHA-256 `93C019FED4CA2FDBB38F8036F1F6874F670697B7B02F6C1C87F73A4E85E0927D`).
- Resumen del plan: **64 create, 0 update, 0 delete**, y una lectura de data source. Tipos: VPC, 4 subnets, IGW, NAT Gateway/EIP, rutas/SG, EKS + access entry, RDS, 2 ECR, IAM, KMS, Secrets Manager/rotación y CloudWatch. No aparecen recursos de import ni reemplazos.

`fmt`, `validate` y la prueba CIDR son locales. `plan` consultó APIs de lectura en AWS pero no crea recursos. No se ejecutaron pruebas de despliegue ni se consultaron valores secretos.

## Validación del CIDR del endpoint

La revisión encontró que la validación original aceptaba `0.0.0.0/0` y IPv6. Ya se corrigió en el workspace: `cidrnetmask` limita la entrada a IPv4 y el prefijo debe ser `/1`–`/32`; el ejemplo `/32` no es el único prefijo permitido. La guía EKS ahora explica esa regla. La configuración actual tiene un CIDR establecido, cuyo valor se omite aquí.

El fixture `infra/terraform/environments/dev/tests/endpoint-cidrs/` copia la validación real de variables a un módulo temporal sin proveedor AWS. Su `terraform test` pasó **8 casos**: acepta `/32`, `/16` y listas IPv4; rechaza `0.0.0.0/0`, IPv6, CIDRs inválidos, lista vacía y listas mixtas inválidas. También pasaron `terraform fmt -check` y `git diff --check`. No se requiere un Protocol ni otra abstracción.

## Reconciliación del state con AWS

Consultas de lectura en `eu-west-1`, filtradas a nombres/tags del stack Frog:

- EKS `frog-dev`: ausente; `ListClusters` respondió sin error.
- VPC con tags `Project=Frog-Agent-Platform` y `Environment=dev`: 0.
- Instancias RDS en la región: 0.
- Repositorios `frog-control-plane` y `frog-agent-runner`: ausentes.
- Log group `/aws/eks/frog-dev/cluster`: ausente.

Por tanto, el backup Terraform es histórico y no corresponde a recursos activos consultados. El nuevo plan parte del state vacío actual y propone crear 64 recursos, sin cambios ni destrucciones.

## Costes orientativos

No se calcula un total: falta fijar el tiempo de vida del entorno, el consumo de runners y el volumen de tráfico. La tarifa publicada de EKS estándar es **USD 0,10 por cluster-hora**, unos USD 72 por 30 días si el cluster queda encendido continuamente, antes de Auto Mode y cómputo EC2. Auto Mode cobra además según tipo/duración de instancias; el NAT cobra por gateway-hora, GB procesado y transferencia; RDS suma horas de instancia, almacenamiento, I/O y backups. Referencias oficiales: [precios EKS](https://aws.amazon.com/eks/pricing/), [precios VPC/NAT Gateway](https://aws.amazon.com/vpc/pricing/) y [precios RDS PostgreSQL](https://aws.amazon.com/rds/postgresql/pricing/). Estos importes no se aplican todavía: el plan no crea recursos.

## Pendiente para H2-01

1. Mantener la restricción confirmada: cuenta FREE, sin conversión a Paid ni compromisos de pago. El usuario autorizó el despliegue para el ensayo; registrar consumo de créditos, duración y limpieza durante H2, sin conservar recursos innecesarios al terminar.
2. Revisar el permiso de creación para EKS/Auto Mode, Access Entries/IAM, VPC/NAT, ECR, RDS/Secrets Manager y CloudWatch. La consulta de servicios y el plan no prueban las llamadas `Create*`.
3. Confirmar el alcance de red para el endpoint Kubernetes y la conectividad desde runner a Git/modelos; la validación local de CIDR ya está cerrada. Revisar el plan resultante antes de cualquier `apply`.
4. Decidir y proteger el destino del state para el uso previsto. El stack no tiene backend remoto y hay state/plan locales existentes que deben reconciliarse con la identidad y el estado AWS actuales antes de generar o aplicar un plan nuevo.
5. Verificar que las credenciales configuradas para los pilotos autorizados permiten acceder a los repositorios/forge y al proveedor de modelo desde el runtime EKS. La mera presencia de variables de entorno no demuestra acceso.

H2-02–06 quedan en espera de H2-01. En particular, aún no hay evidencia de un despliegue EKS vigente ni de backups, recovery, límites efectivos de red, golden real o costes medidos.
