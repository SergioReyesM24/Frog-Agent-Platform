# Laboratorio de cambios y evaluación en EKS

Repositorio privado: [frog-orders-lab](https://github.com/SergioReyesM24/frog-orders-lab).
Arquitectura y límites: [laboratorio de pedidos](../architecture/orders-laboratory.md).
Antes de operar, seguir [entornos reales](real-environments.md). Usar siempre perfil
`frog-dev`, región `eu-west-1`, kubeconfig dedicado y contexto explícito. No crear
otro clúster para repetir una evaluación. La skill de EKS administra infraestructura;
estos comandos administran los despliegues de la aplicación de prueba.

## Preparar baseline

Clonar el repositorio privado con las credenciales existentes, fuera del código de
Frog. No poner tokens en la URL. Identificar el commit y comprobar checkout limpio.
El baseline inicial es `c7cacd73b21b0de388a1d0f98906c6c42b5feed7`.

Ejemplo PowerShell desde la raíz de Frog; ajustar las rutas del operador:

```powershell
$labRepo = 'docs_local/orders-lab/repository'
$labKube = 'docs_local/orders-lab/eks-kubeconfig-20261031.yaml'
$labContext = 'frog-orders-lab-20261031'
$labEvidence = 'docs_local/orders-lab/evidence'
$labBaseline = 'c7cacd73b21b0de388a1d0f98906c6c42b5feed7'
python -m scripts.orders_lab_deploy deploy --repository $labRepo --sha $labBaseline --slot baseline --kubeconfig $labKube --context $labContext --evidence $labEvidence
kubectl --kubeconfig $labKube --context $labContext -n frog-orders-lab port-forward service/orders-baseline 8095:8080
```

En otra consola, con el port-forward activo:

```powershell
python -m scripts.orders_lab_evaluation --endpoint http://127.0.0.1:8095 --sha $labBaseline --id baseline-ENSAYO --output $labEvidence
```

El baseline tiene un defecto conocido: trunca cada unidad descontada antes de
multiplicar. Debe fallar en los dos casos de redondeo y pasar 7/9. Exit code 1
representa ese fallo funcional esperado; revisar siempre `status` y assertions.
Abrir la web en el mismo puerto y comprobar el cálculo 333 × 3 con descuento 10:
baseline devuelve 897; la regla del producto exige 899.

Usa IDs nuevos y un directorio de evidencia distinto por ensayo/PR. Al reemplazar
el Pod de un slot, reinicia su port-forward antes de volver a evaluar: el proceso
anterior puede seguir escuchando mientras apunta al Pod retirado.

## Obtener la corrección mediante Frog

En la instalación de aceptación, registrar `frog-orders-lab` como repositorio con
base `main`, credenciales Git existentes y publicación GitHub en su propio remoto.
Comando de validación: `python -m unittest discover -s tests -v`. Su requirements.txt
vacío declara explícitamente que no necesita paquetes de terceros. En Kubernetes,
las referencias Git del runner deben tener sus Secrets existentes; la API de
publicación permanece en el control plane.

Desde Repositorios, analizar únicamente la tarea 1 del README sobre `main`.
Comprobar SHA e informe y solicitar **Generar PR con correcciones**. Este paso
modifica código, añade cobertura, ejecuta tests y publica una PR en borrador.
Conservar ID del análisis, ID de corrección, SHA final y URL de PR. Revisar el diff
y ejecutar los tests del commit en una aceptación independiente.

## Desplegar y comparar candidate

Traer la rama publicada por Frog con `git fetch`, identificar su SHA completo y
asegurar que el repositorio local está limpio. No es necesario hacer merge ni
modificar `main`. Pasar el SHA del commit de la PR al despliegue:

```powershell
python -m scripts.orders_lab_deploy deploy --repository $labRepo --sha COMMIT_COMPLETO_PR --slot candidate --kubeconfig $labKube --context $labContext --evidence $labEvidence
kubectl --kubeconfig $labKube --context $labContext -n frog-orders-lab port-forward service/orders-candidate 8096:8080
```

```powershell
python -m scripts.orders_lab_evaluation --endpoint http://127.0.0.1:8096 --sha COMMIT_COMPLETO_PR --id candidate-ENSAYO --output $labEvidence --baseline "$labEvidence/baseline-ENSAYO.json"
```

Resultado esperado: PASS 9/9 e IMPROVEMENT. Se generan JSON, Markdown y HTML.
La suite se fija antes del ensayo: no cambiar sus casos/umbrales para aprobar una
corrección. Repetir el mismo ID terminado devuelve su evidencia sin repetir HTTP.
Un ID con otra solicitud se rechaza. Si queda solo `.request.json` por una caída,
conservarlo, inspeccionar el estado y usar otro ID para otro intento.

Revisar en navegador el total corregido, guardar un pedido, recargar y comprobar
que sigue presente. Verificar escritorio/móvil y lectura del informe de Frog.
El resultado externo no se incorpora a las tablas de la demo de suma.

## Publicación informativa y regresión controlada

Con `GITHUB_TOKEN` disponible en el entorno del operador, sin imprimir su valor:

```powershell
python -m scripts.orders_lab_publish --result "$labEvidence/candidate-ENSAYO.json" --deployment "$labEvidence/candidate-deployment.json" --pr NUMERO_PR
```

Reutiliza el publicador GitHub existente y un marcador por SHA. Repetir actualiza
el mismo comentario. Consulta HEAD de nuevo en cada llamada; si ya difiere, publica
STALE. No hay refresco periódico, aprobación, gate de merge ni auto-merge.

Para acreditar detección de regresiones, crear una rama controlada desde candidate
que introduzca un fallo de cálculo distinto, conservando intacta la suite externa.
Identificarla como fixture manual, no como otro resultado del agente. Desplegarla
en el slot regression y evaluar contra el JSON candidate. Debe resultar REGRESSION.
No fusionar esa rama ni publicar su resultado como corrección válida.

## Limpieza y conservación

Guardar informes, recibos de imagen, SHAs y resultados de Frog en un directorio
ignorado y respaldado antes de destruir EKS. Cerrar port-forwards propios al acabar.
Limpiar cada slot con:

```powershell
python -m scripts.orders_lab_deploy cleanup --slot regression --kubeconfig $labKube --context $labContext --evidence $labEvidence
```

El comando solo elimina Deployment/Service del slot si tienen la etiqueta del
laboratorio. Se descarta su SQLite efímera. Namespace, cuota, política y ECR se
conservan; ECR está fuera de Terraform y requiere retirada expresa cuando ya no se
necesiten sus imágenes. No se eliminan Frog, RDS, datos compartidos ni el clúster.
Documentar slots y recursos que se dejan activos. Recrear el laboratorio después
de destruir EKS requiere desplegarlo de nuevo y volver a establecer port-forwards;
los recibos históricos READY no acreditan que siga disponible.

## Recorrido acreditado el 31/10/2026

La [aceptación completa](../validation/orders-laboratory-2026-10-31.md) incluye
PR #1 con runner Docker y PR #2 con Job EKS, despliegue real de ambos commits y
baseline 7/9 → candidato 9/9 → fixture deliberada 4/9. El candidato final en EKS
corresponde a `ddcdcf3e5b85daea0481ca2a4da07269f54621ed` (PR #2).

Mientras los port-forwards del operador estén activos: Frog en
`http://127.0.0.1:8093`, baseline en `http://127.0.0.1:8095` y candidato en
`http://127.0.0.1:8096`. El informe HTML se conserva en
`docs_local/orders-lab/evidence/candidate-eks-pr2-20261031.html`; el servidor local
del operador lo ofrece en `http://127.0.0.1:8099/candidate-eks-pr2-20261031.html`.
Son accesos loopback, no URLs públicas ni servicios permanentes del producto.
