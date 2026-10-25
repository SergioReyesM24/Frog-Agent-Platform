# Despliegue de infraestructura H2 — 25/10/2026

## Corte histórico del despliegue inicial

Este documento conserva la evidencia del primer despliegue. El [golden H2](h2-eks-golden-2026-10-25.md) utilizó después imágenes del código 97dbf11 y terminó correctamente; [EKS fue retirado](h2-teardown-2026-10-25.md) al cierre. RDS y el resto se conservaron por indicación del usuario.

En este corte, el sustrato AWS y el control plane de una réplica estaban desplegados en `eu-west-1` con el perfil local `frog-dev`. Esto deja preparado el entorno para las validaciones H2; **no cierra H2 ni acredita el golden**.

Terraform terminó con `64 added, 0 changed, 0 destroyed`. El state quedó en serial `384`, con `43` bloques `managed` que contienen `64` instancias. Se consultaron metadatos y recuentos; no se imprimieron valores del state, tfvars ni outputs sensibles. El state activo no contenía instancias `managed` antes del apply; no se usó el backup histórico.

La cuenta permaneció `FREE/ACTIVE` antes y después. No se cambió el plan, no se hizo upgrade y no se tocaron Organizations ni Control Tower. El saldo no se guarda en este informe. La estimación total de costes sigue pendiente de duración y uso reales; las fuentes de precio y elegibilidad están en el [preflight H2](h2-preflight-2026-10-25.md).

## Fuente y ejecución

- Código desplegado: commit `da6465363715` (`da64653`), Terraform `1.16.4`, EKS `1.34`.
- El plan guardado `h2-preflight-20261025.tfplan` indicaba `64 create`, una lectura de datos y cero updates/deletes. Su validación se realizó desde el directorio Terraform `dev`; el `variables.tf` del commit coincide con el contenido validado para el plan (SHA256 `93C019FED4CA2FDBB38F8036F1F6874F670697B7B02F6C1C87F73A4E85E0927D`).
- Se crearon VPC/subredes, NAT, EKS, RDS, los dos repositorios ECR, IAM/KMS, Secrets Manager y CloudWatch. Antes del apply, el inventario objetivo no mostraba EKS, VPC de proyecto, RDS ni esos repositorios.
- Después del apply: EKS `ACTIVE`, RDS `available`, cifrado habilitado y sin acceso público; dos repositorios ECR y una VPC de proyecto.
- La salida IPv4 actual estaba cubierta por el CIDR configurado para el endpoint. No se registra la IP ni el CIDR local.

El log completo de Terraform permanece local y protegido en `docs_local/h2_20261025/terraform-apply-20261025.log`; no se añadió al repositorio.

## Kubernetes y artefactos

Se creó un kubeconfig dedicado en `docs_local/h2_20261025/private/kubeconfig.yaml`, con contexto `frog-dev-h2`. El contexto Kubernetes predeterminado no se modificó. El state, plan, kubeconfig, logs y staging local tienen ACL restringida al usuario local, SYSTEM y Administradores. Los archivos temporales de Secret se vaciaron después de aplicarlos; el directorio local sigue protegido.

Se crearon los namespaces `frog` y `frog-runners`. La publicación se realizó con `scripts/Publish-FrogEcrImages.ps1 -Apply`, usando el tag inmutable `h2-da64653`:

| Imagen | Digest ECR | Uso observado |
| --- | --- | --- |
| `frog-control-plane` | `sha256:b7b28d10a5d12044581dc4ce4e59d924f30e392ca749cf4547498c32dfff9aca` | Desplegada; una réplica lista |
| `frog-agent-runner` | `sha256:2c3cfc5bcfbcf75a29aa3a05d41f65dd99ca818b0f58eddd3108f158a74e1e12` | Publicada en ECR; aún no ejecutada por un Job de agente |

Comprobaciones del control plane después del rollout correctivo `Recreate` de las referencias Git:

- Deployment `frog`: una réplica deseada y lista; `/api/health` respondió HTTP 200.
- Una consulta `SELECT 1` ejecutada desde el contenedor confirmó conexión a RDS.
- El `GIT_WRITE_USER` opcional estaba ausente al primer arranque; se añadió la clave `username` ya existente en `.env` al Secret `frog-github` y se hizo un único rollout. Después del rollout se verificó la presencia booleana de `GIT_WRITE_USER` y `GIT_WRITE_TOKEN`, sin mostrar sus valores.
- El control plane puede crear Jobs y leer `pods/log` en `frog-runners`; no puede leer Secrets en `frog-runners` ni en `frog` mediante la API de Kubernetes. Antes del inicio de los probes H2 no había Jobs en `frog-runners`.

## Alcance de configuración y secretos

`deploy/kubernetes/config.dev.json` es configuración local ignorada por Git. Quedó acotada antes de iniciar el control plane:

- Linear filtra por el proyecto `Prueba codex` (`ebf81bcf-3b1b-4316-9f27-1a576f4d1558`) y la etiqueta de entrada única `h2-eks-ready-20261025`; su binding apunta al alias `Prueba-codex` y a `main`.
- Se omitió el bloque superior `github`, por lo que no se inicia el poller de descubrimiento de PR abiertas. Esto evita reexaminar PR #6/#7 con la base de datos nueva.
- La publicación de PR permanece configurada explícitamente en `repositories.Prueba-codex.pull_request` para GitHub, con el token del control plane. El endpoint y la identidad de la conexión coinciden con el repositorio configurado.

Secrets aplicados, referidos por nombre y rol:

| Namespace | Secret | Claves | Consumidor |
| --- | --- | --- | --- |
| `frog` | `frog-control-plane` | `database-url` | Control plane; obtenido del Secret administrado por RDS mediante `Set-FrogControlPlaneDatabaseSecret.ps1` |
| `frog` | `frog-linear` | `api-key` | Control plane |
| `frog` | `frog-github` | `token`, `username` | Control plane |
| `frog-runners` | `frog-agent` | `azure-key` | Jobs de agente/review |
| `frog-runners` | `frog-git-write` | `username`, `token` | Jobs que publican cambios Git |
| `frog-runners` | `frog-git-read` | `username`, `token` | Jobs de review |

`GITHUB_TOKEN` es también la fuente de `GIT_WRITE_TOKEN` en la configuración existente; el mismo valor se usa para la API en el control plane y como credencial Git write en runners. No se crearon credenciales ni se ampliaron scopes. La clave de Linear y la URL de base de datos no se entregan a los runners. La imagen y el ServiceAccount no les proporcionan kubeconfig ni credenciales administrativas.

## Pendiente

- **H2-02 restore sigue abierto.** El despliegue y la conexión a RDS no sustituyen la evidencia de recuperación/restauración.
- H2-03–05 siguen en ejecución. El agente de validación recibió autorización para probes de red, permisos y restore en `docs_local/h2_20261025/preflight/`; no debe reiniciar el control plane ni usar el fixture antiguo. Este informe no anticipa sus resultados.
- La convergencia efectiva de NetworkPolicy y el aislamiento de Jobs todavía no se concluyen aquí. El estado del YAML no basta como evidencia de aislamiento.
- No se ejecutó un agente ni un golden. Por tanto, no se registran argv efectivos, versión del CLI en runtime, modelo/razonamiento efectivos, tarea, PR o publicación. Esos datos se deben observar en la validación golden autorizada por separado.
- No se destruyeron recursos; la decisión de retención/limpieza queda para el cierre del golden.

La configuración AWS y los logs operativos usados por este informe son locales o ignorados por Git. El informe no contiene credenciales, IDs de cuenta, ARNs, direcciones IP ni outputs de state.
