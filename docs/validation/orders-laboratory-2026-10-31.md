# Continuación del laboratorio de pedidos — 31/10/2026

Continúa el [registro del 30/10](orders-laboratory-2026-10-30.md). El propietario
comunicó que había cerrado EKS y autorizó recrearlo para completar el recorrido.
El recorrido real queda completado para el laboratorio: agente → commit/PR →
imagen por digest → entorno EKS → comparación informativa y detección de regresión.
Se conservan por separado resultados Docker, locales y EKS; no son simulaciones.

## Recuperación y PR real

Se comprobó que no existía ningún clúster en `frog-dev`, `eu-west-1`. La sesión AWS
había caducado; el propietario la renovó en su terminal. No se automatizó su login.
El análisis Docker `da95f7909efe4d39b3fa7dffbf847c0c` había terminado y se recuperó
su informe durable al volver a arrancar la instalación de aceptación.

Corrección Docker `191c1b34c34d41d3a1aac5205592125c`: **SUCCESS** con Codex/Azure
real y runner reconstruido `orders-lab-20261030-git-author`. Frog hizo commit/push y
publicó la [PR #1](https://github.com/SergioReyesM24/frog-orders-lab/pull/1) en
borrador. HEAD `b0afad036becd68c4a50b722fffcfa5f2f3c363b`; base
`c7cacd73b21b0de388a1d0f98906c6c42b5feed7`. El diff contiene solo corrección del
cálculo y dos tests de regresión. La aceptación independiente ejecutó los cinco
tests unittest PASS desde un worktree limpio del commit publicado. Git confirma
autor y committer `Frog Agent <frog-agent@users.noreply.github.com>` sin depender de
la identidad del host. Esto acredita la corrección de autoría en Docker.

## Aceptación funcional independiente

Suite `orders-http-v1`, hash sin cambios
`423e4d8a7a140f90f334cd4d8fc54dafac4688fa2fedb886b16d3a4b57b5edf0`:

| Aplicación/revisión | Ejecución | Resultado |
|---|---|---|
| Baseline `c7cacd7` | Local/Docker/EKS, registro 30/10 | FUNCTIONAL_FAILURE 7/9 |
| Candidato PR #1 `b0afad0` | Proceso Python local real | PASS 9/9, IMPROVEMENT |
| Candidato PR #1 `b0afad0` | Docker real, imagen construida del commit | PASS 9/9, IMPROVEMENT |
| Candidato PR #1 `b0afad0` | EKS recreado | PASS 9/9, IMPROVEMENT |
| Candidato PR #2 `ddcdcf3` | EKS recreado | PASS 9/9, IMPROVEMENT |
| Fixture deliberada `a94a2f1` | Docker real | FUNCTIONAL_FAILURE 4/9, REGRESSION |
| Fixture deliberada `a94a2f1` | EKS, comparada con cada candidato | FUNCTIONAL_FAILURE 4/9, REGRESSION |

La fixture `a94a2f1f97ab920748c460e58c23ec52ebc1025a` está en la rama
`codex/orders-lab-regression-20261031`. Fue creada expresamente por el operador
desde el candidato e ignora descuentos; conserva tests y suite externa intactos.
No es una corrección del modelo ni se debe fusionar.

En navegador real se comprobó el total 899, guardado de un pedido, conservación al
recargar y layout móvil efectivo de 391 CSS px sin desbordamiento horizontal.
Detener únicamente el contenedor propio de la aplicación produjo `Failed to fetch`
visible y deshabilitó Guardar; no se interceptó tráfico ni se simularon respuestas.
Se conservan capturas de escritorio, móvil y error. Los datos de la aplicación son
efímeros al reiniciar contenedor/Pod, según el alcance acordado.

## Recreación de infraestructura

Se generó y revisó un plan actual desde el state existente, sin restaurar state
histórico. El plan propone siete altas, una actualización y cuatro bajas de
metadatos derivados: tres tags de un security group del clúster eliminado y el
temporizador de EKS. La única actualización de PostgreSQL afecta a `ingress` en su
security group. No propone eliminar RDS, su contenido, VPC ni ECR. El apply usa
perfil `frog-dev`, región explícita `eu-west-1` y conserva el contexto global.

Apply real: **7 added, 0 changed, 4 destroyed**. La actualización planificada de
ingress finalmente no fue necesaria al resolver los valores del clúster. Las
cuatro bajas corresponden a los tags/timer anteriores, no a datos ni bases de datos.

La restauración reutilizó la BD de aceptación `frog_acceptance_20261030`, su
clave Fernet original y su identidad administrativa, sin crear otra BD ni regenerar
claves para intentar abrir datos existentes. La configuración SQL sigue siendo la
autoridad. Los recibos históricos del clúster anterior no acreditan disponibilidad
del clúster recreado.

## Corrección EKS y recuperación

La acción `68bedc1e766242b0838d8099b4351488`, iniciada el 30/10, quedó con runtime
desaparecido. Al restaurar Frog, el intento 1 se marcó INTERRUPTED y se creó el
intento 2 `repository-action-46fb2d6110fcb2791cb6926c-2`. Ejecutó Codex/Azure real
en un Job nuevo, conservando el SHA/informe de partida; no se anuncia continuidad
exacta del filesystem eliminado. Terminó SUCCESS y el runtime se limpió después de
importar resultado y logs. No se reutilizó un contenedor antiguo como prueba.

Frog publicó la [PR #2](https://github.com/SergioReyesM24/frog-orders-lab/pull/2),
commit `ddcdcf3e5b85daea0481ca2a4da07269f54621ed`, autor y committer Frog Agent.
Aceptación independiente: cuatro tests unittest PASS, con dos subtests nuevos
para 899 y 9. La PR conserva solo cálculo y cobertura; ambas PRs están en borrador,
sin merge. El candidato final desplegado es el de PR #2.

Se abrió el informe en Frog, se descargó su Markdown y se verificó igualdad exacta
con la respuesta final persistida. El enlace conduce al intento 2 correcto; sus
logs se abrieron desde el navegador después del cleanup del Job. Detalles técnicos
y diagnóstico siguen plegados. Se comprobó el candidato EKS en escritorio/móvil,
con 899 céntimos y SHA `ddcdcf3` verificable.

## Publicación, imágenes y estado final

Las dos PRs tienen comentario informativo con el SHA/digest evaluado. Repetir la
publicación de PR #1 produjo el mismo comment ID `6541360174` en ambas llamadas;
PR #2 usa `6541401381`. No se generan aprobaciones, checks bloqueantes ni merges.

Digests registrados:

| Componente | SHA-256 |
|---|---|
| Control plane restaurado, observado en Pod | `75ac09dde9aad40046ce1b5d957958c39801b4b6c7e9e90f0e2096e0b6997cb4` |
| Runner configurado para la corrección | `7495451a9b4426df0df7da18cbb6a20ae86fc070492d04cc4a7e96d071f50677` |
| Baseline, observado en Pod | `1d062d88ea1f546ff997182c8e050f4e9e648a6a86e95bee66b6941dca4dd0c1` |
| Candidato PR #1, observado en Pod | `8bfd03f5ab0c9210ea984984eaa1624930c84a61eb0318bf0eb62ac8752149a5` |
| Candidato PR #2, observado en Pod | `ceb7be23804cf250c5aeab97170cd77c518af747379f164dce41349d259e3e60` |
| Fixture de regresión, observado en Pod | `13b96bbb1709f5bb9fcb8ffa6987216223260a778adb86920eea1f032935cbb8` |

El runner seleccionado se reconstruyó el 30/10 después de corregir la autoría.
Antes de esta continuación se contrastaron los hashes de los cinco módulos de
runtime afectados con el registro de esa construcción: coinciden. Se reconstruyó
y publicó también la distribución `orders-lab-20261031-restore`; la configuración
SQL activa conserva el digest de runner anterior, que ya contiene el arreglo
probado. El control plane usa la imagen restaurada. No se atribuye validación a un
HEAD limpio: el checkout de Frog tiene cambios locales previos y del laboratorio.

Se retiró el Deployment/Service de regresión después de conservar sus resultados.
Quedan Frog 1/1, baseline 1/1 y candidate 1/1, con Services ClusterIP y port-forwards
loopback. `frog-runners` no tiene Jobs/Pods. Se detuvieron los procesos locales de
aceptación y los contenedores propios de la aplicación, conservando los datos de
Frog, imágenes ECR y evidencia. EKS y RDS permanecen activos para revisión; no se
ejecutó destroy después de esta aceptación.

## Checks y límites

Se conservan los checks del cambio de runtime del 30/10: 86 pruebas dirigidas PASS,
12 de fronteras PASS/1 skip, Mypy y Ruff de fuentes nuevas PASS, sin Protocols nuevos
ni modificados. El 31/10 se ejecutaron además las suites de ambos commits de PR y
las aceptaciones HTTP reales descritas; `git diff --check` y Ruff de comandos del
laboratorio PASS. Persisten los avisos previos de lint y el warning de host
Starlette/httpx documentados el 30/10; no se relajaron comprobaciones.

La evaluación sigue siendo externa e informativa, con artefactos y resumen en PR;
no se ha añadido una API general ni persistencia de pedidos en las tablas de suma
H4. Despliegue y evaluación se disparan mediante comandos explícitos. No acredita
Claude, aplicaciones arbitrarias, gobernanza empresarial, HA ni precisión de un
evaluador semántico. Los links de archivo que emite el modelo pueden apuntar a
worktrees efímeros; el diff revisable permanece en las PRs.

Evidencia privada: `docs_local/orders-lab/`, incluidos plan/apply actuales,
solicitudes/resultados de Frog, recibos, informes JSON/Markdown/HTML y capturas.
