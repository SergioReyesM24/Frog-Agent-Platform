# H2: bloqueo de red desde el arranque — 25/10/2026

## Fallo observado

El probe sin credenciales en `frog-runners` detectó TCP/5432 de RDS accesible a +0,04 s y +0,55 s. Desde +1,05 s quedó bloqueado; DNS, Frog:8000 y HTTPS público funcionaron. Fueron 62 muestras durante 60 s. El nodo pertenecía al pool integrado y ya estaba activo: el fallo ocurrió también en un nodo caliente.

El resultado es **FAIL**, aunque la política convergiera. El JSONL y placement originales permanecen protegidos en `docs_local/h2_20261025/preflight/`; no contienen una prueba de aislamiento desde el primer paquete. No se admitieron tareas reales del golden antes de corregir este gate.

## Cambio concreto

`KubernetesJobSettings.node_selector` configura el Pod template de tareas, reviews y acciones. Es un campo del adaptador concreto; no cambia el spec portable, los Protocols ni la identidad/adopción de Jobs. El selector omitido conserva el comportamiento genérico.

El publicador EKS deriva del manifiesto `frog-runners-nodepool.yaml` el nombre, referencia NodeClass y selector. Verifica el endpoint Kubernetes contra Terraform y el Access Entry EC2 existente con `AmazonEKSAutoNodePolicy`; clona el spec del NodeClass integrado y cambia el perfil a `DefaultDeny`. El pool usa on-demand, límite de 4 vCPU y consolidación solo cuando está vacío. El Deployment temporal de Frog queda fijado a `general-purpose`; el manifiesto genérico permanece utilizable en otros clusters.

Se comparó con esperar la convergencia antes de ejecutar el agente: ese gate operativo no elimina el acceso inicial del Pod. Se eligió DefaultDeny con placement explícito de los workloads actuales. Un taint con tolerations daría exclusividad también frente a Pods futuros, pero añade configuración; este ensayo exige fijar también el verificador PITR a `general-purpose`. No acredita exclusividad para workloads futuros sin selector.

## Validación de la implementación

- Kubernetes runtime, agente y review: **66 tests y 9 subtests PASS**; incluyen selector en los tres workloads y adopción tras perder la respuesta de creación.
- Mypy: **153 fuentes PASS**. Ruff lint de los archivos Python modificados: PASS. El formatter conserva diferencias preexistentes; no se reformatearon archivos ajenos al cambio.
- PowerShell parse, estructura YAML y `git diff --check`: PASS.
- Lecturas reales: rol del NodeClass integrado con Access Entry **EC2** y política AutoNode de cluster, sin cambios IAM.
- JSON Schema local obtenido de los CRDs: PASS; este paso por sí solo no evalúa CEL/admission.
- Dos comandos independientes `kubectl apply --dry-run=server`, con kubeconfig dedicado y contexto explícito: **PASS** para NodeClass y NodePool, sin crear recursos. Un intento compuesto anterior fue rechazado antes de ejecutar por la política de comandos; las lecturas y validaciones separadas se ejecutaron correctamente.

## Gate pendiente al guardar el cambio

Falta publicar las imágenes de este código, aplicar el pool y medir un Pod en un nodo nuevo con el NodeClass efectivo `DefaultDeny`. El primer intento debe usar una IP privada RDS resuelta por el operador, sin DNS previo en el Pod. RDS debe permanecer bloqueado en todas las muestras; DNS, Frog y HTTPS deben converger. La implementación y los dry-runs no cierran H2-05.

Fuentes: [NodeClass](https://docs.aws.amazon.com/eks/latest/userguide/create-node-class.html), [NodePool](https://docs.aws.amazon.com/eks/latest/userguide/create-node-pool.html) y [selección de workloads](https://docs.aws.amazon.com/eks/latest/userguide/associate-workload.html).
