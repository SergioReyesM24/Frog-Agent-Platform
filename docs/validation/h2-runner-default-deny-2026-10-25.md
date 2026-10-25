# H2: bloqueo de red desde el arranque — 25/10/2026

## Fallo observado

El probe sin credenciales en `frog-runners` detectó TCP/5432 de RDS accesible a +0,04 s y +0,55 s. Desde +1,05 s quedó bloqueado; DNS, Frog:8000 y HTTPS público funcionaron. Fueron 62 muestras durante 60 s. El nodo pertenecía al pool integrado y ya estaba activo: el fallo ocurrió también en un nodo caliente.

El resultado inicial fue **FAIL**, aunque la política convergiera. El JSONL y placement originales permanecen protegidos en `docs_local/h2_20261025/preflight/`; no contienen una prueba de aislamiento desde el primer paquete. No se admitieron tareas reales del golden antes de corregir este gate.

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

## Cold probe con DefaultDeny

El 25/10/2026 se ejecutó el primer probe en frío tras publicar el runner y crear el pool dedicado. El preflight confirmó NodeClass y NodePool `frog-runners-deny` Ready, `networkPolicy=DefaultDeny`, `frog.dev/network-profile=runner-default-deny`, cero nodos y cero NodeClaims del pool antes del Job. El Pod `frog-h2-net-aecd1f1df6-j7sh4` se asignó a un nodo nuevo del pool; el placement guarda `jobCreatedAt=2026-10-25T19:36:52Z`, `nodeCreatedAt=2026-10-25T19:38:16Z`, `podStartTime=2026-10-25T19:38:16Z`, `nodePoolEmptyBeforeScheduling=true`, `nodeClaimsEmptyBeforeScheduling=true` y `nodeClassNetworkPolicy=DefaultDeny`.

Resultado TCP real del probe: **PASS**. La primera operación dentro del Pod fue el connect directo a la IPv4 privada RDS `10.42.16.67`, sin DNS previo; devolvió `blocked_timeout` a +0.50 s. RDS quedó bloqueado en las 30/30 muestras, sin estados reachable ni indeterminados. DNS tuvo `dns_timeout` en la primera respuesta (+1.50 s) y resolvió desde +2.90 s; CP:8000 y HTTPS público:443 conectaron desde sus primeras muestras y las tres rutas permitidas convergieron en 30 observaciones.

Artefactos exactos:

- `docs_local/h2_20261025/preflight/frog-h2-net-aecd1f1df6.jsonl` — eventos y resumen del probe.
- `docs_local/h2_20261025/preflight/frog-h2-net-aecd1f1df6-placement.json` — `podStartTime`, Job, nodo, NodePool/NodeClass, NodeClaims y `PolicyEndpoint`.
- `docs_local/h2_20261025/preflight/frog-h2-net-aecd1f1df6-nodepool-before.json`, `...-nodeclass-before.json`, `...-nodes-before.json` y `...-nodeclaims-before.json` — estado de placement antes del cold start.
- `docs_local/h2_20261025/preflight/rds-target-resolution.json` — endpoint e IPv4 resueltos desde el CP antes del probe.
- `docs_local/h2_20261025/preflight/h2-02-05-runtime-evidence.json` — resumen local de red y lifecycle.

El wrapper guardó todas las evidencias y limpió el Job y ConfigMap, pero devolvió exit 1 al comparar timestamps UTC convertidos por PowerShell según cultura `es-ES`. La comparación guardada se auditó independientemente con `DateTimeOffset` (`nodeCreatedAfterJob=true`, `podStartedAtOrAfterNode=true`); el helper ya quedó corregido. La auditoría independiente aceptó el gate con el resumen del probe; no se repitió el cold probe porque el pool ya estaba caliente.

## Lifecycle sintético y permisos efectivos

Las pruebas se ejecutaron en serie desde el CP, usando la identidad de ServiceAccount real, `KubernetesAgentRunner` y RunStore RDS; no hubo issue de tracker ni agente/golden real. Los tres escenarios están separados del T1 del golden:

- Cancelación: `3da47a33f97443a6b1d5204b75522538`; handler 200/CANCELLING, estado durable CANCELLED, workflow step importado, cleanup runtime y Job/Pod ausentes.
- Timeout: `85634c5b3ebd4722874267bfd3f5a831`; estado durable FAILED con `Agent execution timed out`, step importado, cleanup y Job/Pod ausentes.
- OOM: `4e1329ff20ed4183b60471d139cc1f24`; `OOMKilled`, exit 137, log sintético capturado, estado durable FAILED, cleanup y Job/Pod ausentes.

La comprobación efectiva de RBAC permanece en `docs_local/h2_20261025/preflight/rbac-effective.json`: permite create/get/list/delete Jobs, get/list Pods y get Pods/log; deniega get/list Secrets. Error de evaluación: false en las nueve comprobaciones.

## RDS: backup y PITR

Consulta AWS de solo lectura guardada en `docs_local/h2_20261025/preflight/rds-backup-status-pre-t1.json`: RDS `available`, retención de un día, cifrado, acceso privado, backup automatizado activo y un snapshot automatizado `available`/cifrado de 20 GiB. El canary fuente es `86bd947f-e835-4980-9cdd-17a3afe60775`, registrado en `rds-canary-source.json`.

PITR real se verificó sobre el **histórico T1 inicial**: WorkItem `SER-21` / `linear-workspace`, db_id `4`; execution `d86d0224-b0eb-4332-a13b-d6f005d9b915`; conversación `51d257f3-017f-4634-b2a1-494e8f9c078a`; base SHA `9888fa87e2606f96e8f43b4121425d2555e1d161`; result SHA inicial `3bd165ed0c14048633f32638ea15b5ad7531e566`; terminó `2026-10-25T19:51:22.848982+00:00`. El golden tuvo después una continuación de review con SHA final distinto; esta evidencia histórica no afirma el SHA final del golden.

El primer intento de PITR con `ManageMasterUserPassword` fue rechazado por RDS (`InvalidParameterValue`, engine `postgres`) antes de crear el destino. El inventario de AWS confirmó NotFound para el mismo ID. Se reintentó una sola vez, con el mismo target `frog-h2-restore-20261025-t1-initial` y punto exacto `2026-10-25T19:51:24.0000000+00:00`, sin ese parámetro; luego de quedar `available`, `ModifyDBInstance --manage-master-user-password --apply-immediately` funcionó sobre el clon aislado. La documentación de AWS marca esta gestión al modificar como disponible para todos los motores; PITR con contraseña administrada directamente sí tiene restricciones para PostgreSQL. No se tocó el origen.

El Job verificador `frog-h2-pitr-e7cd73ccd8e9` usó el runner fijado por digest y `nodeSelector karpenter.sh/nodepool=general-purpose`; el cliente accedió al clon privado con secreto propio inyectado temporalmente. **PASS**: canary, esquema Frog, WorkItem exacto, execution histórico `SUCCESS` con SHAs, conversación/turno exactos; las comprobaciones de restauración son positivas y `databaseProbeError=false`. No se usaron counts globales. Job, Pod y Secret temporal quedaron limpiados. Evidencia: `docs_local/h2_20261025/preflight/frog-h2-pitr-e7cd73ccd8e9-evidence.json`.

Después de revisar el PASS se borró el DB instance temporal. La consulta de backups automáticos retenidos no devolvió registros; queda la excepción del snapshot descrita a continuación. Readback de `2026-10-25T20:24:47.8071136+00:00` confirma target instance NotFound, sin registros en `DescribeDBInstanceAutomatedBackups`, y origen `available` con metadata estática igual al baseline previo a T1 (privado/cifrado, retención de un día, mismo subnet group y security group). `LatestRestorableTime` avanzó normalmente. En ese corte, AWS todavía listaba el snapshot automático cifrado de 20 GiB `rds:frog-h2-restore-20261025-t1-initial-2026-10-25-20-10`, creado `2026-10-25T20:10:24.939000+00:00`; el intento único de borrarlo fue rechazado (`InvalidDBSnapshotState: automated snapshots cannot be deleted`). No se recreó el clon ni se modificó la retención del origen; se documenta como residual de AWS con posible cargo mientras permanezca almacenado; no se verificó una fecha de expiración. Evidencia exacta: `docs_local/h2_20261025/preflight/rds-target-cleanup-readback.json`, `rds-snapshot-delete.json` y `rds-origin-post-restore.json`; el guard `rds-pitr-request.json` conserva estado `deleted` (`deletedAtUtc=2026-10-25T20:20:47.1273684+00:00`).

El helper de cleanup tuvo exit 1 después de que AWS había confirmado la eliminación del clon, al intentar asignar una propiedad local opcional `deletedAtUtc` no definida en el objeto JSON. Se corrigió con `Add-Member` y el guard quedó actualizado; no se repitió la eliminación externa. No iniciar H3. H2 no se cierra por convergencia de red: además del PASS frío y lifecycle sintético, quedó acreditado PITR de datos Frog reales, con el límite explícito del snapshot automático residual.

Fuentes: [NodeClass](https://docs.aws.amazon.com/eks/latest/userguide/create-node-class.html), [NodePool](https://docs.aws.amazon.com/eks/latest/userguide/create-node-pool.html), [selección de workloads](https://docs.aws.amazon.com/eks/latest/userguide/associate-workload.html), [ModifyDBInstance](https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_ModifyDBInstance.html), [settings de credenciales administradas](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_ModifyInstance.Settings.html), [borrado de DB instance](https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_DeleteDBInstance.html) y [borrado de snapshots](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_DeleteSnapshot.html).

## Lectura final tras la retirada

La consulta de snapshots automatizados del clon del 25/10 a 21:41:39Z devolvió una lista vacía. La visibilidad residual anterior y el rechazo de borrado individual quedan como historia del ensayo, no como un snapshot conservado al cierre. Evidencia local mínima: docs_local/h2_20261025/private/h2-06-pitr-snapshot-final-readback.json.

Después del golden se retiraron EKS y sus nodos; RDS y sus datos se conservaron por indicación del usuario. [Retirada y state final](h2-teardown-2026-10-25.md), [costes](h2-costs-2026-10-25.md). No se ejecutó H3.
