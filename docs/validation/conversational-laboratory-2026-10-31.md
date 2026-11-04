# Laboratorio conversacional — ejecución del 31/10/2026

Estado: **primer recorrido propio aceptado con límites; automatización durable
del ciclo pendiente**. No cierra el piloto empresarial ni LC-08/09 completos.
Plan: [LC-01–09](../guides/conversational-laboratory.md).
Criterios fijados antes de generar código: [v1](../labs/conversational-acceptance-v1.md).

## Preparación e infraestructura

- Perfil AWS `frog-dev`, región explícita `eu-west-1`, identidad y destino
  comprobados antes de mutar. El clúster `frog-dev` estaba eliminado.
- Plan nuevo desde el state existente: 7 altas, 1 cambio previsto de security
  group y 4 reemplazos de metadatos (tres tags y `time_sleep`). Apply: 7 altas,
  0 cambios, 4 bajas de esos metadatos. RDS, VPC y ECR conservados.
- Kubeconfig dedicado, contexto `frog-conversation-lab-20261031`; contexto global
  preservado. Se restauraron la BD de aceptación existente, clave de cifrado e
  identidad administrativa; no se regeneró la clave.
- Frog se reconstruyó y desplegó con etiqueta única
  `conversation-20261031-initial`. La configuración persistida sigue siendo
  autoridad y se añadió únicamente el repositorio del nuevo laboratorio.
- Azure Responses respondió HTTP 200 y `completed` con el deployment existente
  `gpt-6-luna`. Esto verifica acceso al modelo, no el chat aún sin implementar.
  La clave se provisionó en un Secret dedicado de la aplicación, sin imprimirla.

## Fuente e imágenes

Fuente Frog: commit `958a97c06406806be7eea15943afc5573535b889`, **árbol dirty**.
El registro privado conserva hashes de los fuentes Python empaquetados; el commit
por sí solo no describe estos builds.

| Imagen | Identidad publicada |
|---|---|
| Runner reconstruido para generación | `frog-agent-runner@sha256:ce0f1ffd057e2d7c8e9249689e2ee9509b886439e686c06f3e5859bf6b3059b7` |
| Runner derivado con navegador | `frog-agent-runner@sha256:2ebcdf3f1ea612075dbc75d3e0a652668158ec972a1e64a0a7e0a3d44d18ca16` |

Los repositorios están en el ECR de `eu-west-1` de la cuenta autorizada. Registrar
por cada ejecución el digest observado del Pod, además de la referencia deseada.

## Navegador: comprobación de infraestructura

Playwright Python **1.64.1**, Chromium **156.0.8078.4**. Instalación según las
[instrucciones oficiales de contenedores](https://playwright.dev/python/docs/docker).

- Docker: raíz de solo lectura, usuario no root, capabilities retiradas,
  `no-new-privileges`, home/tmp efímeros y Landlock activos. Chromium arrancó y
  pulsó un botón de una página de comprobación. `pip check`: PASS.
- EKS: Job `conversation-browser-smoke-20261031`, misma imagen y restricciones,
  pool de runners con DefaultDeny. Misma pulsación: PASS. Resultado y metadatos
  del Pod guardados antes de retirar exclusivamente ese Job.

Estos comandos ejecutaron Playwright de forma explícita: **no fueron una
evaluación de aplicación realizada por un agente** y no cierran LC-04.

## Creación de aplicación mediante Frog

Repositorio privado: `SergioReyesM24/frog-conversation-lab`. Bootstrap del operador
`40c03b6e19eaa8f956247b240c25ef44c7e0e6e0`: solo README con especificación inicial,
AGENTS.md, gitignore y requirements vacío. Sin código de aplicación ni ticket de
cambio posterior. La suite externa no está en el repositorio editable.

- Análisis de especificación mediante Frog/EKS, Codex CLI 0.162.1 + Azure:
  `6db053c9c2af494eb24fa9ff04d61414`, SUCCESS.
  Ejecución `repository-action-b2e2cb9ed2d1bb9d02fdcad3-1`.
- Implementación mediante la corrección del informe:
  `664e2e2dbc0c48979ae6c8d969170aad`, SUCCESS.
  Ejecución `repository-action-20c377be348238e9b39614b2-1`.
  [PR inicial #1](https://github.com/SergioReyesM24/frog-conversation-lab/pull/1),
  commit `668f90e9aaa3baab3fe96a38c93c0c2cc477bc0d`.
- Se intentó personalizar el prompt de correcciones y la API lo rechazó por ser
  fijo. No se alteró esa regla: se utiliza el informe y el comportamiento existente.

## Despliegue y primera evaluación funcional

- 16 unittest PASS en Linux, tanto en el worker como en Docker independiente.
  Ejecución Windows: 13 errores de cleanup por SQLite sin cerrar, conservados
  como defecto real; no se omiten ni se debilitan pruebas.
- El primer build no informó revisión porque el Dockerfile generado espera
  `--build-arg REVISION`. Se corrigió el comando del operador, sin editar código
  de aplicación; build recipe `revision-v1`, imagen final
  `frog-conversation-lab@sha256:ff3a3095e0644b2bf98f9a0b47870bdd7f82bc4b4dcefc4cfb6e1c0958610abe`.
  Digest observado del Pod coincide. El recibo del primer despliegue incompleto
  se conserva por separado.
- Se añadió DNS Auto Mode al namespace de aplicación reutilizando la política
  que instala el publicador EKS de Frog; la selección kube-dns por sí sola no
  cubre ese resolver. El primer intento de chat falló; después de corregir red,
  el operador confirmó 4 monitores y recibió una respuesta real Azure en el front.
- Aceptación móvil del operador: viewport efectivo 391 CSS px, sin overflow
  horizontal. La captura móvil falló en la herramienta; no se declara una imagen
  inexistente. Captura de escritorio conservada en evidencia privada.
- Evaluación **real por agente con Chromium en EKS**:
  `c20f782c8b9048a698164865a807ba0e`, ejecución
  `repository-action-612baf8ebbb2b9e1e5ecd630-1`. Imagen observada del evaluador
  coincide con el digest browser anterior. Informe y logs persisten tras cleanup.
- La ejecución del agente terminó SUCCESS, pero su **veredicto funcional es
  desfavorable**. Reprodujo `crypto.randomUUID is not a function` por HTTP interno:
  el botón se deshabilita antes del try y no se envía `/api/confirm`. CHAT-02/04/05
  fallan; CHAT-01/07 quedan inconclusos; CHAT-03/06/08 pasan. SHA coincide al inicio
  y final, tokens ausente/inválido dan 401 y se observa presencia de Authorization
  desde el front sin imprimir su valor.
- El evaluador conserva sus primeros intentos incompletos: inicialmente cerró
  contextos antes de esperar resultados y confundió el mensaje de usuario con
  respuesta. Los corrigió en su informe; no acreditan Azure ni un fallo del
  proveedor. Necesita instrucciones explícitas de espera y prueba de procedencia
  del modelo. No se guardaron capturas del agente; evidencia durable textual.

## Ticket de cambio

[Issue #2](https://github.com/SergioReyesM24/frog-conversation-lab/issues/2):
umbral 5 inclusive, confirmación HTTP interno, cierre de conexiones SQLite y
metadatos acotados de llamada Azure. La suite externa permanece intacta.
Análisis Frog `913a0645a4e2415e91df3ee6afa8f4a2` admitido en EKS sobre la rama de
la PR inicial, sin fusionarla. La entrada del ticket y la secuencia de comandos
son del operador; no se afirma un poller GitHub Issues ni un bucle autónomo nativo.

Primera implementación del ticket: acción `90d97d3ae87c400f92fa328ee9ae3160`,
ejecución `repository-action-7ea225ab8bc34276f99353da-1`, SUCCESS.
[PR #3](https://github.com/SergioReyesM24/frog-conversation-lab/pull/3), primer
commit `a9dc973708f3b88d451274712e41927135abcdb6`. Imagen observada
`frog-conversation-lab@sha256:e1f7504085d422b73d194f0fdc1b771bf1d36a3b98768afc538f7791b0994878`.
21 unittest PASS en Linux y Windows, sin los errores SQLite anteriores.

Evaluación del primer candidato: `d0460ea55f9047b6b372ee7225d6d163`, ejecución
`repository-action-7fab053aa50c2b9064c87b20-1`, SUCCESS. El agente informa ocho
CHAT positivos, con intentos iniciales incompletos conservados. Observó respuesta
Azure HTTP 200, deployment `gpt-6-luna`, ID de respuesta y contadores de tokens;
confirmaciones UI de 4, 5, 6 y 10, validación y aislamiento. La doble pulsación y
recarga conservaron un ID; la repetición HTTP de una referencia se comprobó aparte
por el operador contra el backend real, con dos respuestas idénticas HTTP 201.
Estas sondas técnicas no se presentan como acciones de navegador del agente.

La revisión humana descubrió que, después de bloquear 5 unidades sin motivo,
la etiqueta aún indicaba «opcional». El primer prompt candidato incluía CHAT y
umbral, pero no el texto completo del ticket: sus ocho observaciones positivas
no acreditan todos los requisitos. Se fijó un [suplemento de aceptación](../labs/conversational-followup-v1.md)
sin cambiar los criterios originales, y se devolvió el hallazgo a Frog.

Segunda implementación: análisis `685cdcb9578943e7bdf722e723ee883f` y corrección
`c1355f423bdd4b40b4b2ef80322a55fc`, ejecución
`repository-action-eede3a0caf115b8147676946-1`, SUCCESS. Commit
`e72d6ccb4a50e7ab5a732ab83a88fcc97a96f22e`, generado por Frog. Expone el umbral
del servidor, sincroniza etiqueta/ayuda durante edición y validación y corrige
el pie documental obsoleto. 21 unittest PASS en el worker Linux, en Docker
independiente y en Windows. Imagen final observada
`frog-conversation-lab@sha256:89ccb0b96a79d2371a39f4c423e9099bd4e0bb4b3c8667d67685db9a2ea40bda`.

La corrección produjo una PR auxiliar #4 sobre la rama de #3. El operador llevó
su commit a la misma rama de #3 mediante **push fast-forward normal**, sin force,
rebase ni cambios manuales al código. GitHub marcó #4 como integrada al alcanzar
su commit en esa rama base. **PR #1 y #3 siguen pendientes de revisión; main
no se ha actualizado.** Un primer snapshot GitHub posterior al push falló por
cambio de revisión durante su lectura; el retry adoptó el HEAD ya publicado sin
repetir el push. Recibo y estado recuperado conservados.

La comprobación humana del commit final confirmó etiqueta correcta al editar
4 → 5, rechazo de espacios, conservación de fecha/cantidad, resumen y recibo.
Evaluación final: `bcd8d953e30642c6a02b9761c88878b4`, ejecución
`repository-action-241f4edd43a90f5e67fe5e5a-1`; incluye texto completo del ticket,
CHAT y HUMAN-01/02. SUCCESS, conclusión funcional **favorable con limitaciones**:
ocho CHAT y ambos HUMAN positivos. SHA correcto antes/después y recibo de imagen
independiente. Se observaron referencias de confirmación y respuesta Azure real
con deployment, ID y uso 60/230/290 tokens. El agente contabilizó dos intentos de
modelo, uno incompleto por su propio guion; no imprimió credenciales.

Se conservan errores del evaluador: utilizó inicialmente una API inexistente de
Playwright, confundió un aviso antiguo con el resultado de un guardado pendiente
y consultó un input después de que el resumen lo hubiera reemplazado. Recuperó
esas observaciones en contextos nuevos, sin ocultar los intentos incompletos.
El informe no acredita pruebas Windows: esas las realizó el operador. CHAT-07
acredita doble clic y recarga UI, no dos POST con igual UUID; esa sonda HTTP real
independiente se conserva para el primer candidato. No se atribuye al agente.

La revisión manual final confirmó también respuesta Azure, etiqueta y espacios,
confirmación y vista de 391 CSS px sin overflow; capturas de escritorio y móvil
guardadas. No se forzó caída/recuperación del modelo en la revisión final. No hay
capturas del agente: sus evidencias durables son el informe y los logs importados.

## Herramientas, comandos y publicación

Host: Python 3.12.10, Docker 29.1.2, AWS CLI 2.37.4, Terraform 1.16.4,
kubectl 1.34.1; CLI de agente 0.162.1,
Playwright 1.64.1 y Chromium 156.0.8078.4. Versiones completas en evidencia privada.
Comandos reales principales, además de los de infraestructura del runbook:

```powershell
docker build -f Dockerfile.runner --target runner -t frog-agent-runner:conversation-20261031-base .
docker build --build-arg RUNNER_IMAGE=frog-agent-runner:conversation-20261031-base -f deploy/runners/Dockerfile.browser -t frog-agent-runner:conversation-20261031-browser deploy/runners
python -m unittest discover -s tests -v
python -m scripts.conversation_lab_deploy --help
python -m ruff check scripts/conversation_lab_deploy.py
python -m mypy scripts/conversation_lab_deploy.py --explicit-package-bases --follow-imports=silent
```

El unittest se ejecuta desde el checkout de cada commit de la aplicación, no
desde la raíz de Frog; la variante Linux monta ese checkout de solo lectura en
el runner y usa `/tmp` efímero. Los despliegues reales usan `--slot`, SHA completo,
kubeconfig/contexto dedicado, endpoint/modelo Azure configurados y recibo por
intento; se conservan sus argumentos exactos sin valores secretos en evidencia
privada. `--help` solo documenta cómo consultar esos argumentos, no acredita un
despliegue adicional. Ruff y Mypy del comando: PASS. No se añadieron Protocols.

Se publicaron resúmenes completos mediante `GitHubReviewProvider` existente:
comentarios `6546904303` en PR #1 y `6546906378` en PR #3 para sus respectivas
revisiones. Repetir cada publicación conservó el mismo ID; no duplicó comentarios.
Los resultados son históricos e informativos, nunca aprobaciones automáticas.

Tras avanzar la rama, `6546906378` se actualizó a **STALE**, conservando su
resultado anterior. El informe final está en el comentario `6547132219` de PR #3;
repetir su publicación conservó ese mismo ID y volvió a verificar HEAD.
El navegador del operador comprobó el informe renderizado en Frog con sus tres
tablas y descargó el Markdown: **11.707 bytes, idénticos** al reporte persistido,
SHA-256 `c514cca5f221bf79802977d1143f19ace39d4864ce8ed3344cadcbac3489f46a`.
No se interpreta la presencia de un informe histórico como disponibilidad actual.

## Pendientes y conservación

Pendientes: bucle automático durable acotado, disparadores/despliegue integrado,
resultado estructurado y aceptación de recovery/cancelación/agotamiento del ciclo.
No se acredita SSO, Claude, autoaprobación o auto-merge del producto. El ensayo del
navegador Docker es de infraestructura, no un workflow Frog/CLI/modelo con navegador
en Docker; no extrapolar el recorrido EKS a todos los runtimes.

Evidencia privada en `docs_local/conversational-lab/`: plan/apply, hashes e imágenes,
Job y logs de navegador, admisiones y resultados de Frog. EKS y Frog permanecen
activos para continuar el ensayo. El baseline está desplegado para reproducir
sus defectos; el candidato final está listo por el SHA/digest indicado. Comprobación
final: ambos Pods READY, ambos `/deployment` correctos y sin Jobs/Pods en
`frog-runners`. Los resultados y logs se importaron antes del cleanup. El Job de
smoke se retiró tras guardar sus logs/metadata. Imágenes, datos y diagnóstico se
conservan; no se retiraron RDS ni recursos compartidos.

Accesos de revisión mientras sigan activos los port-forwards del operador:
Frog `http://127.0.0.1:8093`, baseline `http://127.0.0.1:8100` y candidato
`http://127.0.0.1:8101`. No son endpoints públicos ni servicios permanentes.
El informe final se localiza en Repositorios → frog-conversation-lab → acción
`bcd8d953e30642c6a02b9761c88878b4`. Capturas finales del operador:
`final-desktop.png`, `final-mobile.png` y `final-required-justification.png` bajo
la evidencia privada. Los fuentes Python del runner no cambiaron entre build
y comprobación final, según sus hashes; el checkout de la aplicación está limpio.
