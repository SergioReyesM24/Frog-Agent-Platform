# Evaluación manual de PR desde el front — 01/11/2026

## Alcance y resultado

Primera entrega de la [evaluación de cambios](../guides/change-evaluations.md):
admisión durable de PR/SHA, tarea y criterios; entorno configurado con espera de
readiness; agente de solo lectura; resultado funcional estructurado; historial,
informe, descarga y acceso a logs en Repositorios. No hay despliegue automático,
corrección acotada, aprobación ni merge automáticos. No se añadió ningún Protocol.

Git, GitHub, SQL, CLI, Azure y aplicación fueron reales. No se sustituyeron el
agente, el navegador ni las respuestas de red. Las pruebas automatizadas se
registran aparte. No se declara aceptación completa del navegador local Windows.

| Recorrido real | Identidad | Resultado observado |
|---|---|---|
| Local, primer lanzamiento desde UI | `ef44317ee9734de48e7c79759667a7a3` | Falló al tratar el SHA como rama de Git. Se corrigió la admisión para guardar rama y SHA por separado y se añadió regresión. Se conserva el intento. |
| Local, Git corregido | `8675442bd3ff4df09153b8b87c80125e` | Ejecución SUCCESS; criterio INCONCLUSIVE. Las herramientas de navegador heredadas del perfil local no estaban disponibles. |
| Local, perfil CLI aislado | `54d7764646304b8bb4b30515aa9ac94f` | Ejecución SUCCESS; INCONCLUSIVE. Playwright instalado, pero el sandbox de solo lectura rechazó la creación del perfil/artifacts temporal de Chromium con EPERM. No se desactivó el sandbox para convertirlo en PASS. |
| Compose, agente en runner Docker | `c3eb234c314949029f49ab959e8d44ca` | Ejecución SUCCESS. THRESHOLD PASS en escritorio y móvil 390 px; AZURE INCONCLUSIVE tras errores visibles 401/502 en el chat. Agregado INCONCLUSIVE. |
| Docker, control funcional negativo | `67b8333110ce48d8b5cadbbd18fc6dfd` | Ejecución SUCCESS; funcional FAIL. Un requisito deliberadamente falso exigía etiqueta opcional con cinco unidades; el navegador observó obligatoria. No se modificó la aplicación para el control. |
| EKS, lanzamiento desde UI con ticket completo | `573527601c3eef7a4718cdbdab4f8f0b` | Ejecución SUCCESS; AC01, AC02 y AC04 PASS; AC03 INCONCLUSIVE. Agregado INCONCLUSIVE. |
| EKS, comprobación final desde el botón de la PR y control plane corregido | `14cf1239c3051bbd947f18765b9d9d1e` | Ejecución SUCCESS; PASS para su único criterio AC01 (etiqueta/espacios, escritorio). No sustituye la evaluación anterior de cuatro criterios. |
| EKS, despliegue de otro SHA | `54ad1649a0a0487991b1568d96757be9` | Esperó el plazo durable y terminó FAILED sin ejecución de agente ni veredicto funcional. Se solicitó PR #1 contra el entorno candidato de PR #3. |

El ensayo EKS usa la PR #3 del repositorio privado autorizado
`SergioReyesM24/frog-conversation-lab`, HEAD
`e72d6ccb4a50e7ab5a732ab83a88fcc97a96f22e`, con baseline de PR #1
`668f90e9aaa3baab3fe96a38c93c0c2cc477bc0d`. La aplicación conserva su imagen
`frog-conversation-lab@sha256:89ccb0b96a79d2371a39f4c423e9099bd4e0bb4b3c8667d67685db9a2ea40bda`.
No se generó código de aplicación, otra PR, un comentario, aprobación ni merge
durante esta entrega de Frog.

## Evidencia del evaluador EKS

Ejecución remota de cuatro criterios: `repository-action-619057b58b6883239ca77a27-1`.
La comprobación final acotada usa `repository-action-63ee4c11f598b9024c458ce0-1`,
control plane final y el mismo runner por digest, con una nueva admisión explícita
y criterio AC01 guardado. Su PASS solo acredita ese criterio en escritorio.
Versión de criterios:
`450ac42796e9771954569db85bbf1a46593cd6122b44d8bbcfc763af8cb36e46`.

- AC01: etiqueta opcional con cuatro y obligatoria con cinco antes del envío;
  bloqueo visible de espacios y conservación de cantidad/fecha/justificación.
- AC02: confirmaciones desde el front con cuatro sin motivo y con cinco, seis y
  diez con motivo; recibos con sus campos. Recargar conservó el recibo y no añadió
  otro POST de confirmación. También observó errores en 0/101 y fecha pasada.
- AC03: una petición devolvió 502 y apareció Reintentar; el agente no pulsó ese
  botón, aunque el criterio lo exigía. Después obtuvo respuestas reales de Azure
  desde contextos nuevos: HTTP 200, deployment `gpt-6-luna`, identificador de
  respuesta y uso de 53/126/179 tokens en la observación registrada. Conservó
  INCONCLUSIVE por la parte de recuperación que no ejecutó.
- AC04: sesión nueva sin campos heredados, etiqueta y bloqueo de espacios en
  Chromium 390 × 844, valores conservados y ancho de documento igual al viewport.

Las observaciones por criterio son las declaradas por el agente y contrastadas
con sus logs y el recorrido del operador cuando se indica; no constituyen una
calibración del juez. El JSON válido no garantiza la veracidad de una afirmación.
No se retuvieron capturas del navegador del agente como artefactos del producto.

## Código, imágenes y comandos

Código base Frog: `958a97c06406806be7eea15943afc5573535b889`, **árbol modificado**
con trabajo previo y esta entrega, sin commit/push del repositorio de Frog. Se
conservaron hashes de todos los módulos Python empaquetados, build logs y recibos
en `docs_local/change-evaluation-20261101/` (ignorado). No se atribuye esta ejecución
a un checkout limpio de ese SHA.

- Runner reconstruido desde `Dockerfile.runner` y derivado con
  `deploy/runners/Dockerfile.browser`:
  `387229419510.dkr.ecr.eu-west-1.amazonaws.com/frog-agent-runner@sha256:824bff3cfb5964a5b76f6de9349b02792a53d3828c2c42c7c1732dbc89d6bc75`.
- Control plane que admitió/importó la evaluación EKS:
  `frog-control-plane@sha256:0c023fb7144bbb6e94303992a69a4d7b79cd354d6994140c852429bed759d531`.
- Control plane final, con ajustes de presentación y preparación de otro intento:
  `frog-control-plane@sha256:06b1fd76fa3bff679428b0fb96affa94f7850a9b2ede85961a5315b116e0902a`.
  Las actualizaciones posteriores añadieron ajustes del front y el estado
  `running` del coordinador para participar en el endpoint de salud. El código
  del evaluador ejecutado dentro del runner no cambió. Se conservan recibos de
  fuente separados para el runner y el control plane.
- Compose utilizó `frog-control-plane:evaluation-20261101-v2` y el mismo digest
  de runner; su aplicación destino fue EKS, a través del acceso de laboratorio.

Herramientas: Python 3.12, Codex CLI 0.162.1, Azure `gpt-6-luna`, Playwright 1.64.1,
Chromium 156.0.8078.4, Docker Engine 29.1.2. Comandos representativos reales:

```powershell
npm --prefix frontend run build
docker build -f Dockerfile.runner --target runner -t frog-agent-runner:evaluation-20261101-v2 .
docker build -f deploy/runners/Dockerfile.browser --build-arg RUNNER_IMAGE=frog-agent-runner:evaluation-20261101-v2 -t frog-agent-runner:evaluation-20261101-browser-v2 .
docker build -f Dockerfile.control-plane -t frog-control-plane:evaluation-20261101-v6 .
docker compose -p frog-evaluation-20261101 -f docs_local/change-evaluation-20261101/compose.json up -d
aws eks describe-cluster --name frog-dev --profile frog-dev --region eu-west-1
kubectl --kubeconfig docs_local/conversation-restore-20261101/kubeconfig.yaml --context frog-conversation-20261101 -n frog rollout status deployment/frog --timeout=180s
```

AWS: cuenta dev autorizada, perfil `frog-dev`, región `eu-west-1`, cluster
`frog-dev` ACTIVE. Se comprobó el endpoint contra el kubeconfig dedicado, sin
cambiar el contexto global. No se ejecutó Terraform apply ni se recreó el cluster.
Se permitió al control plane consultar el endpoint de identidad del laboratorio
mediante la NetworkPolicy de la aplicación. Secrets y credenciales de admin/DB
no se enviaron al evaluador.

El primer Compose con bind mount de datos Windows no arrancó porque el usuario
Linux no podía ajustar los permisos de `configuration.key`. Se migraron solo
los datos de esa prueba a un volumen Linux nuevo con su propietario correcto;
el control plane continuó sin root y con sus protecciones habituales.

La revisión real de logs descubrió un fallo de integración adicional:
`/api/health` consultaba `running` en todos los workers, pero el nuevo coordinador
no exponía ese estado. El detalle de ejecuciones quedaba sin conexión aunque
las APIs de informe/logs respondían 200. Se corrigió el lifecycle del coordinador,
se añadió una regresión del servidor con lifespan real y se comprobó HTTP 200 en
local, Compose y EKS. No se ocultó el error del endpoint de salud en el front.

## Persistencia, retries y acceso

Después de actualizar el Pod del control plane se recuperaron las dos solicitudes
EKS iniciales y el informe. Después se añadió la comprobación final acotada,
quedando tres entradas EKS en el historial. El control de SHA incorrecto mantuvo su plazo y no creó un Job.
Esto demuestra persistencia de resultados/espera; el Job principal ya había
terminado antes de esas actualizaciones. No acredita recuperación de un navegador
en curso ni cancelación de un coordinador de correcciones automático.

Replay real de la admisión EKS con el mismo cuerpo/ID: HTTP 202, mismo execution
ID y dos registros de historial antes/después. Reutilizar el ID con otro contexto:
HTTP 400. Lectura del resultado sin credencial: HTTP 401. Ningún replay lanzó otro
agente. La invalidación por cambio real de HEAD se cubre aquí con regresiones
sintéticas; no se movió una rama compartida para fabricar ese caso.

## Comprobaciones automatizadas y límites

- 62 tests Python dirigidos: evaluaciones, acciones locales/remotas y fronteras
  de proveedores. Incluyen admisión idempotente, identidad rama/SHA, resultado
  incompleto/inválido, separación ejecución/veredicto, stale y recuperación/CAS.
- 63 tests frontend, compilación TypeScript/Vite y Mypy de los 11 módulos
  implicados, sin errores. Una ejecución frontend bajo builds simultáneos agotó
  la espera de un test anterior de NativeKanban; la repetición completa pasó sin
  cambiar ese test. Las primeras pruebas nuevas necesitaron declarar jsdom.
- Local Windows conserva INCONCLUSIVE por permisos de Chromium. No acredita
  navegación real local ni se extrapola Docker/EKS a ese entorno.
- GitHub y Codex/Azure son los proveedores reales de esta entrega. Bitbucket,
  Claude y otros CLIs no se consideran validados por estas ejecuciones.
- No se ejercita el piloto corporativo, SSO, API Gateway, aprobación automática,
  despliegue automático, tres ciclos de corrección, artefactos visuales durables,
  aislamiento multi-réplica ni precisión estadística del evaluador.

## Front, descarga y limpieza

Se usó la aplicación real en el navegador: login, entrada independiente desde
Repositorios y entrada desde el informe de corrección `90d97d3ae87c400f92fa328ee9ae3160`.
**Evaluar este cambio** cerró el informe y preparó PR #3. Se consultó el HEAD antes
de la admisión, se vio la espera/progreso y se abrió la evaluación desde historial
tras las actualizaciones del control plane. Se verificaron criterios guardados,
informe renderizado y acceso a la ejecución, y se abrió Mostrar logs con el
contenido persistido. El informe descargado desde el enlace del front tiene
6.741 bytes, idénticos al reporte durable; SHA-256
`d0787183800bde37e33b328ae1c42b0968839219deb6b31dd36f0e3fd6dc4fd8`.

La captura de escritorio del informe fue inspeccionada. En presentación estrecha
se ejercitó el servicio y se midió clientWidth=scrollWidth=500 CSS px; la petición
de viewport de 390 quedó limitada por el navegador integrado a ese ancho. Sus
capturas tras redimensionar salieron en blanco, aunque el DOM permanecía accesible.
**No se acredita revisión visual del front de Frog a 390 px.** Esto es distinto
al recorrido de la aplicación mock a 390 px que sí ejecutó el agente con Chromium
real dentro del Job. La limitación de captura no se presenta como aceptación visual.

Los resultados y logs de Compose se importaron antes de detenerlo; se conserva
el volumen Linux dedicado `frog-evaluation-20261101-data`, sin borrar datos.
Se detuvieron también los cuatro procesos locales de validación, verificando
PID, comando y fecha de creación contra sus logs. Los datos, claves y evidencia
local permanecen bajo `docs_local/`, ignorado.
EKS y la aplicación se conservan para revisión del usuario; la limpieza de los
Jobs corresponde al runtime después de importar los resultados durables. No se
han retirado datos, infraestructura ni workloads ajenos al ensayo.

Comprobación al cierre: HTTP 200 de Frog y de ambos endpoints `/deployment`
(candidato y baseline, SHAs esperados), hashes Python del control plane iguales
a la fuente actual y cero Jobs en `frog-runners` después de importar los informes.
La pestaña preexistente del usuario conserva abierto el informe completo.
