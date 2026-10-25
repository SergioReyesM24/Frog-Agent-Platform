# Validación opt-in de conversaciones en EKS

El [golden real H2](../validation/h2-eks-golden-2026-10-25.md) del 25/10/2026 acreditó las continuaciones y recuperaciones en EKS con integraciones reales. Los fixtures descritos debajo son otro recorrido opt-in y no se presentan como esa evidencia. Para repetirlos se requiere autorización del cluster, sus recursos y credenciales. No requiere Terraform ni crea infraestructura AWS. Mantener el control plane en una réplica.

## E2E equivalente a kind con fixtures

Los tests `test_conversation_kubernetes_integration.py` se pueden ejecutar desde un host de pruebas con ruta privada hacia Pods/Services y una IP alcanzable desde los Jobs. Levantan listeners temporales Git/HTTP en ese host, PostgreSQL efímero y namespaces temporales: no son todavía Linear/GitHub reales. El fixture requiere permisos de namespaces, Jobs, logs, Services/Endpoints, Secrets de prueba y port-forward de PostgreSQL. No usa pods/exec.

Después de autorizar, preparar un kubeconfig **dedicado** al contexto EKS de pruebas y una imagen inmutable que contenga este código. No cambiar el contexto por defecto. Publicar/cargar la imagen requiere las credenciales y autorización del entorno; esta guía no publica nada automáticamente.

```powershell
$env:KUBECONFIG = 'RUTA_KUBECONFIG_EXCLUSIVO_DE_PRUEBAS_EKS'
kubectl config current-context # comprobar manualmente el cluster autorizado
$env:FROG_CODEX_KUBERNETES_E2E = '1'
$env:FROG_KUBERNETES_IMAGE = 'REGISTRY/runner@sha256:DIGEST'
$env:FROG_KUBERNETES_IMAGE_PULL_POLICY = 'IfNotPresent'
$env:FROG_KUBERNETES_HOST_IP = 'IP_PRIVADA_HOST_DE_TEST_ALCANZABLE_DESDE_PODS'
$env:FROG_CONVERSATION_PROOF_DIR = (Resolve-Path docs/validation).Path
# AZURE_OPENAI_API_KEY ya presente en el entorno; no escribir su valor en argumentos.
.venv/Scripts/python.exe -m pytest -q tests/runtime/test_conversation_kubernetes_integration.py
```

Kind usa `image_pull_policy=Never` por defecto. En EKS, la imagen debe ser accesible por la identidad de pull de los nodos; no se inyectan credenciales administrativas al runner. Adaptar las políticas de red de pruebas a esos listeners y al proveedor. La IP Docker Desktop de la guía kind no sirve como IP EKS. Un portátil sin conectividad de VPC no cumple esta topología: ejecutar el test desde un host privado autorizado o preparar ese acceso antes.

Al terminar, comprobar ausencia de Jobs/Pods con label `frog.dev/managed=runner` en los namespaces de la prueba y su eliminación. Los ficheros de evidencia contienen identidades y resultados, no payloads de checkpoint.

## Golden E2E con servicios reales (siguiente validación)

Preparar ticket Linear y repositorio GitHub dedicados, credenciales mínimas y autorización explícita para sus efectos externos. Desplegar Frog con PostgreSQL operado, referencias de Secrets del runner, configuración de retención y una imagen/versión Codex verificadas. No entregar la DB ni tokens Linear/GitHub administrativos al Job.

1. Ticket Linear → ejecución inicial → nuevo Job → Codex → commit publicado → una PR.
2. Abrir la conversación desde la ejecución, conservar un nonce solo en el mensaje y comprobar SSE/refresh.
3. Enviar follow-up → otra Execution y Job → mismo provider session → contexto real → commits progresivos en la misma rama/PR; ejecutar review si la política la exige.
4. Reiniciar el control plane con el Job activo y repetir con el Job terminado offline: adoptar el mismo runtime sin crear otra execution.
5. Verificar checkpoint durable antes de cleanup, límites y retención; cero Jobs/Pods de runner al terminar; no duplicar PR ni comentarios/transiciones del ticket.

Este procedimiento no acredita todavía la integración real Linear/GitHub ni el aislamiento de red EKS. El hito actual se cierra sobre Docker/kind y las garantías comprobadas de single-replica.
