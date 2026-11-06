# GitHub backlog — 6 de noviembre de 2026

Repositorio: SergioReyesM24/Frog-Agent-Platform. Base: `ffe0a4e`, árbol inicialmente limpio. Rama de trabajo: `codex/github-backlog`.

## Plan y dependencias

Se revisaron las 12 issues abiertas (#6–#17). Cada issue se conserva; el cierre como `completed` requiere implementación y evidencia verificable. Los relatos de aceptación incluidos en las issues corresponden a otra copia y no se atribuyen a este checkout.

| Orden | Issue | Trabajo | Dependencias |
|---|---|---|---|
| 1 | #7 | Recuperar la ejecución por workflow exacto, sin enlazar otro intento | Ninguna |
| 2 | #6 | Autenticación CLI local, con prioridad de API key | Configuración administrada |
| 3 | #8 | Ramas Jira por tipo en formulario, herencia y validación | Configuración |
| 4 | #9 | Mapa de repositorios/ejecuciones, cámara estable, detalle | #7 |
| 5 | #11 | Menú lateral plegable según cuerpo; título Bitbucket pendiente de aclarar | Ninguna |
| 6 | #12 | Evitar selección de texto al arrastrar mapa | #9 |
| 7 | #13 | Evaluaciones opacas, superficies planas y guía visual | #9, #11 |
| 8 | #15 | Configuración amplia, legible y responsive | #13 |
| 9 | #10 | Tareas nativas locales, recuperación/cancelación/conversaciones | Runtime existente |
| 10 | #16 | Rama inexistente 422, errores seguros, conservar rama elegida | #10 |
| 11 | #17 | Índices Python privados y credenciales limitadas a preparación | Configuración, runtimes, perfiles |
| 12 | #14 | Auditoría terminada; resolver alcance de múltiples réplicas antes de modificar arquitectura | Decisión del propietario |

## Validación prevista

Regresiones de cada módulo, suite frontend y build, revisión del diff. Aceptación del servicio real en escritorio/móvil para UI. Ejecución real con configuración aislada y CLI/modelo configurado para runtime. Docker/Kubernetes requieren imágenes reconstruidas y registro de identidad; cualquier entorno inaccesible se mantiene explícitamente pendiente. No se alteran instalaciones ni workloads ajenos.

## Implementación

- #6: sesión CLI local cuando no hay clave; las claves introducidas/guardadas mantienen prioridad y remotos/Azure/gateways mantienen API key. Se explica la opción en el formulario.
- #7: recuperación por workflow exacto, sin usar otro intento. La proyección de acciones locales conserva su enlace al informe, sin exponer el ID interno del workflow como ejecución de acción remota.
- #8: reglas Jira editables, validadas y guardadas en SQL; conservan workflows existentes. Los tipos nuevos heredan el default configurado o el workflow incluido con Frog, sin copiar archivos a config_root. Retirar una regla elimina solo el override de rama.
- #9: mapa, conexiones curvas, expansión por repositorio y cámara persistente durante polling/detalle; Lista/Kanban disponibles. Detalle con cierre exterior/Escape/botón y acceso a logs.
- #10: tareas locales mediante LocalAgentRunner y la supervisión/ejecutor aislado existentes, cola SQL, claim condicional, cancelación, interrupción por pérdida del propietario, worktrees por execution_id, reportes semánticos visibles/descargables y retry de publicación sin repetir el agente.
- #11: menú plegable conforme al cuerpo de la issue. Su título menciona Bitbucket; no se ha renombrado ni se atribuye al menú una corrección de publicación Bitbucket.
- #12: selección de texto deshabilitada únicamente dentro del mapa.
- #13/#15: evaluación opaca en ambos temas, historial plano, tarjetas de análisis conservadas, configuración amplia, texto legible y controles de 44 px.
- #16: rama inexistente 422 por exit 2 de ls-remote; otros fallos mantienen preparación 503 segura. Se conserva detail y clave idempotente; el catálogo conserva una rama explícita.
- #17: índices Python globales/por repositorio, referencias separadas, validación/cifrado, transporte selectivo Docker/Kubernetes/correcciones y entorno de instalación separado de agentes/tests.
- #14: **detenida por instrucción expresa del propietario antes de modificarla**. Sin implementación de HA, multi-réplica ni elección/fencing.

No se añadieron ni modificaron Protocols. Se reutilizan los contratos existentes, incluido TaskWorkspaceRetention. No se borraron issues.

## Aceptación real

Base `ffe0a4e1d7c4a9ff3762a0406cabcab0ea2f7a6f` con árbol modificado: estas ejecuciones no se atribuyen a un commit limpio. Windows, Python 3.12.10; Codex local 0.166.0-alpha.6; runner Codex 0.162.1; proveedor/modelo configurados: Azure, `gpt-6-luna`. Git de pruebas: `SergioReyesM24/Prueba-codex`, rama base main. Instalaciones y BD aisladas; ningún poller Jira/Linear/GitHub/Bitbucket ajeno al ensayo fue iniciado. Configuración, credenciales cifradas, capturas y logs privados permanecen ignorados en `docs_local/github-backlog/`.

| Recorrido | Identidad | Resultado observado |
|---|---|---|
| Setup sin API key OpenAI | servicio aislado 8096, Codex real | HTTP 200 authenticated=true en 1600 y 390 px con sesión local |
| Primer intento local | 248b48ea-d90a-46b3-ab8a-cfaf0e5026a9 | FAILED antes del CLI: ruta Windows demasiado larga; se acortó el checkout a `.native/<execution_id>` |
| Segundo intento local | ec974f48-b442-4731-b636-27358d10bf30 | CLI real y push, FAILED por prueba CLI del repositorio en codificación Windows; no se presenta como PASS |
| Retry local con UTF-8 | 3724e285-0ca6-4570-9e62-98137ed50bf8 | SUCCESS, PASS, PUSHED; commit c504f6b01b69176be9be613670b74c4f500f69fe |
| Cancelación local en curso | 362d46fd-5779-42d2-92dd-527ec8434694 | CLI real observado; CANCELLING → CANCELLED |
| Cancelación antes del claim | ebf60d92-325c-45f8-a7a1-bc6a09334d9e | CANCELLED sin arrancar agente |
| Muerte real del propietario | d7a715c6-8a77-4650-871e-15b309132745 | propietario terminado, hijo salió; reinicio conserva INTERRUPTED sin relanzarlo |
| Cola durante reinicio | 681bc569-d959-4747-81e3-aa53f648adb4 | mismo intento sobrevivió en cola y se despachó tras reiniciar; cancelado después del ensayo |
| Docker real | 18a753df-2a2e-46f1-840c-bd7be4655b0e | SUCCESS, PASS, PUSHED; commit ccc9c99a2dfb3b4115b1cba4a2b051c397055f2a; contenedor limpiado después de importar resultado |
| Rama inexistente y Aplicar | servicio completo `python -m app run`, 8098 | HTTP 422 nombra workflow/rama/repositorio; guardar y aplicar corrección permite 202 con la misma clave/body |
| Tarea tras corregir rama | afe4e06c-ccdc-4331-aaf2-6efd9217dccc | SUCCESS, PASS, PUSHED; commit 8176786e26970ac3692c3f8c06895997047b7c6f |

UTF-8 se seleccionó en el entorno de la instancia Windows (`PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8`); no se modificó la aplicación del repositorio de ensayo para hacer pasar sus pruebas. Las repeticiones de admisión con el mismo body/clave devolvieron el mismo execution_id.

Imagen usada por el ensayo Docker: `frog-agent-runner:backlog-20261106`, `sha256:53e0d1876799d5d0e5ca41c8b1f2902f01f01bf96f19f9203ba884ebc411b359`. El control plane de ese ensayo corrió en el host con SQLite aislada; no equivale a aceptación de Compose completo. Se construyó además el artefacto de control plane `sha256:26a6de9b6cf5a2335192e08cc1a09db2655f7f434906d538a9d7088e498d4840`; construirlo no acredita un despliegue de esa imagen.

Navegador real contra el servicio completo: 1920/1600/1000/800/390/320 px según el control, temas claro y oscuro. Menú 232/206 px expandido y 72 px plegado en escritorio; móvil conserva todo el ancho. Se verificaron persistencia al recargar, layout Lista, cámara estable al abrir detalle, logs de cuatro pasos reales, descarga Markdown del resultado y ausencia de desbordamiento. Arrastrar desde la ayuda mueve el mapa sin seleccionar texto; la selección por arrastre fuera del mapa sigue funcionando. Evaluación: fondos RGB 255/255/255 y 23/23/23; seis tarjetas de análisis, tres columnas/una en móvil. Formulario Jira: añadir/editar/eliminar regla en escritorio y móvil sin guardar credenciales de prueba ni activar un tracker.

## Regresiones y comprobaciones

- Frontend: 89 pruebas en 16 archivos; TypeScript y Vite correctos.
- Runtimes/cola/checkpoint/recuperación: 117 aprobadas, 10 omitidas y 9 subtests en la primera pasada; pruebas focalizadas posteriores cubren cambios finales y retry de publicación sin repetir el agente.
- Índices/configuración/transporte: 128 aprobadas, 1 omitida y 24 subtests; se añadieron además casos de host inválido.
- Mypy: 11 módulos afectados sin errores.
- Ruff: comparación con HEAD sobre módulos afectados, 14 diagnósticos existentes y cero nuevos; no se deshabilitaron reglas.
- Suite general inicial: 1266 aprobadas, 51 omitidas, 232 subtests y 5 fallos. Se corrigieron la proyección de acciones, expectativas antiguas de pip y aislamiento de credenciales de la prueba CLI. Las pruebas de ejemplo ahora leen el archivo explícito, sin importar la instalación administrada del operador. Los dos fallos Git por longitud de temporales se revalidan con basetemp corto. Resultado final se añade al cierre.

Comandos: `python -m pytest tests -n 2 --dist loadfile -q --tb=short`; grupos focalizados bajo `tests/runtime`, `tests/storage`, `tests/testing`, `tests/configuration`, `tests/web`, `tests/workflows` y `tests/repositories`; `npm --prefix frontend test -- --maxWorkers=2 --reporter=dot`; `npm --prefix frontend run build`; `python -m mypy --follow-imports=silent ...`; builds de Dockerfile.runner y Dockerfile.control-plane desde este checkout. La concurrencia de tests usa procesos pytest, no subagentes.

## Límites y limpieza

- Kubernetes Docker Desktop: endpoint `kubernetes.docker.internal` no resuelve. AWS `frog-dev`, región explícita eu-west-1: sesión caducada en STS y listado de clusters. No se mutaron recursos AWS, contextos globales, Secrets ni workloads compartidos. Kubernetes/EKS quedan sin aceptación real nueva.
- #17: no hay un índice privado real designado para el ensayo; las pruebas de credenciales/instalación son regresión, no certificación de un registro privado externo.
- #7: no se lanzó una revisión Bitbucket nueva contra un proveedor real; la asociación exacta se prueba con SQLite real y se comprueba navegación/logs sobre tareas reales.
- #8: edición del formulario real y persistencia de regresión verificadas; no se ha certificado un nuevo procesamiento Jira externo.
- Las ramas/commits del repositorio de ensayo se conservan como evidencia, sin merge ni borrado. Los servidores de ensayo propios se detienen al terminar; se conservan sus BD cifradas y diagnóstico privado. No se alteró la instalación operativa.
