# EV-04: capturas durables — 04/11/2026

## Resultado y alcance

Se acepta la primera entrega de PNG por criterio sobre la aplicación real de la
[PR #10](https://github.com/SergioReyesM24/frog-conversation-lab/pull/10), SHA
`3a6ed283bc2bd5314f013d38c7ecb5422426d2dc`, generada antes por Frog. No se creó
otra PR ni se cambió la lógica de la aplicación para esta aceptación.

| Recorrido real | Resultado |
|---|---|
| Compose/Docker, Codex/Azure, Chromium, dos criterios funcionales | PASS, cuatro capturas en escritorio/móvil |
| Docker, criterio deliberadamente contrario al comportamiento | FAIL, cuatro capturas; proceso del agente SUCCESS |
| Reinicio del control plane después del cleanup | Conserva las cuatro identidades/archivos originales |
| Galería, ampliación y descarga autenticadas | Correctas; descarga coincide con SHA256 guardado |
| Caducidad adelantada de una captura de prueba | 410, bytes SQL retirados y metadatos conservados |
| Windows local, agente/modelo reales | Navegador bloqueado por filesystem de solo lectura; INCONCLUSIVE sin imágenes |

Kubernetes/EKS permanece sin acreditar: el clúster está retirado por petición del
propietario y no se ha recreado. Tampoco se ha aceptado PostgreSQL para la nueva
tabla, Claude, otros navegadores/CLIs, S3, trazas ZIP/HAR ni redacción exhaustiva.

## Identidad de código y entornos

Frog: commit `958a97c06406806be7eea15943afc5573535b889`, árbol modificado, sin
commit/push de estos cambios. Hashes de fuentes Python y assets en evidencia
privada; no equivale a una validación del commit limpio.

| Imagen local Docker | Identidad inmutable |
|---|---|
| Control plane del ensayo PASS | `sha256:96e3225daa247cbce6c72487a300ce3ed9931d479a090382203d72f39942f196` |
| Runner del ensayo PASS | `sha256:4c42fe99f14abb7c9510391e4d1708302ce23cc95c073b06a85028cc0d56200f` |
| Control plane con excepción INCONCLUSIVE y límites finales | `sha256:17d388ed1b1c8160dd55998f0ed2cb01ae78e1c053181cf8a509de62c701c353` |
| Runner del control negativo final | `sha256:947c6e82891f9b1505456a14efef10b3cba3e082d701debcf75bbcdec5791f37` |
| Control plane final con corrección de claves React | `sha256:dbfa91faee9b1a4ca739b9ec57bf702ccc677766f640a6f4fca3026249ea8dd8` |
| Aplicación, misma imagen/SHA que EV-03 | `sha256:0b33d439e1b64a646cd8c11f04f86b80b283b7e7d938775985b64e2aa2955060` |

Son identidades locales, no manifests publicados en ECR. Docker 29.1.2. Python
del host 3.12.10; Codex host `0.166.0-alpha.5.1`. La imagen con navegador deriva
de la usada en EV-03, con Codex 0.162.1. Se instaló Playwright 1.64.1 en el venv
local para intentar su aceptación; no convierte ese intento en validación de
navegador local. El modelo es el Azure configurado, con credenciales reales
reutilizadas sin imprimirlas.

Instalación Compose aislada: `frog-evaluation-20261101`, puerto 8092 y volumen
`frog-evaluation-20261101-data`. Instancia local separada en 8094, SQLite y clave
propias bajo `docs_local/visual-evidence-20261104/local/`. Sin pollers ajenos.
La instalación operativa del usuario no se reconfiguró.

## Ejecuciones y observación

1. Se reconstruyeron control plane y runner. Desde el formulario real se activó
   **Conservar capturas por criterio** en `preview-ci`, retención de siete días y
   máscara `#page-title`. El CI de laboratorio notificó el despliegue real de la
   PR #10 en `/pr/10`; su ingress no ofrece `/deployment`.
2. Evaluación `de4d7eefb3f941b9b6ad4e6c5cce6500`, ejecución
   `repository-action-e88a7f69899c099c5adf70ef-1`: AC01, transición 4→5 unidades;
   AC02, guardar con espacios sin confirmar. Otro agente con Chromium examinó
   escritorio 1365×900 y móvil 390×844. Conservó dos imágenes por criterio,
   de aproximadamente 42–56 KiB cada una, y devolvió PASS.
3. Se descargaron y abrieron los PNG realmente importados. La máscara rosa
   oculta el título y deja visibles los controles y el error. No se usaron
   respuestas interceptadas, imágenes sintéticas de prueba ni un agente falso
   para esta aceptación. El criterio confirma validación visible del front;
   no acredita por separado rechazo del backend.
4. Las imágenes siguieron disponibles después del cleanup automático del runner
   y de reiniciar el control plane. Se comprobó su galería y ampliación en una
   pestaña del navegador, descarga y huella. El PNG descargado de AC02 móvil
   corresponde a `a7f7605557c39afd6a55339ed586939e52f42dbf6c13e90bd05701e0516c0e02`.
5. Control negativo `5c955e3881c1456587ac8dee8aff68ec`, ejecución
   `repository-action-14a4f0ee4222cfa954a6d66c-1`, con las imágenes finales:
   AC03 exigía que con cinco unidades la justificación siguiera opcional. El
   agente observó que era obligatoria, devolvió FAIL y dejó cuatro capturas.
   SUCCESS del proceso no se confundió con cumplimiento funcional.
6. Se adelantó explícitamente `expires_at` de una captura real de AC01 móvil,
   conservando las otras tres. Esto ejercita la caducidad con SQL/HTTP reales,
   pero no afirma que transcurrieran siete días. El worker puso sus bytes a NULL,
   la URL devolvió 410 y la galería mostró «Captura caducada» con la huella.
   HTTP sin autorización devolvió 401; solicitar una imagen desde otra evaluación,
   404. En ocho eventos de captura, el JSON durable solo contiene metadatos,
   sin campo PNG/base64. Ambos runners terminaron SUCCESS y quedaron limpiados.
7. Local: primer intento `af03407521c144fc8b78fea7a5aa7178` quedó FAILED al
   exigir imágenes incluso cuando el navegador no había podido abrirse. La
   causa real fue la imposibilidad de crear temporales bajo el sandbox local
   de solo lectura. Se corrigió la regla para conservar INCONCLUSIVE sin
   capturas; nuevo intento `2d7e900f79234ce897599d293d9ecb76` terminó COMPLETED /
   INCONCLUSIVE, sin imágenes ni afirmaciones inventadas. No se debilitó el
   sandbox para hacer pasar la aceptación. La captura local de navegador sigue
   pendiente; esta ejecución acredita el manejo del bloqueo, no la navegación.

En el ensayo local la aplicación inicialmente anunció ready=false por faltar su
configuración de modelo. Frog esperó; se desplegó una copia de prueba con la
configuración real necesaria y continuó. No se sustituyó la comprobación por una
respuesta ficticia.

## Frontend y regresión

Se ejercitaron configuración, carga, informe, miniaturas, ampliación, descarga,
huella y estado caducado sobre el servicio real. Se inspeccionaron todos los PNG
generados y la disposición de galería. Al refrescar el historial aparecían paneles
duplicados: las claves de React de configuración y evaluación coincidían. Se
pusieron prefijos distintos y se añadió regresión; después solo se renderiza un
panel aunque el historial vuelva a cargarse.

La aceptación estrecha del front de Frog registró viewport efectivo 520×1125,
clientWidth y scrollWidth de 500, sin desbordamiento horizontal, en lugar de
atribuirle el tamaño pedido al override del navegador. Las capturas
del agente sí acreditan 390×844 para la aplicación. Las evidencias visuales y
mediciones finales del operador se conservan en el directorio privado.

Pruebas: **117 Python**, **76 frontend**, compilación TypeScript/Vite, Mypy de
12 archivos sin errores y `git diff --check`. Cubren validación PNG/CRC y
límites de descompresión, eliminación de metadatos auxiliares, presupuesto,
autorización/caducidad, importación aunque falle el workflow, recuperación tras
guardar imagen pero fallar el commit del evento y no duplicar/restaurar imágenes
expiradas. Esas simulaciones siguen siendo regresiones, no aceptación adicional
de otros runtimes.

Comandos relevantes (los scripts operativos privados no imprimen secretos):

```powershell
npm --prefix frontend test
npm --prefix frontend run build
docker build -f Dockerfile.control-plane -t frog-control-plane:visual-evidence-20261104-ui .
docker build -f docs_local/visual-evidence-20261104/Dockerfile.browser -t frog-agent-runner:visual-evidence-20261104-final .
docker compose -p frog-evaluation-20261101 -f docs_local/visual-evidence-20261104/compose-ui.json up -d
```

## Conservación y límites

La primera entrega usa almacenamiento SQL acotado; no añade Protocols ni un
framework de artefactos. Imágenes, metadatos y eventos están vinculados al spec
durable de la ejecución. Las máscaras ayudan, pero no prueban redacción exhaustiva
ni que el agente no haya manipulado su evidencia. El operador debe revisar las
imágenes con cuentas/datos de prueba. Retención lógica no significa borrado de
backups o de logs externos. Trazas ZIP/HAR requieren tratamiento separado.

Configuración operativa, credenciales, informes completos, logs e imágenes quedan
ignorados bajo `docs_local/visual-evidence-20261104/`. Se conservan DB y PR para
revisión. Tras importar los resultados, se detienen únicamente las instancias y
contenedores temporales de esta aceptación, preservando sus datos. EKS permanece
apagado. No se publica ni aprueba ninguna PR.
