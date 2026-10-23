# H5-03 — Diagnóstico de publicación de la alpha

Fecha: 23/10/2026. Auditoría de solo lectura por GPT-6 Luna con razonamiento alto, supervisada por el agente principal. Referencia al cerrar el inventario: `d6a17ab19eca71f1595bdfb9141d89d08b23f789`. **Diagnóstico completado; H5-03 no se cierra hasta decidir y ejecutar la preparación del material público.**

## En qué consistía el hito

Separar código y evidencia operativa antes de hacer pública la alpha, incluyendo el historial Git. No se cambió visibilidad, se reescribieron commits, se borraron evidencias ni se creó un repositorio público. Los pushes de trabajo siguen en el repositorio privado existente.

## Hallazgos comprobados

| Área | Resultado | Consecuencia para preparar una publicación |
|---|---|---|
| Visibilidad | GitHub confirma que Frog-Agent-Platform y Prueba-codex son privados | Publicar enlaces a pruebas no hace accesible su contenido; hace falta decidir qué metadatos se quieren revelar |
| Historial de dependencias | `fb4c5c6018f9b6563c2b5bcb24872f5407184137`, 13/10/2026, contiene 1.805 archivos de `venv/`, 41.938.328 bytes (~40 MiB) | Ignorarlo en el HEAD no retira ese contenido del historial alcanzable |
| Estado actual | 434 paths versionados al cerrar Q11; ninguno bajo `docs_local/`, `venv/`, `data/`, ni `.env` o `config.json` operativo | La exclusión actual de credenciales, caches y bases locales está funcionando |
| Informes golden | Enlaces privados GitHub/Linear, claves de tickets, nombres de repositorio/deployment y datos de correlación de ejecuciones, sesiones, imágenes y tiempos | Son evidencia operativa; no se presupone que el usuario quiera hacerla pública |
| Material local ignorado | La auditoría inventaría DBs, logs, JSONL, token de ensayo y PEMs en `docs_local/`; sin leer esos contenidos | No se deben incluir en exports públicos ni en contextos de build. No se encontraron paths `docs_local/` versionados en el inventario actual/histórico consultado |

El agente principal reprodujo el recuento del entorno histórico con `git ls-tree -rl <commit> -- venv/` y el inventario actual con `git ls-files -z`. No se imprimieron valores de credenciales.

## Revisión selectiva de secretos

La pasada del auditor cubrió 433 paths del árbol antes del último informe Q11 y 2.564 blobs históricos de texto, entre 3.791 objetos alcanzables. Buscó formatos seleccionados de tokens GitHub/Slack, claves AWS/Azure, cabeceras de claves privadas y JWT. No encontró coincidencias de esos formatos. Una heurística más amplia de asignaciones de credenciales produjo código fuente/dependencias, sin acreditar una credencial real.

`gitleaks` no estaba instalado. Este resultado es un inventario acotado; no certifica ausencia de secretos en todos los formatos, blobs binarios, refs no examinadas ni contenido local ignorado. El nuevo informe Q11 contiene únicamente pruebas y métricas de calidad. No se publican coincidencias brutas ni los valores del entorno utilizado para comprobar la visibilidad GitHub.

## Propuesta concreta para decidir

| Alternativa | Trabajo que se prepararía | Impacto |
|---|---|---|
| **Copia nueva limpia — recomendada** | Exportar el código actual y documentación seleccionada a un candidato local, sustituir evidencias privadas por informes públicos saneados y comenzar el repositorio público con historial limpio | Conserva intactos el repositorio privado, commits, PRs y evidencias originales. Evita trasladar el antiguo venv y datos de piloto al historial público |
| Depurar el historial actual | Definir paths/metadatos a retirar, preparar una copia de respaldo y una reescritura local verificable antes de aprobar cualquier actualización de refs | Cambia identidades de commits y requiere coordinar ramas, clones y enlaces históricos. No está autorizada por el diagnóstico |

Se recomienda la copia nueva por su menor complejidad y porque permite conservar la trazabilidad privada. Elegir esta alternativa todavía no autoriza crear un repositorio público ni cambiar visibilidad: primero se prepararía y revisaría el candidato. H5-02 mantiene pendiente la licencia y revisión de contribuciones/dependencias; no se ha añadido una licencia por inferencia.

## Quickstart: siguiente implementación preparada

La inspección de H5-05 recomienda reutilizar `Dockerfile.control-plane` y `Dockerfile.runner`, ampliar Compose sin perder el servicio de tests y conservar frontend compilado ya versionado. Los huecos concretos son el primer arranque sin configuración, listener de setup accesible desde el contenedor, comprobación del CLI dentro de la imagen runner y acceso del control plane al Docker Engine, con configuración/DB persistentes. No se ha modificado la arquitectura ni añadido un Protocol. El remoto demo que permita escribir y el contenido destinado a distribución pública deben quedar explícitos en el candidato seleccionado.

## Estado

H5-03 queda abierto con diagnóstico y dos alternativas revisables. La selección del camino de publicación requiere decisión del propietario; no se fuerza un push de historial ni se hace público material del piloto como efecto de continuar el roadmap. Q11 y el golden nativo real están publicados por separado en el repositorio privado.
