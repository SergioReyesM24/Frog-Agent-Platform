# Commit y exportación limpia — 04/11/2026

## Alcance

Por petición del propietario se reúnen los diffs de Frog, documentación,
laboratorios y fuentes de promoción en el repositorio privado. Los archivos
ignorados (configuración operativa, datos, evidencias privadas, dependencias,
renders y archivos de entrega) no se añaden a Git.

El ZIP para distribución usa `scripts/prepare_alpha_candidate.py`: solo blobs
Git seleccionados, sin historial ni datos de la instalación. Se añaden la receta
del runner con navegador y guías públicas curadas de evaluación/capturas,
entornos reales y tareas nativas. Las guías operativas y sus informes privados
no se copian al candidato público. La identidad final está en
`SOURCE_MANIFEST.json` y `app/build-info.json`, con SHA256 por archivo.

## Verificación

- Auditoría de 136 archivos añadidos/modificados antes del commit inicial: sin
  coincidencias con los valores de credenciales operativas consultados. La
  exportación se comprueba también con patrones seleccionados de tokens/claves,
  sin imprimir valores. Es una comprobación acotada, no una certificación general.
- La candidata contiene 442 archivos más su manifiesto. Se verifican todos sus
  hashes y enlaces Markdown relativos. No contiene `.git`, `config.json`, `.env`,
  `docs_local`, `node_modules`, `data`, `workspaces` ni informes de validación privados.
- Compose de una instalación nueva: construcción, arranque, acceso a setup,
  autenticación administrativa, assets empaquetados y almacenamiento administrado
  correctos. Proyecto/puerto/volumen propios, limpiados después de importar el resultado.
- Frontend desde checkout limpio: `npm ci`, 76 tests, compilación TypeScript/Vite.
- Mypy de `app`: sin errores en 175 archivos. Typecheck de la promoción correcto.
- Exportador: dos regresiones para árbol privado/público y lectura de blobs
  comprometidos, sin incorporar modificaciones sin commit. El contenedor de tests
  incluye ahora el script necesario; nueve tests de exportación/composición pasan
  en Linux/Docker, sin red ni credenciales.

La primera ejecución global desde la carpeta operativa detectó que los tests del
ejemplo estaban tomando su configuración administrada activa. Se interrumpió y
se repitió desde un clone limpio, sin mover ni cambiar datos operativos.

Suite global del snapshot `e2be32aa73dd785728b6d21806ca591e5ad965b4`, en checkout
aislado y cuatro workers: **1216 passed, 4 failed, 51 skipped, 230 subtests passed**,
442,96 segundos. Los cuatro fallos fueron:

1. Dos push Git de fixtures bajo rutas temporales largas de Windows, con
   `fatal: '$GIT_DIR' too big` y su fallo de publicación derivado. Se verificaron
   con una base temporal corta; no se cambió ni se relajó la regla de publicación.
2. Un test estático de Kanban esperaba el antiguo botón de agrupación. Se actualizó
   para exigir el selector actual, su opción de agrupar y su actualización de URL.
3. El Request sintético del test de heartbeat SSE no tenía `app.state`, que el
   lifecycle de retirada ya consulta. Se completó el contexto del fixture,
   conservando la aserción de que el heartbeat no reconstruye el historial.

Antes se corrigió también la composición simulada del servidor nativo para
contemplar el nuevo servicio de evaluación y comprobar que queda conectado.
Repetición final de los grupos afectados y del exportador: **67 passed,
18 skipped**, 96,47 segundos. Los cuatro casos fallidos quedan verificados; no se
presenta la ejecución global anterior como una suite completa verde ni se suman
esas repeticiones como casos únicos nuevos. No hubo cambios de lógica del producto
para corregir estos fallos de test/entorno.

La aceptación real del código funcional sigue documentada en los informes de
[automatización](automatic-evaluation-2026-11-03.md),
[avisos del CI](ci-deployments-2026-11-04.md) y
[capturas](visual-evidence-2026-11-04.md). Esta exportación no amplía esa aceptación
a EKS, PostgreSQL de capturas, otros proveedores o trazas completas.

## Conservación

Logs, auditorías, clones/candidatas y recibos privados quedan bajo
`docs_local/release-20261104/`. Los resultados de distribución llevan revisión
de origen y hashes; no incluyen claves, tokens o datos del operador. El ZIP se
prepara para que el propietario lo publique en su destino; esta operación no
crea un repositorio público ni altera visibilidades. Frog y el chat que el
propietario pidió mantener disponibles no se detienen. No se recrea EKS.
