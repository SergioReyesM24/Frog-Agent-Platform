# Tarea, PR y evaluación automática — 03/11/2026

## Alcance y resultado

Primera entrega de EV-01/EV-02 para tareas nativas y un entorno fijo por repositorio. Aceptación con la aplicación real, SQLite durable en Compose, Git/GitHub privados, Codex/Azure y Chromium en el runner Docker. El usuario creó la tarea desde el formulario de Frog con un criterio; al publicar su PR, Frog solicitó la evaluación automáticamente, esperó al SHA desplegado y terminó COMPLETED/PASS. No se pulsó Lanzar evaluación para iniciar este recorrido.

EKS continúa retirado por petición del propietario: esta entrega no se ha desplegado ni aceptado en EKS/PostgreSQL. La entrada nativa no soporta ejecución local; los nuevos enlaces/automatismos tampoco se acreditan aquí con un servidor local y agente en el host. El código compartido conserva regresiones, pero no sustituye esas aceptaciones. EV-01/02 permanecen abiertos para el cierre de todos los runtimes.

## Comportamiento y diseño

- `acceptance_criteria` opcional en la petición nativa; obligatorio con `evaluation.automation.trigger: pull_request`. Criterios, contexto original y política se fijan en el spec durable antes del implementador. Los retries conservan esa instantánea, aunque cambie la política del repositorio.
- Modo `manual` predeterminado. El detalle de la tarea permite evaluar su PR con los criterios guardados. El modo automático usa el nombre de entorno de la política del repositorio.
- El worker de evaluaciones reconcilia tareas nativas SUCCESS con plan automático y PR publicada. La identidad de evaluación deriva de la ejecución; el replay y el reinicio adoptan su registro existente. Un fallo de preparación no cambia SUCCESS ni retiene el runtime implementador.
- Se comparó el callback de publicación con reconciliar estado durable; se eligió lo segundo para separar limpieza de implementación y admisión de evaluación. No se añade ni modifica ningún Protocol ni tabla. Se reutilizan spec/metadata, `change_evaluations` y la cola de acciones.
- Se conservan las huellas de solicitudes anteriores: criterios vacíos no alteran la huella nativa histórica y el campo opcional de vinculación no altera la huella manual histórica cuando está ausente.
- La API administrativa comprueba que el contexto, PR/SHA y criterios vinculados coinciden con la tarea; el body no puede reemplazarlos. Acceso anónimo denegado.

## Identidades reales

| Dato | Identidad |
| --- | --- |
| Fuente Frog | `958a97c06406806be7eea15943afc5573535b889`, árbol modificado con trabajo previo y esta entrega; no commit limpio |
| Imagen control plane | `sha256:9800205639f541524c8e7d6210b1db3b96569b94d7fc1af842e4f26d9ad14ac5` |
| Imagen runner con navegador | `sha256:55ef0c0bac8ab93c010898c0b5a4a4abd5717f813bfc07801c94198256086a66` |
| Repositorio | `SergioReyesM24/frog-conversation-lab` |
| Tarea | `nt_0107c9af571a4d9282470ded4ded1df2` |
| Ejecución implementadora | `710419fa-7aa3-4fc1-9c0f-3ec1a5d01156` |
| PR | [#9](https://github.com/SergioReyesM24/frog-conversation-lab/pull/9), abierta, sin merge, un archivo documental |
| SHA publicado/desplegado/evaluado | `ad33bb2d3355bfd5015b4604b6284f2b040f51c4` |
| Evaluación automática | `acf244122140169c6f3c2b8cb7f4a8b5` |
| Ejecución evaluadora | `repository-action-929e8151d4342bc711984bbf-1` |
| Versión de criterios | `e118ac12cf6cff035990978342e4c4d6bef63d52b3b080dc731ec430b1f94b9f` |
| Imagen de la aplicación | `sha256:86b42f567049506a78a182013060aa55edf5a925ab7e0a83c77aa07cbdf72525` |

Las imágenes son identidades locales Docker inmutables; no se publicaron estas imágenes en ECR. Se reconstruyeron el control plane y el runner con el código actual. El receipt privado registra hashes de los archivos de `app/`; comparación final sin diferencias frente a los incluidos en las imágenes. El runner conserva Codex CLI 0.162.1 y las herramientas Python Playwright/Chromium de la imagen derivada anterior; modelo Azure configurado `gpt-6-luna`.

## Recorrido observado

1. Se arrancó Docker Desktop, que estaba cerrado, y la instalación aislada de aceptación `frog-evaluation-20261101`, conservando su volumen. No se modificó la instalación operativa del usuario ni se habilitaron pollers externos.
2. Se configuró `candidate` en `http://host.docker.internal:8102`, agente `investigator`, timeout de agente 10 min y espera de entorno 900 s; política automática `pull_request`. El workflow parte de la rama publicada de la aplicación, sin mover `main`.
3. Desde el navegador se creó la tarea y su criterio. El agente añadió únicamente `docs/frog-automatic-evaluation.md`, ejecutó las 21 pruebas existentes y publicó la PR #9. La lógica de negocio ya existía: esta aceptación valida coordinación, no una nueva corrección funcional.
4. Frog creó la evaluación automáticamente y la dejó WAITING_FOR_ENVIRONMENT con el destino inicialmente inaccesible. No se admitió un evaluador antes de estar listo el despliegue correcto.
5. El operador simuló el paso externo de CI: fetch del SHA, `git archive`, build con REVISION fijada y contenedor de aplicación en 8102. Esto fue manual y no acredita despliegue automático desde Frog ni notificación del CI.
6. Se reinició el control plane durante la espera. La evaluación conservó su identidad y deadline original `2026-11-03T18:42:07.927322+00:00`; posteriormente pasó a RUNNING sin otra solicitud del usuario.
7. El evaluador usó Chromium real y datos sintéticos, abrió el front y comparó cantidades 4/5 y la justificación de espacios. Resultado AC01 PASS en escritorio y en un contexto móvil 390×844. Observó el mensaje de error al guardar y la ausencia de confirmación; no acredita por separado un rechazo directo del backend ni otros requisitos conversacionales.
8. El detalle de tarea mostró PR, objetivo/criterio original, estado y resultado. La misma evaluación apareció en Repositorios, con informe Markdown y logs. La descarga real de 2172 bytes coincide exactamente con el UTF-8 del informe durable; SHA-256 `9e883ebe6b1980e3a991fc9deb95dcdaf97d0389196e1e5540fda07009f3792a`.

SQL confirmó una evaluación, un intento del evaluador y cleanup durable de ambos runtimes. El replay HTTP después de la admisión automática devolvió 202 y el mismo ID; cambiar el criterio vinculado devolvió 400, acceso anónimo 401. Una evaluación manual anterior a esta entrega también pudo repetirse con su ID original (202), sin crear otro agente. Una configuración automática que apunta a un entorno inexistente se rechazó con 422, sin cambiar la revisión SQL.

## Regresiones y límites

- 159 pruebas Python dirigidas: evaluaciones, servicio/runtime nativo, Kubernetes, storage, API/sesión, documentación y fronteras de arquitectura.
- 30 pruebas de configuración de producto y activación en vivo.
- 69 pruebas frontend, incluida la preparación manual sin reenviar criterios, presentación automática y error de autenticación.
- Build TypeScript/Vite y Mypy de seis módulos correctos. `git diff --check` correcto.
- El navegador del operador no aplicó el viewport solicitado: el ancho efectivo del front de Frog siguió siendo 1706 px. Se revisaron formulario, estados, informe, descarga y logs reales en escritorio; la aceptación visual de Frog a 390 px queda pendiente. El evaluador sí registró un contexto de la aplicación mock a 390×844; son comprobaciones distintas. Se retiró el override del navegador.

Los informes del agente y los logs se conservan. Sus capturas internas efímeras no son todavía artefactos visuales durables del producto (EV-04). Se guardaron capturas de la interfaz para la aceptación bajo el directorio privado.

La entrega no acredita Jira/Linear, eventos de PR externos, URLs efímeras por PR, notificaciones de CI, despliegue automático, correcciones, tres ciclos, aprobación o merge. Antes de la admisión, los fallos de forge/configuración se registran y reintentan; el deadline/diagnóstico durable de esa preparación sigue pendiente en EV-06. El deadline del entorno una vez admitido sí es durable y quedó comprobado. La evaluación sigue siendo informativa y no se estima precisión general del agente a partir de un criterio favorable.

## Operación y conservación

Builds con `docker build -f Dockerfile.control-plane` y el Dockerfile privado derivado del runner con navegador; `docker compose -p frog-evaluation-20261101 -f ... up -d` y `restart app`; pruebas con `.venv/Scripts/python.exe -m pytest`, Mypy y `npm --prefix frontend test/build`. Evidencias, configuración, hashes, diagnósticos y resultados privados en `docs_local/automatic-evaluation-20261103/`, ignorado por Git. No se hicieron operaciones AWS en esta entrega ni se recreó EKS.

La aplicación y Compose de aceptación se detienen al cerrar la comprobación, conservando el volumen y sus resultados. Las PR permanecen abiertas para revisión humana. No se hizo commit ni push del repositorio de Frog.
