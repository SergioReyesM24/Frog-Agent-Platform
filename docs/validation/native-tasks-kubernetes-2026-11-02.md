# Nueva tarea con Kubernetes/EKS — 02/11/2026

## Resultado

«Ejecuciones → Nueva tarea» admite y ejecuta tareas con el backend Kubernetes de la instalación. Aceptación real desde el navegador, GitHub privado, Codex/Azure, PostgreSQL y un Job EKS. La tarea creó únicamente `docs/frog-native-eks-validation.md`, pasó 21 pruebas y publicó la PR #8 del laboratorio, abierta y sin fusionar. No se modificó la lógica conversacional ni se ejecutó una evaluación funcional de PR en esta aceptación.

## Diseño

Se reutilizan la factoría `create_agent_runner`, `RemoteTaskInput`, `KubernetesAgentRunner` y la supervisión existente. `prepare_input` en los adaptadores concretos concentra la validación y construcción del bootstrap; Kubernetes comprueba referencias a Secrets sin traer sus valores al servidor. No se añade ni modifica ningún Protocol.

La admisión y el reintento guardan el backend en la misma transacción que el intento. El despacho verifica que coincide con la instalación antes de lanzar o recuperar. Cambiar de backend con intentos pendientes exige restablecer su configuración para recuperarlos; no hay migración automática de runtimes. Se conserva un dispatcher nativo y una réplica del control plane.

## Entorno e identidad de fuente

- AWS: perfil `frog-dev`, región `eu-west-1`, cuenta autorizada terminada en `9510`, clúster `frog-dev`.
- El clúster había sido eliminado. Se revisó un plan Terraform actual: 7 altas, 1 modificación y 4 bajas, correspondientes al clúster, Access Entry, etiquetas del security group anterior, espera del módulo y acceso RDS desde el nuevo security group. RDS, VPC y ECR se conservaron.
- Se aplicó el plan y se restauraron los Secrets y la identidad administrativa originales. Se usó un kubeconfig dedicado y contexto `frog-conversation-20261101`; no se cambió el contexto global.
- Commit de Frog: `958a97c06406806be7eea15943afc5573535b889`, **árbol modificado**, incluyendo trabajo previo. No equivale al commit limpio. Receipt privado con hashes de los archivos incluidos.
- Control plane EKS: `387229419510.dkr.ecr.eu-west-1.amazonaws.com/frog-control-plane@sha256:7663e4751b14f649cd78c4ef55545b17fc71288c0be6f02bb9730db221817b06`.
- Runner EKS reconstruido, con herramientas de navegador preservadas: `387229419510.dkr.ecr.eu-west-1.amazonaws.com/frog-agent-runner@sha256:4d40d684b00a2a29b94659812c7686552637c17ca9b6481a204a022ed6658781`.
- Python del entorno de validación 3.12.10, Node 22.18.0, Docker Engine 29.1.2, AWS CLI 2.37.4, kubectl 1.34.1, Codex CLI 0.162.1. Modelo Azure configurado `gpt-6-luna`.
- Repositorio autorizado: `SergioReyesM24/frog-conversation-lab`. Baseline publicado `e72d6ccb4a50e7ab5a732ab83a88fcc97a96f22e`, rama `codex/b08785141a3c4c6c83230cb1/90d97d3ae87c400f92fa328ee9ae3160`.
- `native_api`: scope `conversation-lab`, único repositorio permitido `frog-conversation-lab`, workflow `change` → `workflows/simple-change.yaml`, con esa rama base explícita. No hay pollers ajenos configurados.

## Ejecuciones reales

| Recorrido | Ejecución | Resultado |
| --- | --- | --- |
| EKS, creada con el formulario del navegador | `f0190b58-46c1-4e53-bb9f-71122a85ccea` | SUCCESS, validación PASS, 21 pruebas OK, commit `4c815c333d28b733b296eddd82876da25b4990a7`, PR #8 abierta, un archivo documental. |
| EKS, replay y cancelación | `8a727594-6953-4a3e-86e1-9679fff6b6c7` | Replay 202 con el mismo ID; cuerpo distinto con la misma clave 409. Cancelar agente desde el front → CANCELLED, sin PR y Job eliminado. |
| Docker/Compose aislado, creada desde el formulario | `559bec39-13b1-4b4f-9fef-fd85c03aeb43` | SUCCESS, validación PASS, 21 pruebas OK, commit `38cf1d2f1a17457a0dba0e3aaa42787e484b6fdf`, PR #7 abierta, un archivo documental. |

La aceptación Docker usó las imágenes locales `frog-control-plane:native-kubernetes-20261102` y `frog-agent-runner:native-kubernetes-20261102`, construidas en este trabajo. La imagen EKS final incluye además la gestión del aplazamiento cuando cambia el backend; no se atribuye esa condición concreta a la aceptación Docker.

El Job principal fue `frog-runners/frog-task-fe5630d0d367d4c48c4ea046b84abf92`, UID `c2fe6111-b696-4bb4-bdfe-b00ca21bfc1a`. Se reinició el Deployment del control plane con el Job activo. Durante el reinicio se observó ese mismo UID; el nuevo servidor registró `Observing task` sobre el mismo runtime a las 11:09:41 UTC y confirmó el checkpoint antes del SUCCESS durable a las 11:09:54 UTC. No se lanzó otro intento ni otra PR. Tras importar el resultado, Frog limpió el Job. SQL confirma `runtime_cleaned_at` tanto en SUCCESS como en CANCELLED.

El pod recibió únicamente las variables de infraestructura del runner, sus capabilities internas de bootstrap/checkpoint y las referencias a `AZURE_OPENAI_API_KEY`, `GIT_READ_TOKEN`, `GIT_READ_USERNAME`. No recibió token nativo, token administrativo, BD, forge API ni kubeconfig.

## Fricción descubierta

La primera tarea Docker (`54a18506-6d1f-40ec-82d2-f35c511c5952`) partió de `main`, que todavía no contiene la aplicación ni su carpeta `tests`. Terminó FAILED/TESTS_FAILED. Cambiar la ruta y reintentar la misma tarea (`a3629e8d-dba8-485b-ae73-010e768be8b5`) conservó su rama remota anterior, como exige la política de continuidad Git; volvió a fallar y dejó la PR #6 en draft. No se rebaseó ni se borró esa evidencia. Una tarea nueva sobre la rama publicada sí pasó las 21 pruebas. Las PR #6, #7 y #8 se verificaron en GitHub: abiertas y sin merge, todas con la rama publicada como destino.

## Navegador y regresiones

Se comprobó login, opciones autorizadas, formulario, estado de admisión, tarjeta, detalle SUCCESS, apertura de logs durables y cancelación desde el servicio EKS real. Se guardaron capturas del resultado y del formulario estrecho. El navegador limitó la petición de viewport 390×844 a un ancho efectivo de 520 px; se observó `clientWidth == scrollWidth == 520`. No se acredita aquí un móvil de exactamente 390 px. El override se retiró al terminar.

- 129 pruebas Python dirigidas: servicio nativo, supervisión, storage, Kubernetes, API y sesión.
- 7 pruebas de fronteras de arquitectura.
- 4 pruebas de documentación HTTP.
- 66 pruebas frontend, incluyendo admisión incierta parametrizada para Docker/Kubernetes.
- Compilación TypeScript/Vite correcta; Mypy sin errores en los cinco módulos Python afectados; `git diff --check` correcto.
- El primer pase frontend tuvo un timeout en descubrimiento GitHub de configuración, fuera de este cambio. La repetición completa pasó sin modificar timeout ni aserciones.
- Mypy global inicialmente carecía de stubs; el entorno `.venv` del proyecto pasó sin debilitar configuración ni tipos.

Los tests con dobles son regresiones; la aceptación real es la de las ejecuciones identificadas arriba. No se acredita Claude, runtime local para esta entrada, multi-réplica, cambio automático de backend, evaluación automática de PR ni bucle correctivo.

## Comandos y conservación

Los comandos operativos usan `aws ... --profile frog-dev --region eu-west-1` y `kubectl --kubeconfig ... --context frog-conversation-20261101`. Se ejecutaron `terraform plan/apply`, builds de ambos Dockerfiles y runner derivado con navegador, publicación ECR y manifiestos del repositorio. El helper privado reutiliza las funciones de NodeClass/NodePool del publicador para conservar DefaultDeny y verificar el Access Entry existente. Versiones, build logs, hashes, configuración, kubeconfig, resultados y logs privados están bajo `docs_local/native-kubernetes-20261102/` y el directorio dedicado de restauración, ignorados por Git.

La instalación Compose de aceptación se detuvo conservando su volumen. No quedan Jobs de aceptación en `frog-runners`. EKS, RDS y Frog permanecen activos por petición del propietario. La aplicación candidata se restauró con su misma imagen/SHA en el namespace del laboratorio y `/deployment` confirmó ready. No se fusionó ni aprobó ninguna PR; no se crearon commits ni se hizo push del repositorio de Frog.


## Retirada posterior

Después de esta aceptación, el propietario solicitó borrar EKS. El clúster y sus nodos se retiraron conservando PostgreSQL y los resultados. [Informe de retirada](eks-teardown-2026-11-02.md). Los enlaces locales de EKS dejan de estar disponibles hasta una recreación autorizada.
