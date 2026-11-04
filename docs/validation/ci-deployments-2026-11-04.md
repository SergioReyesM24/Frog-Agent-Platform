# EV-03: despliegues notificados por CI — 04/11/2026

## Alcance y resultado

Aceptación real en una instalación aislada Compose/Docker: formulario por
repositorio, tarea nativa con GitHub y Codex/Azure reales, PR publicada por Frog,
espera de recibo, URL efímera por PR y evaluación con Chromium. Resultado
funcional PASS para un criterio, conservado como histórico STALE después de
sustituir el despliegue. No se aprueba ni fusiona la PR.

El pipeline se ejercitó mediante un proceso local que construye/despliega la
aplicación real y envía HTTP autenticado al control plane; no fue un workflow
alojado en GitHub Actions. El ingress de prueba remite el tráfico a la aplicación
sin modificar sus respuestas de negocio y publica `/pr/10`; `/deployment`
devuelve 404. No se usaron agentes falsos ni intercepción HTTP del navegador.

EKS sigue retirado por petición del propietario. Esta ejecución no acredita
Kubernetes/EKS, Claude, Bitbucket, SSO/API Gateway corporativos ni aprobación
automática. La evaluación de navegador utiliza Docker; el runtime local de tareas
nativas no está soportado y no se presenta como validado.

## Código e imágenes

Repositorio Frog en `958a97c06406806be7eea15943afc5573535b889`, árbol modificado.
No equivale a ese commit limpio. No se hizo commit ni push del repositorio Frog.
Se guardaron hashes de los archivos Python y assets finales en evidencia privada.

| Uso | Identidad inmutable local de Docker |
|---|---|
| Control plane del recorrido con agente | `sha256:cdcc024ef6251f124586a21a9999262d6dd4b487b5a5b76f3756cda355444a75` |
| Runner de implementación y evaluación | `sha256:d6cdcf90cfdf6e88f38dd9ec9306b52011ee3b1a927c596de5693691985baea2` |
| Control plane final, ajustes de lectura móvil/vigencia | `sha256:275d7e7ef639b91776acfe01f1fe3dbc6ba2c644ab3308e1ec57fcc559a2c573` |
| Aplicación de la PR #10 | `sha256:0b33d439e1b64a646cd8c11f04f86b80b283b7e7d938775985b64e2aa2955060` |

Son identidades locales de imagen, no digests de manifests publicados en ECR.
El runner deriva de la imagen con navegador validada el 03/11 y copia el código
actual de `app`. Ambos control planes contienen el mismo código Python de esta
entrega; el último incluye los ajustes finales del frontend. El agente usa Codex
CLI 0.162.1 con el modelo Azure configurado y Playwright Python/Chromium.
Docker Engine 29.1.2. No se actualizó la instalación operativa del usuario.

Comandos principales, desde la raíz (credenciales omitidas):

```powershell
npm --prefix frontend test
npm --prefix frontend run build
docker build -f Dockerfile.control-plane -t frog-control-plane:ci-deployments-20261104 .
docker build -f docs_local/ci-deployments-20261104/Dockerfile.browser -t frog-agent-runner:ci-deployments-20261104 .
docker compose -p frog-evaluation-20261101 -f docs_local/ci-deployments-20261104/compose.json up -d
docker compose -p frog-evaluation-20261101 -f docs_local/ci-deployments-20261104/compose.json restart app
```

## Recorrido observado

1. Instancia `8092`, volumen aislado `frog-evaluation-20261101-data`, sin pollers
   ajenos. Credencial CI nueva y exclusiva guardada cifrada mediante administración.
   Desde el navegador real se seleccionó `preview-ci`, se guardó la política de
   publicación de PR y se pulsó Aplicar; el formulario mostró configuración activa.
2. Frog recibió la tarea nativa `nt_6ad8c55fc98e46e8a48c726c845112d5`, ejecución
   `054d74b5-f100-4490-970e-b94481992ec3`. El agente inspeccionó la aplicación y
   añadió exclusivamente `docs/frog-ci-preview-evaluation.md`. Se ejecutaron los
   tests del repositorio durante el workflow. El cambio documenta comportamiento
   existente: esta prueba no es una nueva corrección de lógica de negocio.
3. Frog publicó [PR #10](https://github.com/SergioReyesM24/frog-conversation-lab/pull/10),
   SHA `3a6ed283bc2bd5314f013d38c7ecb5422426d2dc`. La PR queda abierta.
   La evaluación automática `48261aa788321236907b059078815247` apareció en la
   tarea con `WAITING_FOR_DEPLOYMENT`, sin intervención para lanzarla.
4. Se reinició el control plane antes del aviso. Se conservaron ID y deadline de
   la evaluación; no se creó otro intento. La política y criterios originales
   permanecieron en la admisión inmutable.
5. Se obtuvo el SHA real de Git, se construyó su Dockerfile y se desplegó la imagen
   exacta. El ingress sirvió `http://host.docker.internal:8103/pr/10` al runner;
   la ruta local equivalente respondió 200 y `/deployment` respondió 404.
6. El proceso de despliegue envió PR, SHA, URL, digest, ID y fechas. Recibo
   `01b2989379bca572948dc9315fbeff98035eeaa6b74fbd2a420bb0e0aa56e6d8`.
   Frog vinculó la identidad y arrancó al evaluador
   `repository-action-a9434653bff1646d2d9034e2-1` automáticamente.
7. Otro agente usó Chromium en contextos nuevos de escritorio 1440×1000 y móvil
   390×844. Pasó de cuatro a cinco unidades, observó la justificación obligatoria
   y trató de guardar con tres espacios: error visible y sin Confirmar solicitud.
   No llamó directamente a APIs de negocio. Resultado AC01 PASS; duración de la
   acción aproximadamente 2m12s.
8. Se comprobó el informe renderizado desde la tarea, acceso a logs persistidos
   y descarga Markdown desde el historial de evaluaciones. La descarga coincide
   byte a byte con el reporte durable, SHA256
   `27ba6825a02460cfd07856b53cc19c73370fb487972c8a5f7f2cd2bb7101f897`.
9. Se reinició realmente la aplicación y se notificó otro despliegue sobre la
   misma URL. El resultado anterior quedó `STALE`, `deployment_current=false`,
   conservando PASS e informe histórico. Reenviar el primer aviso o uno fechado
   antes del actual devolvió `SUPERSEDED`, sin reactivar el resultado anterior.

## Controles y fricción

- HTTP real: sin bearer 401; entorno ajeno al token 401; URL fuera de plantilla
  400; recibo correcto 202; replay idéntico 202 con el mismo ID; mismo ID con
  digest distinto 400.
- SQL: una admisión de evaluación y un intento del evaluador. Implementador y
  evaluador SUCCESS, ambos con `runtime_cleaned_at`. Un recibo ACTIVE y dos
  SUPERSEDED al concluir los ensayos. El spec del evaluador no contiene la
  referencia de credencial del CI.
- Un fallo inicial real reveló que el almacén reservaba todo `FROG_` salvo la API
  nativa. Se permitió el prefijo de despliegues manteniendo reservados los nombres
  de bootstrap. Se añadió regresión de guardado cifrado, conflicto de revisión y
  validación atómica; se reconstruyeron control plane y runner antes del recorrido.
- En pantalla estrecha, el digest sobresalía del panel integrado. Se corrigió el
  ajuste de línea y se verificaron informe y formulario sobre el servicio real.
  El navegador del operador informó viewport 400×866, clientWidth/scrollWidth 385;
  se registra ese tamaño efectivo, distinto del override solicitado 390×844.
- Se cambió la etiqueta STALE a «Resultado sin vigencia», porque puede deberse
  a otro despliegue sobre la misma URL aunque el SHA de la PR siga igual.

Regresión: **142 pruebas Python**, **72 frontend**, compilación TypeScript/Vite,
Mypy de 11 archivos sin errores y `git diff --check`. Los tests unitarios cubren
además expiración, plazos durables, eventos retrasados, resultado importado tras
sustitución durante RUNNING y prohibición de reenviar la credencial al runner.
Esas simulaciones no acreditan por sí mismas esos casos con un agente real.

## Límites y conservación

El CI declara la correspondencia SHA/imagen/URL. Frog no inspecciona el contenido
de la imagen y un 202 no acredita conectividad. En esta aceptación se construyó
el Git SHA de la PR y se contrastó la identidad local de la imagen desplegada.
La UI bloqueó la justificación vacía antes de enviarla; el criterio no acredita
por separado el rechazo del backend. Se cubrió un criterio funcional, no toda
la aplicación ni la precisión general del evaluador.

Siguen pendientes la aceptación EKS, eventos de cambios externos de PR, una
vinculación manual de recibos independiente de URL fija, artefactos visuales
durables del evaluador (EV-04) y el bucle correctivo acotado (EV-05). Los avisos
solo coordinan la evaluación: el CI continúa siendo dueño del despliegue.
No se añadió ni modificó ningún `Protocol` en EV-03.

Evidencias privadas, cuerpos HTTP, hashes de fuentes, imágenes y capturas quedan
bajo `docs_local/ci-deployments-20261104/`, ignorado por Git. Se conservan BD,
credenciales cifradas y PR para revisión. Los runners ya se limpiaron después
de importar resultados; los contenedores temporales de aplicación/ingress y el
control plane aislado se detienen al finalizar, preservando sus datos.
