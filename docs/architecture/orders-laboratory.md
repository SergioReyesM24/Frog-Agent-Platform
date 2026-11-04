# Laboratorio de pedidos: H3/H4 en EKS

Alcance acordado el 30/10/2026: aplicación privada independiente, Frog y runners
reales en el EKS existente `frog-dev`, perfil `frog-dev`, región `eu-west-1`.
Repositorio: `SergioReyesM24/frog-orders-lab`. Solo datos sintéticos.

## Decisión y propietarios

Se compararon añadir despliegue/evaluación al lifecycle de tareas de Frog y
preparar comandos concretos operados fuera del runtime. Se elige lo segundo para
el primer recorrido: no hace falta cambiar la ejecución existente ni entregar
credenciales AWS/Kubernetes a los agentes. El operador construye, despliega,
evalúa y retira los slots. Frog analiza y corrige mediante acciones de repositorio
y publica una PR en borrador con los mecanismos actuales. No se añaden Protocols.

La skill de infraestructura administra la creación/destrucción de EKS. El comando
`scripts/orders_lab_deploy.py` administra exclusivamente Deployments y Services
`orders-baseline`, `orders-candidate` y `orders-regression`, y recursos comunes
etiquetados del namespace `frog-orders-lab`. No modifica infraestructura Terraform,
la instalación de Frog ni sus bases de datos. Crea/reutiliza un ECR separado
`frog-orders-lab`, fuera de Terraform; sus imágenes se conservan al limpiar slots.

## Identidad y confianza

La construcción exige un checkout limpio del repositorio autorizado, exporta un
commit completo con `git archive` y añade `REVISION` al contexto temporal. La
imagen registra el SHA en un label OCI y el despliegue usa digest ECR. El recibo
conserva SHA, digest deseado y observado y UID del Pod. `/deployment` identifica la
revisión incorporada; el evaluador verifica esa identidad antes, durante y después
de las comprobaciones funcionales. La evidencia del operador vincula la respuesta
al despliegue observado. No es una atestación frente a una pipeline maliciosa.

La aplicación no recibe secretos, tokens de ServiceAccount ni permisos de AWS.
Ejecuta sin root, con filesystem de imagen de solo lectura, límites de recursos,
Service ClusterIP y políticas de red. SQLite vive en un `emptyDir` del Pod: persiste
entre solicitudes, pero se descarta al reemplazarlo. No se acredita recuperación de
datos de la aplicación después de destruir el clúster.

## Evaluación concreta

`scripts/orders_lab_evaluation.py` es un evaluador externo de esta aplicación,
no una API genérica ni una ampliación del evaluador de suma H4. Usa port-forwards
loopback explícitos. `orders-http-v1` fija ocho casos de presupuesto y uno de
persistencia/idempotencia, una repetición, plazo de 30 s y umbral 9/9. El hash
incluye casos y política. No se selecciona el mejor reintento.

El oráculo fija importes esperados fuera del repositorio editable por el agente;
no importa la función `quote` de la aplicación, para conservar aceptación independiente.

PASS, FUNCTIONAL_FAILURE, INFRASTRUCTURE_FAILURE, TIMEOUT e INCONCLUSIVE permanecen
separados. Solo resultados funcionales completos de la misma suite/repositorio
son comparables. Cualquier caso antes aprobado que falle implica REGRESSION,
aunque mejoren más casos. Las revisiones son siempre históricas e informativas;
no se aprueban ni fusionan PRs.

El comando admite un ID una vez y conserva solicitud y JSON/Markdown/HTML en el
directorio de evidencia del operador. Un replay de un resultado terminado no
repite HTTP. Si el proceso cae tras admitir y antes de guardar el resultado, hay
que inspeccionar el intento y lanzar otro ID; no existe recovery automático de
evaluaciones en curso. Los archivos se respaldan antes de destruir EKS. No se
introducen resultados de pedidos en las tablas `demo_evaluations`, cuyo contrato
sigue siendo la suite de suma. El dashboard de Frog conserva análisis/corrección;
la aceptación externa se entrega como artefacto y resumen en la PR. Una integración
durable en el dashboard necesita un alcance posterior explícito.

## Aceptación

Se requiere agente/modelo, Git, PR, ECR, Pod y HTTP reales. Los tests del evaluador
solo acreditan sus reglas de regresión y validación. El caso de regresión controlada
debe identificarse como tal y separarse del cambio producido por el agente. No se
extrapola este recorrido a Claude, otros productos o evaluación semántica.
