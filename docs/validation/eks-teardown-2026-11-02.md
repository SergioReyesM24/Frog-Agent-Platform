# Retirada de EKS — 02/11/2026

Por petición expresa del propietario se ha eliminado el clúster `frog-dev` en `eu-west-1`, usando el perfil AWS `frog-dev`. La comprobación final de AWS confirma que el clúster ya no aparece y que no quedan instancias EC2 no terminadas en su VPC. Terraform confirma cero recursos restantes bajo `module.eks`.

Antes del borrado se verificaron cero tareas, acciones y reviews durables activas, cero Jobs de runners y cero servicios LoadBalancer. Los resultados de la aceptación de Nueva tarea ya estaban importados en PostgreSQL. Se retiraron los namespaces `frog`, `frog-runners` y `frog-conversation-lab`, el NodePool/NodeClass personalizados y los port-forwards de esta instalación. No se cambió el contexto Kubernetes global.

Para conservar RDS se siguió el procedimiento de retirada parcial documentado: override temporal `ingress = []` en `aws_security_group.postgres`, plan completo revisado con 0 altas, 1 cambio y 0 bajas, y apply. Después se generó y revisó un plan destroy dirigido al módulo EKS: exactamente 37 bajas, todas dentro de `module.eks`, sin RDS, VPC/NAT ni ECR. El apply terminó con `0 added, 0 changed, 37 destroyed`. El override se archivó en el directorio privado de evidencia y se retiró del directorio Terraform; la configuración fuente conserva la receta para una futura recreación autorizada.

Verificación final: RDS `available`, privada y cifrada; datos/configuración/historial conservados. VPC, NAT y repositorios/imágenes ECR permanecen y conservan sus costes correspondientes. Frog en el puerto 8093 y la aplicación del laboratorio en 8101 dejan de estar disponibles al retirar sus workloads. No se borraron PRs, repositorios Git, evidencias locales ni volúmenes Docker de aceptación.

Los comandos AWS utilizaron explícitamente `--profile frog-dev --region eu-west-1`. Los comandos Kubernetes usaron el kubeconfig dedicado y contexto `frog-conversation-20261101`. Planes, logs y resultado estructurado de verificación se conservan bajo `docs_local/eks-teardown-20261102/`, ignorado por Git. No se ejecutó un destroy total del entorno ni se modificó el state manualmente.
