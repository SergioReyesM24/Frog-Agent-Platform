# Roadmap de Frog Agent Platform

Última revisión: **31 de octubre de 2026**. Documento de trabajo vivo.

Objetivo: convertir Frog en una plataforma que ejecuta cambios mediante agentes, los valida y reúne evidencia para revisarlos, aprovechando las herramientas y la infraestructura de cada organización.

**Prioridad confirmada:** alpha pública y piloto interno en paralelo. La disponibilidad de una pipeline corporativa que entregue endpoint y SHA todavía está por aclarar. El piloto comenzará por descubrir esa integración; no se presupone acceso ni se bloquea la alpha por ella.

**Capacidad de producto añadida, 23/10/2026:** entrada nativa por API, sin Jira ni Linear. Alcance inicial confirmado por el usuario: crear tareas y lanzar ejecuciones con agentes ya configurados. Se incorpora como H8; crear/configurar agentes mediante API y un tablero de ticketing completo quedan fuera del primer alcance.

**Configuración de producto acordada, 25/10/2026:** administrar conexiones, endpoints, credenciales y ajustes desde la UI y persistirlos en SQLite en local o PostgreSQL en Kubernetes. El uso normal no requiere crear ni editar un `.env`. La conexión a la BD y la clave de cifrado permanecen fuera de ella. Se incorpora a H5-12–17 como parte de la preparación de la alpha; es trabajo pendiente, no comportamiento ya implementado.

**Orden de trabajo confirmado, 25/10/2026:** continuar H1 desde H1-01 y seguir los puntos del roadmap. La auditoría preparatoria de H5 ya realizada no adelanta publicación, cambio de visibilidad ni quickstart respecto a H1.

## Visión técnica compartida

```mermaid
flowchart TD
    W[WorkItem] --> E[Execution: agente e intento]
    E --> S[Estado exacto del workspace: H1]
    S --> V[Validación: H1]
    V --> C[Commit candidato: SHA inmutable]
    C --> N[Entorno del cliente: H3]
    N --> A[Evaluación: H4]
    C --> R[Review]
    V --> F[Evidencias correlacionadas]
    A --> F
    R --> F
    K[H2: acreditar ejecución y recovery en EKS] -.-> E
```

Es una visión de relaciones y trazabilidad, no una definición de clases, tablas, Protocols ni un pipeline obligatorio para todos los workflows. Las validaciones previas al commit identifican el estado exacto del workspace y su intento; los entornos desplegados y sus evaluaciones identifican el SHA publicado. Build, lint o análisis de seguridad podrán consumir el mismo estado si un caso real lo necesita, sin comprometer ahora esas ampliaciones.

**Invariante para H3/H4:** un entorno solo puede acreditar un cambio si se verifica que ejecuta el SHA inmutable esperado. Una rama, etiqueta o URL sirve para localizarlo, pero no basta como identidad de la revisión; si la correspondencia no se puede comprobar, la evaluación no acredita ese cambio.

## Cómo llevar el control

- `[x]` significa cerrado con evidencia enlazada; `[ ]` significa que queda trabajo, incluida la validación pendiente de algo parcialmente implementado.
- Los IDs son estables: pueden usarse en issues, PRs y conversaciones. Al cerrar una tarea, añadir enlace al cambio o informe y fecha. No marcar una fase completa por tener solo su implementación.
- Estados adicionales en el texto: **POR DEFINIR**, **BLOQUEADO** y **DIFERIDO**. Una dependencia futura no es por sí sola un bloqueo actual.
- Mantener como máximo un hito técnico principal y una tarea de producto en curso. Responsable inicial de las tareas abiertas: por asignar.
- Revisar el documento al cerrar cada hito y durante el piloto. Los informes históricos prueban su versión y escenario; no certifican automáticamente el HEAD actual.
- No hay fechas de entrega comprometidas: faltan capacidad semanal, alcance del piloto y presupuesto. Estimar después de cerrar esas decisiones.

## Punto de partida comprobado

| ID | Capacidad | Estado y evidencia |
|---|---|---|
| B01 | Separación entre ejecución CLI y lifecycle del runtime | Implementada: [arquitectura de runners](docs/architecture/agent-runner.md). |
| B02 | Jira/Linear, GitHub/Bitbucket y selección de agentes | Adaptadores presentes; la cobertura real varía por proveedor. [Estructura](docs/architecture/estructura-proyecto.md). No equivale a certificar todas las combinaciones. |
| B03 | Golden externo Python con Linear, GitHub y agentes Docker | PASS documentado: cuatro tickets y cuatro PRs, continuaciones y reinicios. [Golden 22/10](docs/validation/golden-e2e-docker-codex-orchestrator-2026-10-22.md). La planificación y los merges los hizo el orquestador externo; Frog no incorpora por ello un scheduler o auto-merge permanente. |
| B04 | Kubernetes, PostgreSQL y recovery | Jobs reales en kind y validación del control plane; varios proveedores/agentes son sintéticos. [MVP Kubernetes](docs/validation/kubernetes-mvp-2026-10-19.md). Falta golden externo completo en EKS. |
| B05 | Conversaciones Codex en runtimes efímeros | Checkpoints durables y ACK; [cierre de hardening](docs/validation/agent-conversations-hardening-closeout.md) y golden posterior. No se presupone la misma garantía para todos los CLIs. |
| B06 | Entornos Docker por repositorio y perfiles Python/JUnit | Existen: [Docker](docs/guides/docker-repositories.md), [perfiles](docs/guides/repository-test-profiles.md). Node tiene pruebas de flujo; falta acreditar el recorrido remoto polyglot completo. |
| B07 | Dashboard, configuración asistida y acciones de repositorio | Presentes: [README](README.md), [acciones](docs/guides/repository-actions.md). Queda medir la experiencia de una instalación nueva. |
| B08 | Base Terraform AWS y manifiestos Kubernetes | Existen: [guía EKS](docs/guides/aws-eks-terraform.md), [manifiestos](deploy/kubernetes/). Tenerlos no demuestra un despliegue cloud validado. |
| B09 | Calidad medida en el golden del 22/10 | Informe final: 848 passed, 47 skipped; build frontend PASS. Ruff: 65 errores; mypy: 38 errores en 15 archivos, también reproducidos en su baseline. No se ha vuelto a ejecutar esa suite para redactar este roadmap. |

## Decisiones de arquitectura que condicionan el plan

Se conservan las fronteras de [AGENTS.md](AGENTS.md) y la [arquitectura documentada](docs/architecture/estructura-proyecto.md). Este roadmap no aprueba contratos nuevos ni modifica código de ejecución.

| Tema del material original | Tratamiento en el roadmap |
|---|---|
| SPI, registry universal y plugins descargables como primera fase | **No se adopta:** contradice AGENTS.md. Primero mejorar una capacidad concreta mediante adaptadores y protocolos existentes. La composición puede seguir conociendo proveedores. |
| «Añadir un proveedor sin tocar nada» | Añadir un proveedor debe quedar limitado a su adaptador, configuración y composición, sin modificar reglas de dominio, persistencia, workflows ni lógica de ejecución existente. Una capacidad nueva que exija cambiar esas reglas necesita alcance y decisión propios. Un fake sirve para pruebas, pero no cuenta como segunda implementación real para justificar un Protocol. |
| Nuevos `EnvironmentProvider`, `EvaluationProvider`, etc. | Nombres orientativos del material, no interfaces aprobadas. Primero un caso real concreto; solo extraer un Protocol con dos implementaciones reales, misma semántica, consumidor neutral y sin protocolo existente equivalente. |
| Frog desplegando cualquier aplicación | La primera integración reutilizará el CI/CD del cliente o un entorno aportado. El cliente mantiene build, secretos y dependencias de la aplicación. Frog correlaciona revisión, disponibilidad y evaluación. |
| Una imagen con todos los lenguajes | Evitarla. Comparar imágenes de runner por proyecto con validaciones separadas coordinadas por el control plane, antes de decidir implementación. |
| Una entidad persistida para cada nombre de fase | Persistir identidades, intentos y resultados necesarios para recovery y auditoría; decidir tablas/modelos cuando exista el flujo concreto. |
| Open core inspirado en LiteLLM | Dirección a definir, sin copiar automáticamente su licencia, catálogo comercial ni arquitectura. La licencia de Frog y el reparto OSS/comercial siguen abiertos. |

## Hitos y dependencias

| Hito | Resultado verificable | Depende de | Prioridad |
|---|---|---|---|
| H0 | Alcance, decisiones iniciales y baseline reproducible | — | Ahora |
| H8 | API propia para crear tareas y lanzar agentes sin tracker externo | H0 y contrato mínimo de entrada nativa; reutiliza la ejecución existente | Prioridad de producto añadida el 23/10; diseño antes de otro proveedor externo |
| H1 | Extensibilidad demostrable y validación remota polyglot | H0 | Siguiente hito técnico |
| H2 | Golden externo completo en EKS | H0 y alcance runtime elegido; H1 para afirmar polyglot | Después de H1; infraestructura preparable en paralelo |
| H3 | Primer entorno evaluable vinculado a un SHA | Descubrimiento del piloto; H0 | Descubrimiento desde ahora; implementación tras H1 |
| H4 | Evaluación reproducible y evidencia de mejora | H3; H1 si requiere toolchain separada | Tras primer entorno |
| H5 | Alpha pública instalable y honesta | H0 y checklist de publicación | Licencia, revisión de contenido y quickstart desde ahora; antes que otro proveedor |
| H6 | Piloto interno medido | H0; H3/H4 para evaluar comportamiento | En paralelo a alpha |
| H7 | Gobernanza comercial y operación a escala | Demanda observada en H6 | Diferido |

La alpha no necesita esperar a evaluaciones, EKS o todos los lenguajes: deberá describir el alcance que esté acreditado. Anunciar soporte polyglot remoto o preparación para producción exige cerrar sus hitos respectivos.

## H0 — Alcance y baseline

- [x] **H0-01** Consolidar el material en este roadmap y contrastarlo con documentación y puntos relevantes del código. Evidencia: este documento, 22/10/2026.
- [x] **H0-02** Confirmar la prioridad: alpha pública y piloto interno en paralelo. Decisión del usuario, 22/10/2026.

- [x] **H0-05** Reproducir el baseline del HEAD elegido: suite, frontend, Ruff y mypy; distinguir skips, fallos y deuda aceptada con seguimiento. Evidencia: [baseline del roadmap](docs/validation/roadmap-baseline-2026-10-22.md), 22/10/2026, revisión `1310e64181d8228552793c56fe65792ccd529cb0`: 848 passed, 47 skipped, 209 subtests; tests y build frontend PASS; Ruff 65 avisos en app/137 incluyendo tests; mypy 38 errores en 15 archivos. Deuda registrada, sin aceptación de release implícita; correcciones en H0-06.
- [ ] **H0-06** Triar deuda de calidad y convertirla en tareas concretas; corregir primero defectos que afecten al alcance publicado. Lotes Q01–Q06 en el [baseline del roadmap](docs/validation/roadmap-baseline-2026-10-22.md). No relajar tipos, tests o reglas para cerrar el hito.
  - **Q01 cerrado, 22/10/2026:** [composición y ejecución](docs/validation/quality-q01-2026-10-22.md), 19 diagnósticos mypy eliminados, 126 tests y 27 subtests aprobados.
  - **Q02 cerrado, 22/10/2026:** [datos opcionales y resultados](docs/validation/quality-q02-2026-10-22.md), otros 11 diagnósticos eliminados, 41 tests aprobados (35 anteriores conservados y 6 nuevos).
  - **Q03 cerrado, 23/10/2026:** [tipado restante](docs/validation/quality-q03-2026-10-23.md), ocho diagnósticos eliminados; mypy PASS en 151 archivos; 63 tests y 8 subtests aprobados, 1 skip; stub del SDK contrastado con su implementación. Sin avisos Ruff nuevos en Q01–Q03.
  - **Q04 cerrado como auditoría, 23/10/2026:** [lint con posible efecto funcional](docs/validation/quality-q04-2026-10-23.md), 37 avisos clasificados sin defecto demostrado ni cambios de fuente; 145 tests y 14 subtests aprobados, 7 skips PostgreSQL. Mypy sigue PASS; 903 IDs de tests conservados. Los avisos revisados no se silenciaron.
  - **Q05 cerrado, 23/10/2026:** [limpieza mecánica de lint](docs/validation/quality-q05-2026-10-23.md), 106 avisos eliminados en 58 archivos; Ruff 137 → 31, mypy PASS, 903 IDs conservados. Suite global: 855 passed, 47 skipped y un fallo introducido al combinar contextos de un test; se corrigió su alcance y el módulo se revalidó con 13 passed. La corrida global fallida se conserva como tal, sin etiquetarla como PASS posterior.
  - **Q06 cerrado, 23/10/2026:** [dependencias de tests HTTP](docs/validation/quality-q06-2026-10-23.md), httpx2 y sus dependencias fijadas sin modificar los pins anteriores; advertencia Starlette resuelta sin silenciarla. Instalación limpia y pruebas HTTP PASS; suite global posterior a Q05: 856 passed, 47 skipped, 209 subtests, sin warnings. Frontend 7 tests y build PASS; mypy PASS en 151 archivos.
  - **Q07 cerrado, 23/10/2026:** [capturas explícitas en callbacks](docs/validation/quality-q07-2026-10-23.md), once B023 eliminados fijando las variables de cada iteración, sin cambiar lifecycle ni assertions. Ruff 31 → 20; 17 tests y 6 subtests PASS; mypy PASS en 151 archivos; 903 IDs conservados.
  - **Q08 cerrado, 23/10/2026:** [preflight obligatorio de conversaciones](docs/validation/quality-q08-2026-10-23.md), rechazo controlado antes de persistir si el runner no ofrece validación invocable; B009 eliminado sin ampliar Protocols. Ruff 20 → 19; 46 tests PASS, 18 skips PostgreSQL; mypy PASS en 151 archivos; colección 903 → 908 con cinco casos nuevos y ninguno retirado.
  - **Q09 cerrado, 23/10/2026:** [rechazo atómico de historia remota inválida](docs/validation/quality-q09-2026-10-23.md), corregido `TypeError` previo a validación con `runs/events=None`; regla de listas compartida entre resumen e importación. Catorce variantes comprueban rechazo, rollback y reintento con la misma secuencia; módulos completos 54 tests PASS, mypy PASS en 151 archivos. Colección 908 → 923; Ruff conserva 19 avisos, sin relajar reglas.
  - **Q10 cerrado como cobertura, 23/10/2026:** [barreras de error del worker](docs/validation/quality-q10-2026-10-23.md), dos tests nuevos verifican que un fallo de retención no oculte cancelación/timeout y que el entrypoint emita un error estructurado redactado con salida 2. Aplicación intacta; módulos de runtime 54 tests y 2 subtests PASS, mypy PASS; colección 923 → 925. Ruff conserva 19 avisos.
  - **Revalidación conjunta Q01–Q10, 23/10/2026:** [consolidación anterior a H8](docs/validation/quality-consolidation-2026-10-23.md), suite completa 878 passed, 47 skipped y 209 subtests; frontend 7 tests y build PASS; mypy PASS. Base consolidada y publicada en `ee41415`; Ruff conserva los 19 avisos auditados.
  - **Pendiente:** 18 avisos Ruff en aplicación tras Q11 (12 TRY004 y 6 BLE001) y decisión sobre deuda aceptada para publicar; tests sin avisos Ruff. Los avisos conservados no conceden una excepción de release. Q01–Q10 están cerrados. [Q11](docs/validation/quality-q11-2026-10-23.md), 23/10: revisión inválida de checkpoint mantiene HTTP 422/estado intacto y cobertura directa del publicador; 25 passed, 10 skipped, mypy PASS. Ruff baja a 18 avisos (12 TRY004 y 6 BLE001). H0-06 sigue abierto hasta resolver o acordar la deuda restante.
- [x] **H0-07** Crear matriz de soporte: proveedor × operación × runtime × CLI, indicando probado real, sintético y no soportado; empezar por las combinaciones del piloto y alpha. Evidencia: [matriz de soporte](docs/guides/support-matrix.md), 23/10/2026, 24 combinaciones con fuentes versionadas y límites explícitos. Distingue golden Docker externo, escenarios mixtos en kind, adaptadores sin E2E externo, capacidades no soportadas y EKS pendiente; no acredita un nuevo golden ni cierra H0-06.

**Cierre:** caso de uso y alcance escritos, baseline trazable, deudas priorizadas y decisiones que bloquean H1 resueltas.

## H1 — Extensibilidad y ejecución polyglot

### Integraciones mantenibles

**Criterio de aceptación:** incorporar un proveedor para una capacidad ya soportada no exige modificar dominio, persistencia, workflows ni ejecución compartida. Los cambios de producción quedan en adaptador, configuración y composition root; las pruebas y documentación acompañan esos cambios. La selección explícita de proveedores sigue permitida en composición. H1-02/03 pueden posponerse si no existe una ampliación real; no bloquean el golden polyglot ni el quickstart.

- [x] **H1-01** Inventariar las capacidades y Protocols existentes y sus consumidores. Revisar selección/publicación de PR y dependencias de proveedores; no tratar los imports de composición como defectos por sí mismos. Evidencia: [inventario de capacidades y Protocols](docs/architecture/capabilities-protocols-inventory-2026-10-25.md), 25/10/2026: 24 Protocols contrastados con AST, implementaciones/consumidores actuales, recorrido de publicación de PR y dependencias que revisar solo ante una ampliación real. 38 regresiones dirigidas PASS; sin cambios de código ni Protocols nuevos.
- [ ] **H1-02 — DIFERIDO** Identificar una ampliación real que demuestre extensibilidad. GitLab es candidato, no un requisito. El usuario confirma el 25/10/2026 que no existe necesidad real de otro proveedor; se aplaza sin implementar una integración hipotética.
- [ ] **H1-03 — DIFERIDO** Para esa ampliación, documentar qué cambia en adaptador/configuración/composición y qué reglas neutrales deben conservarse. Se aplaza junto con H1-02 por confirmación del usuario (25/10/2026); los hallazgos de H1-01 se conservan para cuando exista el caso real.
- [x] **H1-04** Añadir regresiones de las capacidades afectadas de GitHub/Bitbucket y Jira/Linear, incluidas identidades de conexión y publicación idempotente. Publicar una guía para añadir un adaptador con esas fronteras. Evidencia: [regresiones y guía](docs/validation/h1-04-adapter-regressions-2026-10-25.md), 25/10/2026: 7 casos nuevos de identidad, precedencia de configuración y confirmación externa/local; 55 pruebas dirigidas PASS, sin cambios de producción ni Protocols nuevos.
- [x] **H1-12** Añadir un test arquitectónico de imports: `app/domain.py` y módulos neutrales de `app/runtime/`, `app/workflows/`, `app/reviews/` y `app/storage/` no importan adaptadores concretos de `app.integrations.trackers.{jira,linear}` ni `app.integrations.forges.{github,bitbucket}`; incluir los nuevos proveedores al incorporarlos. Comprobar imports absolutos y relativos, también dentro de funciones. Identificar composición/fábricas por módulo y responsabilidad, sin excluir paquetes completos ni aceptar excepciones para reglas de dominio. Revisar hallazgos reales antes de mover código y probar que la regla detecta un import prohibido y permite composición legítima. Evidencia: [regla y validación](docs/validation/h1-12-provider-boundaries-2026-10-25.md), 25/10/2026: 7 pruebas PASS y Ruff PASS; 39 fuentes protegidas sin infracciones, sin excepciones de paquetes ni cambios de producción.

### Entorno del repositorio

**Hallazgo concreto:** `app/runtime/task_input.py` genera configuración remota con `repository_runtime.mode = local` y no transporta el bloque de runtime por repositorio. El runner incluye Python y Node, pero eso no acredita toolchains ni dependencias arbitrarias. No basta con activar el modo Docker dentro de otro Pod.

- [x] **H1-05** Elegir el primer stack adicional. El usuario confirma Node/TypeScript + Go el 25/10/2026: Node/TypeScript para el primer golden y Go, ausente de la imagen común, para demostrar independencia de toolchain. Evidencia y criterios: [piloto polyglot](docs/architecture/polyglot-pilot.md). Elección de stack cerrada; soporte real pendiente de H1-10/11.
- [x] **H1-06** Comparar runner con imagen del proyecto frente a validaciones en contenedores/Jobs separados coordinados por el control plane. Evidencia: [comparación de diseños](docs/architecture/polyglot-execution-options.md), 25/10/2026: edición con herramientas, configuración actual, workspace sin commit, credenciales, aislamiento, recovery y limpieza. Recomendación para el piloto Node/TypeScript + Go: imagen derivada por proyecto sin modificar la imagen común; opción A aceptada por el usuario el 25/10/2026. Implementación pendiente de H1-08.
- [x] **H1-07** Resolver **D09** para el diseño aceptado. Evidencia: [decisión de workspace](docs/architecture/polyglot-workspace-decision.md), 25/10/2026: agente, RED/GREEN y build comparten checkout/runtime; no se necesita transferencia entre validadores. Comparados SHA + patch/contenido adicional y archivo de contenido; transporte portable diferido hasta que exista consumidor separado. `WorktreeSnapshot` conserva su papel de huella, sin modelo ni Protocol nuevo. Si desaparece el runtime, no se recuperan cambios sin commit.
- [x] **H1-08** Implementar imagen del runner por repositorio con referencia fijada en el spec antes del lanzamiento Docker/Kubernetes, límites Docker explícitos y setup/tests mediante perfiles existentes. Evidencia: [implementación y validación](docs/validation/h1-08-project-runner-images-2026-10-25.md), 25/10/2026: 273 tests y 37 subtests PASS en validación conjunta H1-08/09, 46 opt-in omitidos; mypy 153 archivos y Ruff PASS. Imagen derivada Go con RED/GREEN/build en Docker real; golden completo pendiente de H1-10/11. Sin nuevos Protocols ni almacenamiento durable de artefactos de build.
- [x] **H1-09** Cubrir timeout, cancelación, fallo de setup/validación, reintentos, restart/recovery y limpieza durable con el entorno por proyecto. Evidencia: [fallos y recuperación](docs/validation/h1-09-project-runner-recovery-2026-10-25.md), 25/10/2026: imagen original conservada en replay/conversación y nueva imagen en retry explícito; corregido orden de argumentos Docker para imagen llamada create con checkpoint. Suites: 273 tests/37 subtests conjuntos H1-08/09, 30 tests/16 subtests tras corrección, 141 tests/24 subtests de trackers/recovery PASS. APIs simuladas donde se indica; goldens completos pendientes de H1-10/11. Sin socket Docker, Docker-in-Docker ni credenciales administrativas en el agente.
- [x] **H1-10** Ejecutar golden real Node/TypeScript: API nativa → agente Codex/Azure en Docker → cambio → dependencias/tests/build → PR → review remota. Evidencia: [golden y versiones](docs/validation/h1-10-node-typescript-golden-2026-10-25.md), 25/10/2026: Prueba-codex PR #6, 3 tests JUnit y 81 regresiones Python independientes PASS; probes de aserción/compilación y replays idempotentes. Cambios limitados a `pilots/node-ts`; sin cambios del motor ni Protocols. Go continúa en H1-11.
- [x] **H1-11** Ejecutar un segundo stack del piloto ausente de la imagen base, sin modificar el motor ni añadir esa toolchain al runner común. Evidencia: [golden Go](docs/validation/h1-11-go-golden-2026-10-25.md), 25/10/2026: dos intentos Codex/Azure en Docker con imagen derivada Go 1.27.3 y dependencia go-cmp fijada; PR #7, corrección del wrapper tras review y nueva review del SHA final. Aceptación independiente de los ocho blobs: 3 tests JUnit, build/formato, probes de aserción/panic/compilación y 81 regresiones Python PASS; cinco tests del wrapper PASS. Go ausente del runner común, sin cambiar el motor ni Protocols. Java y otros stacks quedan como expansión de matriz, no como soporte anunciado.

**Cierre del piloto H1, 25/10/2026:** entorno demostrado con Node/TypeScript y Go; límites publicados en la matriz de soporte. [Revalidación conjunta](docs/validation/h1-consolidation-2026-10-25.md): 984 tests y 224 subtests PASS, 51 skips; mypy 153 archivos y frontend 7 tests/build PASS. Ruff conserva 18 avisos de H0-06, sin aceptar deuda de publicación. H1-02/03 y el transporte portable mantienen su aplazamiento documentado.

## H2 — Golden cloud en EKS

- [x] **H2-01** Cuenta, región, autorización de recursos, acceso Git/modelos y red verificados. Perfil frog-dev, eu-west-1, FREE/ACTIVE sin upgrade; plan inicial de 64 altas revisado, state/planes/kubeconfig protegidos y CIDRs con 8 pruebas Terraform PASS. No se fijó un techo monetario numérico; el usuario autorizó el ensayo manteniendo FREE. [Preflight](docs/validation/h2-preflight-2026-10-25.md) y [golden real](docs/validation/h2-eks-golden-2026-10-25.md) acreditan CLI 0.162.1, Azure/gpt-6-luna y acceso efectivo.
- [x] **H2-02** Imágenes inmutables del código 97dbf11, RDS privada/cifrada y una réplica Recreate validadas. Health, SQL y permisos efectivos PASS; [PITR](docs/validation/h2-runner-default-deny-2026-10-25.md) restauró el canary y las filas exactas del T1 histórico en un clon privado con credencial propia, luego retirado. El snapshot temporal dejó de aparecer en el readback final.
- [x] **H2-03** [Golden EKS](docs/validation/h2-eks-golden-2026-10-25.md): cuatro issues/PRs reales, nueve ejecuciones SUCCESS, cinco continuaciones y reviews de los SHAs finales. Aceptación Linux independiente: 87/97/87/90 tests. Se distinguen admisión/review manuales, procesamiento/publicación automáticos y resolución manual del falso positivo T2. Linear cerró por etiquetas, conservando estado nativo Backlog.
- [x] **H2-04** Caída con Job activo y caída durante checkpoint acreditadas en T3: mismos UIDs, sesión/rama/PR, retry offline y ACK de la misma revisión tras restauración, estado durable y cleanup. La segunda prueba requirió reconciliación manual de logs por un parser defectuoso del harness; los dos intentos incompletos T2 no se cuentan como PASS. No hubo PRs/resúmenes duplicados.
- [x] **H2-05** [Red y lifecycle](docs/validation/h2-runner-default-deny-2026-10-25.md): fallo inicial DefaultAllow conservado, corrección DefaultDeny probada en nodo nuevo (30/30 muestras RDS bloqueadas desde el primer intento); DNS/Frog/HTTPS convergieron. Cancelación, timeout y OOM reales sintéticos, estado durable y limpieza PASS; 66 tests y 9 subtests del runtime PASS.
- [x] **H2-06** Publicados [costes/inventario](docs/validation/h2-costs-2026-10-25.md) y [retirada](docs/validation/h2-teardown-2026-10-25.md), con versiones, SHAs, tiempos observados, tarifas estimadas y límites de atribución de cargos. EKS y sus nodos/volúmenes retirados; 37 objetos Terraform eliminados, 27 conservados. RDS, VPC/NAT y ECR permanecen por indicación del usuario. FREE/ACTIVE confirmado; factura/créditos por proyecto no disponibles.

**Cierre 25/10/2026:** H2 validado y EKS destruido por petición del usuario. Evidencia y datos RDS conservados; PR #8–#11 abiertas, sin merge. Se mantienen los límites de una réplica y las intervenciones manuales documentadas. Trabajo detenido antes de H3.

## H3 — Entornos del cliente y CI/CD

**Situación confirmada, 26/10/2026:** sin acceso corporativo confirmado, se completa la alternativa autorizada de aplicación demo controlada local. Frog observa una URL aportada; el operador despliega y limpia. No se crea infraestructura AWS. [Arquitectura](docs/architecture/demo-environments.md), [guía](docs/guides/demo-environments.md) y [evidencia reproducible](docs/validation/h3-local-2026-10-26.md).

- [x] **H3-01** Hablar con los responsables del piloto y describir el flujo actual: disparador, SHA desplegado, estado, endpoint, autenticación, TTL, red y propietario de la limpieza. Confirmar si Frog dispara la pipeline o solo observa un despliegue existente.
- [x] **H3-02** Elegir el recorrido mínimo: consumir una URL aportada con SHA verificable, observar la pipeline existente o desencadenarla mediante su API. Documentar la alternativa si no hay acceso corporativo: aplicación de demostración controlada.
- [x] **H3-03** Definir datos y estados mínimos: identidad del entorno/intento, SHA inmutable esperado y desplegado verificable, preparación, disponibilidad, fallo, caducidad y endpoints permitidos. Aplicar la invariante de revisión: una rama no basta y un entorno que no corresponda al SHA no puede acreditar el cambio. Probar rama movida, SHA discordante y revisión no verificable.
- [x] **H3-04** Implementar la primera integración concreta. Elegir polling o callback según el sistema real; no exigir ambos desde el principio. Conservar secretos de despliegue en CI/CD y entregar al evaluador solo su acceso mínimo.
- [x] **H3-05** Validar identidad y autorización de callbacks si se usan; rechazar revisiones incorrectas, eventos repetidos/tardíos y destinos no permitidos. Definir acceso a endpoints privados sin exponerlos públicamente.
- [x] **H3-06** Probar readiness, timeout, caducidad y cleanup con propiedad explícita: Frog no destruye un entorno ajeno que solo está consumiendo. Reintentar tras éxito externo y fallo de persistencia sin crear despliegues duplicados.
- [x] **H3-07** Documentar el recorrido del piloto y la información que debe aportar otro cliente. Considerar una segunda integración real solo cuando haya demanda; entonces evaluar si justifica un Protocol compartido.

**Cierre, 26/10/2026:** Frog identifica la demo local accesible y lista con SHA esperado verificado; estados durables, rechazo de revisión discordante/no verificable, timeout, caducidad y recuperación sin duplicados comprobados. Limpieza del operador verificada por el harness. Evidencia de H3-01–07: [informe local](docs/validation/h3-local-2026-10-26.md), implementación `3f655ed`. H3-05 se acredita mediante allowlist y ausencia de callbacks, no mediante callbacks simulados. La caducidad se materializa al consultar; no hay supervisor periódico. Detenido antes de H4, sin ampliar H5 ni publicar alpha.

## H4 — Evaluaciones y evidencia

Progresión preferida: HTTP/API determinista → navegador/Playwright cuando haga falta UI → baseline/candidate → LLM judge calibrado → agente evaluador solo si aporta valor adicional. No obliga a añadir etapas sin utilidad para el caso real. Las evaluaciones comienzan informativas; su uso bloqueante requiere medir errores de clasificación.

**Ampliación acordada, 31/10/2026:** el caso conversacional requiere un agente
que utilice el front y sus componentes interactivos desde un navegador en
Kubernetes. [Diseño y políticas](docs/architecture/browser-evaluation.md): separar
disparador, disponibilidad del entorno y aprobación; evaluar el SHA desplegado;
conservar evidencias y permitir correcciones acotadas. El cierre histórico de H4
para la demo HTTP no acredita esta capacidad. La implementación y aceptación del
nuevo recorrido se siguen en LC-01–09 bajo H6. La primera [entrada manual desde
el front](docs/guides/change-evaluations.md), del 01/11, incorpora PR/SHA, criterios
inmutables, entorno listo, resultado funcional tipado e historial. El despliegue
y la corrección automática sobre la misma PR siguen pendientes; no se habilita
aprobación automática.

- [x] **H4-01** Elegir una suite pequeña de aceptación del piloto con métricas, datos permitidos y resultado esperado definidos antes de evaluar al agente.
- [x] **H4-02** Ejecutar un primer evaluador determinista como comando aislado: HTTP o navegador según el producto. Guardar suite/versiones, revisión, entorno, intento y resultado durable. No crear un framework de evaluadores.
- [x] **H4-03** Guardar evidencias útiles y redactadas: assertions, logs acotados y, cuando aporten valor, trazas/capturas. Definir límites de tamaño, acceso y retención.
- [x] **H4-04** Separar fallo funcional, fallo de infraestructura, timeout y resultado inconcluso; ningún resultado inconcluso puede convertirse silenciosamente en PASS.
- [x] **H4-05** Publicar resumen enlazado en dashboard y PR/tracker, actualizado de forma idempotente y ligado al HEAD evaluado. Invalidar la aprobación si cambia la revisión.
- [x] **H4-06** Incorporar baseline/candidate con datasets y configuración comparables; fijar umbrales de mejora/regresión, política de repeticiones y presupuestos antes de calcular el veredicto.
- [x] **H4-07** Añadir LLM judge o agente evaluador solo si el caso requiere juicio semántico: rúbrica, modelo/prompt versionados, calibración humana, variabilidad y coste registrados.
- [x] **H4-08** Definir si la evaluación informa, bloquea revisión o bloquea merge. Comenzar como informativa; antes de hacerla bloqueante, acordar y medir falsos positivos y falsos negativos sobre casos etiquetados, con revisión humana y umbrales aceptables. Mantener aprobación humana según la política acordada.
- [x] **H4-09** Demostrar un cambio que mejora el comportamiento y otro que regresa y es detectado. Publicar evidencia reproducible, incluyendo falsos positivos, falsos negativos y límites.

**Cierre, 26/10/2026:** [evaluación HTTP concreta de la demo](docs/architecture/demo-evaluation.md), implementación `45ef6ad`, [guía](docs/guides/demo-evaluation.md) y [evidencia reproducible](docs/validation/h4-local-2026-10-26.md). Baseline 2/4 → candidate 4/4 → regresión 1/4 con procesos y SHAs reales; comparación informativa. H4-05: dashboard local y publicación GitHub explícita reutilizando comentarios, acreditada con adaptador real/HTTP simulado; no se afirma una publicación externa ni se fabrica un tracker. H4-07 no requiere LLM judge para esta suite determinista. H4-08 conserva política informativa, sin aprobación/merge ni gate bloqueante. Cero falsos positivos/negativos solo en los tres fixtures etiquetados; no se extrapola al piloto corporativo.

## H5 — Producto OSS y publicación alpha

**Prioridad inmediata:** comenzar H5-02/03 junto al baseline y adelantar H5-05 frente a incorporar otro proveedor. Descubrir problemas de publicación ahora; cualquier reescritura del historial o separación de contenido privado se decide después del diagnóstico, con alcance explícito.

- [x] **H5-01** Público/promesa de la candidata definidos: equipos técnicos self-hosted, tareas/reviews y resultados durables, sin planificación ni merges automáticos. Primer arranque nuevo acreditado en Docker Desktop/Windows con contenedores Linux; otras combinaciones conservan la matriz y sus límites. [Quickstart](docs/guides/alpha-quickstart.md).
- [x] **H5-02** Propietario elige MIT, incorporada en LICENSE; avisos de dependencias/frontend/CLIs conservados y revisados en THIRD_PARTY_NOTICES.md. Runner Compose Codex-only; Claude opcional bajo términos propios. No se define una edición comercial ni se relicencian terceros. La revisión final del candidato/derechos sigue como gate de publicación, no como autorización implícita. [Evidencia H5](docs/validation/h5-local-2026-10-26.md).
- [x] **H5-03** Candidata limpia preparada según elección del propietario: 377 archivos de blobs seleccionados, manifest SHA-256, guías públicas curadas sin evidencias privadas; excluidos historial, configuración operativa, datos y Terraform. Hashes/enlaces relativos y escaneo acotado sin coincidencias; instalación de esa copia comprobada. No es certificación exhaustiva ni aprobación final de derechos/publicación. Historial privado intacto y visibilidad sin cambios. [Informe H5](docs/validation/h5-local-2026-10-26.md).
- [x] **H5-04** README actualizado con propuesta, diagrama, instalación Compose/UI/BD, demo H3/H4 y enlaces a matriz, guías y límites de candidata sin publicar.
- [x] **H5-05** [Quickstart Compose](docs/guides/alpha-quickstart.md) y copia limpia probados: build/arranque/login/UI empaquetada, SQLite/clave persistentes, edición sin `.env`/JSON y reinicio, CLI real del runner y tarea nativa sobre Git demo temporal con agente sintético, pruebas y replay sin duplicados. Sin Python/Node/BD/frontend manuales en el host del usuario; el harness sí usa herramientas de desarrollo. Acreditado Docker Desktop/Windows con contenedores Linux. No equivale al onboarding humano/modelo/PR real de H5-06. [Evidencia](docs/validation/h5-local-2026-10-26.md).
- [ ] **H5-06** Medir primer ticket → PR con alguien ajeno al desarrollo. Objetivo de onboarding: menos de 15 minutos una vez disponibles credenciales, CLI y requisitos; medir también preparación total y fricciones.
  - [x] **Comprobación humana de configuración del ZIP en local**, aceptada por el propietario el 27/10/2026, sin Docker ni Kubernetes. La comprobación de configuración queda completada por su confirmación; no se ha comunicado una medición ticket → PR ni tiempo de onboarding. [Registro y auditoría de activación](docs/validation/local-configuration-acceptance-2026-10-27.md).
  - [x] **Mejora detectada en el ensayo:** activación de revisiones SQL sin reiniciar el proceso/listener. Decisión del propietario: esperar al trabajo actual con web/API disponibles. Se pausa admisión, se preservan credenciales/specs actuales, se activa la revisión nueva tras drenar y se recupera la anterior si falla la composición. El arranque conserva el último activo y los borradores pendientes. [Implementación y pruebas](docs/validation/live-configuration-2026-10-27.md).
- [x] **H5-07** CONTRIBUTING, SECURITY y CODE_OF_CONDUCT incorporados: contribuciones MIT, checks, bugs sanitizados, moderación y soporte best-effort sin SLA. Establecer canal privado de seguridad sigue siendo gate antes de hacer público el repositorio.
- [ ] **H5-08** Candidata local `0.1.0-alpha.1`, CHANGELOG, script de checks, bases/CLIs/constraints fijados e instalación limpia comprobados. Pendiente publicar artefactos/imágenes tras revisión y autorización H5-11; no se promete reproducibilidad bit a bit de paquetes Debian. [Informe H5](docs/validation/h5-local-2026-10-26.md).
- [x] **H5-09** Distribución inicial por manifiestos existentes, sin Helm: PostgreSQL, bootstrap externo por Secrets y ConfigMap read-only como origen de importación. Pod recreation/clave equivocada y recuperación probados en kind local. Terraform no es requisito del quickstart; no se crea infraestructura AWS.
- [x] **H5-10** [Captura y borrador de anuncio](docs/validation/h5-launch-draft-2026-10-26.md) preparados e inspeccionados; instalación sintética sin secretos y límites explícitos. No publicado, sin atribuir onboarding humano, planificación ni merges automáticos.
- [ ] **H5-11** Publicar la alpha cuando licencia, revisión de contenido, instalación y evidencia del alcance estén cerradas; recoger feedback en issues con prioridades. No exige completar H2/H4/H7.

### Configuración persistente desde la UI — acuerdo del 25/10/2026

**Resultado acordado:** el usuario configura proveedores de agentes/modelos, trackers, forges, repositorios, endpoints, API keys, tokens y ajustes funcionales mediante el formulario de Frog. La configuración editable se guarda en la BD del control plane; las credenciales se cifran antes de persistirlas. SQLite cubre el uso local y PostgreSQL el despliegue Kubernetes, aprovechando los motores ya soportados. No se añade soporte para otros motores sin una necesidad real.

**Separación de responsabilidades:** la BD guarda la configuración del producto. El arranque conserva fuera de ella la ubicación/conexión de la BD, su autenticación cuando corresponda, la clave de cifrado y los parámetros necesarios para iniciar el servicio. En local, Frog crea SQLite automáticamente y genera una clave persistente en un archivo protegido del directorio de datos; no requiere un `.env` del usuario. En Kubernetes, la conexión y la clave se suministran mediante Secrets del despliegue; los parámetros no sensibles de arranque pueden seguir en ConfigMap. La clave de cifrado no se guarda junto a las credenciales en la BD y debe conservarse al reiniciar, actualizar o restaurar la instalación.

**Implementado el 26/10:** el modo administrado sustituye la escritura de `config.json`/`.env` por BD y la UI funciona con ConfigMap de solo lectura. Las instalaciones anteriores mantienen legacy hasta una importación explícita. Los Secrets de runners existentes siguen siendo referencias administradas por el despliegue: no se copian indiscriminadamente a la BD ni se modifica el RBAC para leerlos. El control plane conserva la propiedad de la configuración y los runners reciben únicamente las credenciales necesarias para su ejecución, sin acceso a la BD ni a su clave de cifrado.

- [x] **H5-12** Inventariar los campos actuales y clasificar configuración editable, secretos y parámetros de arranque. Documentar la resolución de valores y la migración: la BD será la fuente de verdad de los campos administrados desde la UI, sin superposición silenciosa de valores antiguos de `config.json` o `.env`. Mantener la configuración de arranque fuera de ese circuito. Reutilizar validaciones y fronteras existentes; este acuerdo no aprueba nuevos Protocols ni un framework genérico de configuración.
- [x] **H5-13** Persistir la configuración editable y las credenciales cifradas en SQLite/PostgreSQL e integrar lectura y escritura con el asistente y los consumidores actuales. Guardar cambios de forma transaccional y validar antes de activarlos. La UI/API debe mostrar el estado de una credencial sin devolver su valor; conservarla al editar otros campos salvo sustitución o eliminación explícita.
- [x] **H5-14** Implementar el arranque local automático y su distribución Docker: creación de SQLite, generación única de la clave y almacenamiento persistente con permisos adecuados. Configurar PostgreSQL y clave mediante Secrets en Kubernetes y adaptar el asistente para guardar en BD sin escribir en el ConfigMap. Documentar copia de seguridad y restauración de datos y clave; ante clave ausente o incorrecta en una instalación existente, fallar con un error claro sin regenerarla y perder acceso a los secretos.
- [x] **H5-15** Ofrecer una importación explícita y repetible de la configuración existente de `config.json`/`.env`, validando y cifrando las credenciales antes de persistirlas, sin mostrarlas en respuestas ni logs. No borrar los archivos de origen automáticamente ni volver a importar valores antiguos sobre cambios hechos desde la UI. Documentar cómo retirar los secretos de los archivos tras verificar la migración.
- [x] **H5-16** Proteger la administración de configuración con autenticación y autorización mínimas antes de exponerla fuera de local, sin esperar al SSO/RBAC empresarial de H7. Definir qué cambios se aplican a nuevas ejecuciones y cuáles requieren reinicio, comunicarlo en la UI y preservar los contratos de las ejecuciones ya admitidas. Mantener referencias a Secrets administrados externamente y el aislamiento de credenciales de runners; las integraciones avanzadas con gestores de secretos siguen en H7-04.
- [x] **H5-17** Validar instalación limpia sin `.env`, edición desde UI, reinicios y persistencia, importación repetida sin sobrescrituras, errores de validación sin cambios parciales, acceso administrativo y ausencia de secretos en respuestas/logs. Probar ambos motores y el recorrido Kubernetes con ConfigMap de solo lectura, además de restauración con la clave original y fallo con clave ausente/incorrecta. Actualizar las guías local/Kubernetes y cerrar H5-05 con evidencia del recorrido realmente probado.

Evidencia de H5-12–17: [configuración persistente y pruebas locales](docs/validation/h5-local-2026-10-26.md), SQLite/Compose y PostgreSQL/kind con ConfigMap read-only. Sin Protocol nuevo ni cambios AWS.

**Cierre:** una persona externa puede instalar, configurar desde la UI sin gestionar un `.env`, entender límites y reproducir el recorrido anunciado con una versión identificable. H5-12–17 deben aportar evidencia antes de anunciar esta experiencia en la alpha.

## H6 — Piloto interno y ciclo de mejora

Pregunta de producto: **¿mejora Frog suficientemente el proceso real como para que una empresa quiera operarlo?** La aceptación técnica es necesaria; el piloto debe medir también utilidad, carga operativa y coste.

**Laboratorio propio autorizado, 30/10/2026:** usar el EKS existente `frog-dev`,
perfil `frog-dev`, región `eu-west-1`, con una aplicación privada independiente
`SergioReyesM24/frog-orders-lab`. Recorrido: análisis y corrección con agente real →
PR en borrador → imagen por SHA/digest → baseline/candidate → aceptación HTTP
informativa y detección de regresión controlada. [Guía](docs/guides/orders-laboratory.md)
y [decisión de alcance](docs/architecture/orders-laboratory.md). Este laboratorio
extiende H3/H4 a EKS; no cierra por sí solo el piloto empresarial H6 ni incorpora
auto-merge, evaluación genérica o SSO. La skill de infraestructura conserva su
responsabilidad separada de crear/destruir el clúster.

**Aceptación del laboratorio, 31/10/2026:** [recorrido real completado](docs/validation/orders-laboratory-2026-10-31.md):
PR #1 mediante runner Docker y PR #2 mediante Job EKS con Codex/Azure; imágenes
por commit/digest, baseline 7/9 → candidato 9/9 → regresión controlada 4/9,
informes y comentarios informativos idempotentes. Se recuperaron configuración e
historial SQL tras recrear EKS. Los disparadores de despliegue/evaluación siguen
siendo comandos explícitos; H6 empresarial permanece abierto.

**Siguiente laboratorio solicitado, 31/10/2026:** crear la propia aplicación
mediante Frog en Kubernetes: chat conversacional con componentes visuales
pulsables, modelo Azure si se configura y token de prueba enviado automáticamente
por el front al backend. Después, crear un ticket de cambio de negocio, obtener
su PR mediante Frog, desplegarla y evaluarla mediante un agente con navegador
dentro de Kubernetes. [Plan LC-01–09](docs/guides/conversational-laboratory.md),
pendiente de implementación/aceptación. Incorporar después el bucle acotado sobre
la misma PR; propuesta inicial: tres ciclos totales, contando el inicial. Mantener
criterios fijos, límites durables y fallos de infraestructura separados. La
aprobación dependerá de la política del cliente; el primer ensayo conserva
revisión humana. SSO/API Gateway corporativos y auto-merge quedan fuera. Esta
prioridad amplía el laboratorio propio sin declarar cerrado H6 empresarial.

**Avance real, 31/10/2026:** [laboratorio conversacional ejecutado](docs/validation/conversational-laboratory-2026-10-31.md):
Frog generó la aplicación en EKS y produjo las correcciones del ticket; otro Job
con Codex/Azure y Chromium evaluó el front, el token automático, los componentes
y la regla de negocio. Commit final `e72d6ccb4a50e7ab5a732ab83a88fcc97a96f22e`,
21 unittest PASS en Linux/Windows e informe favorable para CHAT-01–08 y HUMAN-01/02,
con intentos incompletos y límites conservados. LC-01–07 cuentan con este recorrido;
**LC-08 y parte de LC-09 siguen abiertos**: coordinación del operador, sin
disparadores, contador de ciclos o recovery automáticos de evaluación dentro de
Frog. No habilita aprobación automática ni cierra el piloto empresarial.

- [ ] **H6-01** Acordar repositorios autorizados, alcance de cambios, red, datos permitidos, responsables y aprobación humana. No inferir acceso corporativo por disponer de un adaptador.
- [ ] **H6-02** Medir baseline y objetivos sobre tickets comparables: tiempo ticket → PR aceptable, porcentaje de PRs aceptadas sin intervención correctiva, número y tiempo de interacciones humanas, tiempo de review, coste por PR aceptada, tasa de errores y regresiones detectadas/escapadas. Definir qué cuenta como aceptación e intervención, denominadores y tamaño del lote; incluir fallos y reintentos en los costes. Separar aprobación humana obligatoria de correcciones al trabajo del agente.
- [ ] **H6-03** Ejecutar un lote pequeño de tickets reales con revisión humana; registrar fallos, cancelaciones y casos no soportados, además de éxitos.
- [ ] **H6-04** Activar H3/H4 cuando el entorno esté disponible y comparar resultados con las pruebas actuales de la empresa. Si no lo está, medir primero ejecución/review y mantener evaluación como pendiente.
- [ ] **H6-05** Validar la cadena observabilidad → incidente/ticket → corrección → evaluación con un caso real antes de automatizar creación masiva de tickets o merges.
- [ ] **H6-06** Revisar resultados y decidir siguiente inversión: otro proveedor, otro stack, fiabilidad, evaluaciones o gobernanza. Documentar condiciones para ampliar o detener el piloto.

**Cierre:** utilidad y costes observados, aceptación del responsable y prioridades basadas en uso real.

### Evaluación integrada — acuerdo del 03/11/2026

Prioridad de implementación, conservando H6 y LC-08/09 abiertos hasta su aceptación:

- [ ] **EV-01 — Tarea, PR y criterios unidos.** Guardar el objetivo y criterios originales antes de ejecutar, conservarlos en retries y mostrar desde la tarea su PR y evaluación. Primera entrada: tareas nativas; Jira/Linear se incorporarán con sus metadatos reales, sin inferir criterios desde el código del implementador.
- [ ] **EV-02 — Evaluación automática configurable por repositorio.** Modo manual por defecto y opción de solicitar evaluación al publicar una PR de Frog. Esperar al SHA desplegado sin intervención; recuperación e idempotencia. Comenzar con el entorno fijo existente. Evaluación automática no implica aprobación ni merge.
  Avance 03/11: EV-01/02 implementados para tareas nativas y aceptados con GitHub, Codex/Azure, navegador y Compose/Docker reales: PR #9, evaluación automática PASS, criterios originales, recuperación de la misma admisión/plazo tras restart y replays sin otro agente. [Aceptación y límites](docs/validation/automatic-evaluation-2026-11-03.md). La extensión EKS permanece sin acreditar con este código porque el clúster está retirado; EV-01/02 no se marcan cerrados para todos los runtimes. La preparación anterior a la admisión reintenta fallos de forge; su deadline y diagnóstico durable se completarán con EV-06.

- [ ] **EV-03 — Despliegues efímeros por PR.** Configuración por repositorio desde un formulario: disparador, URL fija, vinculación manual autorizada o notificación autenticada del CI con PR, SHA y URL. Validar destinos permitidos, caducidad, identidad de imagen y cambios de revisión. El CI conserva el despliegue; no exigir que cada cliente modifique Frog ni crear un framework genérico. El endpoint `/deployment` es una restricción de la primera integración, no un requisito universal definitivo.
  Avance 04/11: formulario por repositorio, credencial exclusiva del CI, plantillas de URL, recibos durables con PR/SHA/digest/caducidad, espera recuperable y sustitución de despliegues implementados. Aceptación real en Compose/Docker con tarea nativa → PR #10 → espera del CI → URL `/pr/10` sin `/deployment` → otro agente con Chromium → PASS. Reinicio sin duplicados y sustitución con informe histórico sin vigencia comprobados. [Aceptación y límites](docs/validation/ci-deployments-2026-11-04.md). El CI declara la identidad de la imagen; no hay verificación independiente de su contenido. Quedan pendientes la aceptación EKS, los eventos de actualizaciones externas de PR y una vinculación manual de recibos independiente del modo de URL fija; el hito global permanece abierto.
- [ ] **EV-04 — Evidencia visual durable.** Capturas/trazas con acceso, límites, redacción y retención, además del informe y logs actuales.
  Avance 04/11: primera entrega de PNG por criterio, helper con máscaras, importación idempotente por el canal del runner, almacenamiento SQL acotado, galería autenticada, ampliación/descarga y caducidad implementados. Docker real: PASS de dos criterios con cuatro capturas y control negativo FAIL con cuatro capturas; imágenes conservadas tras cleanup/reinicio. Windows local: navegador bloqueado por el sandbox de solo lectura, informe INCONCLUSIVE conservado sin imágenes. [Aceptación y límites](docs/validation/visual-evidence-2026-11-04.md). Permanecen pendientes trazas ZIP/HAR, almacenamiento de objetos y aceptación de PostgreSQL/EKS; el hito completo sigue abierto.
- [ ] **EV-05 — Bucle correctivo (LC-08).** Misma PR y criterios, tres ciclos totales (inicial y dos correcciones), redespliegue y reevaluación, presupuestos separados para infraestructura y agente.
- [ ] **EV-06 — Aceptación completa (LC-09).** Éxito, incumplimiento, agotamiento, cancelación, reinicio y HEAD obsoleto sin duplicados ni pérdida de evidencia. SSO/API Gateway empresarial y aprobación automática requieren aceptación específica posterior.

La creación de tareas nativas en Kubernetes quedó acreditada el 02/11 ([informe](docs/validation/native-tasks-kubernetes-2026-11-02.md)). EKS se retiró después por petición del propietario. Implementar sin mantenerlo activo y declarar por separado cualquier aceptación EKS pendiente.

## H7 — Backlog de gobernanza y escala, DIFERIDO

Cada grupo requiere demanda y alcance propios; no es requisito para la primera alpha.

- [ ] **H7-01** Definir reparto OSS/comercial sin retirar las capacidades necesarias para completar el caso de uso OSS; decidir licencia comercial y mecanismo de activación solo si se vende esa edición.
- [ ] **H7-02** Identidad empresarial: OIDC/SAML/SSO y después SCIM si hace falta; organizaciones, equipos, RBAC y permisos por repositorio.
- [ ] **H7-03** Aprobaciones y políticas organizativas, auditoría verificable, retención y exportaciones requeridas por clientes.
- [ ] **H7-04** Integraciones necesarias de gestores de secretos, políticas de red y ejecución dentro de la VPC/cluster del cliente. Mantener separadas credenciales de despliegue, Git, evaluación y control plane.
- [ ] **H7-05** Presupuestos, cuotas, costes/uso por organización y observabilidad operativa; evaluar facturación únicamente con modelo comercial definido.
- [ ] **H7-06** Múltiples réplicas con claims, leases y fencing antes de activarlas; HA y recuperación ensayadas. Evaluar multi-cluster/región y autoscaling por demanda medida.
- [ ] **H7-07** Evaluar transporte general de eventos HTTP con ACK, replay/backpressure, límites de logs y object storage cuando los volúmenes lo justifiquen. Los checkpoints con ACK ya existen; no confundir ambos trabajos.
- [ ] **H7-08** Gobernanza avanzada de evaluaciones: datasets, trazabilidad, permisos, comparabilidad histórica y aprobación de rúbricas/modelos.
- [ ] **H7-09** Definir soporte/SLA, mantenimiento y requisitos de cumplimiento que realmente se puedan ofrecer y demostrar.

## H8 — Tareas nativas y API de producto

**Objetivo confirmado:** una aplicación cliente envía trabajo directamente a Frog. Frog conserva la tarea, crea su ejecución y utiliza los agentes, workflows, pruebas, runtimes y efectos configurados existentes. Jira y Linear siguen siendo entradas opcionales; la tarea nativa no necesita un ticket espejo ni credenciales de tracker. El repositorio y la publicación en una forge conservan su configuración propia.

**Primer alcance:** crear tareas y lanzar ejecuciones con agentes ya configurados, consultar progreso/resultados y operar cancelación/reintento. No incluye crear definiciones de agentes por API, un tablero completo de ticketing, organizaciones/RBAC empresarial ni auto-merge. La visualización reutilizará el dashboard cuando corresponda; esas ampliaciones tendrán alcance posterior.

**Punto de partida:** existen `WorkItem`, `RunStore`, el motor de workflows y las APIs de ejecuciones/conversaciones/acciones de repositorio. No equivalen a una API general de tareas nativas: `WorkItemInput.source` y `from_work_item` en `app/runtime/agent_runner.py` todavía restringen tareas a Jira/Linear. Hay que revisar también composición, routing, reporting y enlaces del dashboard. Es una capacidad nueva del dominio, no un tracker ficticio ni una ampliación limitada a añadir un endpoint. No se aprueban modelos, tablas ni Protocols nuevos por adelantado; se prefieren las fronteras documentadas.

- [x] **H8-01** Definir el contrato mínimo y ejemplos de la API. Evidencia: [contrato y decisiones de tareas nativas](docs/architecture/native-tasks-api.md), 23/10/2026. Elegido un POST de creación y admisión del primer intento, respuesta 202, clave idempotente, repositorio/workflow autorizados y Docker inicial; comparación con creación/lanzamiento separados documentada. Rutas candidatas para implementar, sin anunciar aún una API operativa.
- [x] **H8-02** Diseñar la identidad y persistencia de la tarea nativa reutilizando las entidades existentes cuando encajen. Separar tarea de intento de ejecución, revisar los supuestos Jira/Linear y mantener el reporting nativo en el control plane. Documentar los cambios necesarios y conservar las regresiones de ambos trackers; no inventar un cliente de tracker universal ni un ticket externo oculto. Evidencia: admisión atómica e idempotente en `RunStore`, origen `native_api` en el spec y supervisión Docker de ejecuciones ya admitidas; 82 pruebas dirigidas PASS sin advertencias (23/10/2026). El reporting nativo queda durable sin publicar a trackers; HTTP y dispatcher siguen en H8-03.
- [x] **H8-03** Implementar creación y admisión durables, con clave de idempotencia y despacho por el lifecycle existente. Repetir una solicitud tras timeout o tras éxito externo/fallo de confirmación local no crea otra tarea, ejecución ni runtime. Persistir antes de lanzar; conservar límites de concurrencia y la restricción actual de una réplica. Evidencia: `NativeTasks`, POST/GET autenticados y worker único registrado en el lifespan, sin requerir Jira/Linear. 80 pruebas web/composición y 9 del servicio PASS; mypy global y Ruff de los archivos nuevos/modificados PASS (23/10/2026). H8-05 conserva la revisión de acceso y H8-06 la acreditación E2E.
- [x] **H8-04** Exponer consulta de tarea/ejecuciones, progreso, resultado, cancelación y reintento explícito mediante operaciones existentes cuando su semántica coincida. Distinguir reenvío idempotente de una petición y un nuevo intento solicitado; conservar historial y mostrar origen nativo en el dashboard, sin fabricar URLs de Jira/Linear. Evidencia: consulta autenticada con intentos y reportes validados, cancelación de cola/ejecución y retry atómico con nueva clave; las repeticiones devuelven el intento original aunque existan posteriores. Se cubren carreras cancelación/lanzamiento y limpieza por identidad tras reinicio. Origen nativo visible en el detalle, omitido de listas heredadas sin autenticación. 107 pruebas de persistencia/runtime/servicio y 88 web/registro PASS (23/10/2026).
- [x] **H8-05** Definir e implementar la autenticación mínima para un cliente API y su autorización sobre repositorios/workflows configurados antes de exponerla fuera del entorno local. Mantener credenciales de modelos, Git, forges y runtime en el servidor/configuración existente; no recibirlas como parte de cada tarea ni entregar capacidades internas al cliente. La gobernanza empresarial sigue en H7. Evidencia: bearer de cliente separado, allowlists de repositorio/ruta nativa y protección de detalle/logs/cancelación/conversaciones heredados. El bootstrap remoto también rechaza reenviar el token nativo para cualquier origen. 36 pruebas y 10 subtests PASS en la revisión de acceso (23/10/2026); sin Protocol nuevo.
- [x] **H8-06** Probar el recorrido sin configurar Jira/Linear: endpoint → tarea durable → ejecución de agente → pruebas → resultado y PR cuando el workflow la requiera. Comenzar por un runtime y CLI ya acreditados en la matriz; identificar las combinaciones realmente probadas. Cubrir payload inválido, autorización, peticiones repetidas, cancelación, fallo de lanzamiento y reinicio con tarea pendiente o activa; comprobar recuperación sin duplicados y regresiones de las entradas externas. Avance 23/10/2026: [recorrido local validado](docs/validation/native-api-local-2026-10-23.md), HTTP y Docker reales con agente sintético; 71 pruebas finales dirigidas PASS. Cierre: [golden nativo real](docs/validation/native-api-real-codex-2026-10-23.md), Codex CLI 0.162.1 + Azure gpt-6-luna + Docker, 81 tests PASS y PR #5 real en Prueba-codex; restart con el mismo contenedor, replay sin duplicados y aceptación independiente de 81 tests PASS. Autorizado y completado el 23/10/2026.
- [x] **H8-07** Documentar un quickstart con ejemplos HTTP y consumo de estado/resultados, sin credenciales ni servicios de Jira/Linear. Actualizar la matriz de soporte y el alcance anunciado por la alpha; separar esta API operativa de las futuras funciones de ticketing y gestión de agentes. Evidencia: [quickstart HTTP](docs/guides/native-tasks-api.md), `config.native-api.example.json` validado por el servicio y matriz actualizada (23/10/2026). Se publica el alcance alpha y se deja explícito el golden de proveedor pendiente en H8-06.

**Cierre:** un cliente crea y ejecuta una tarea mediante la API propia con agentes configurados, sin instalar/configurar Jira o Linear, y obtiene estado y resultado durables; idempotencia, recuperación y acceso mínimo están comprobados para el alcance publicado. H8 no exige completar polyglot, EKS ni un sistema de ticketing completo.

## Decisiones abiertas

| ID | Decisión | Alternativas y propuesta inicial | Bloquea |
|---|---|---|---|
| D01 | Capacidad y presupuesto | Horas semanales, personas y tope de gasto por acordar; no inventar fechas. | Estimación |
| D02 — RESUELTA | Primer stack fuera de la imagen común | Node/TypeScript + Go, confirmados por el usuario el 25/10/2026; Go sin añadirlo al runner común. [Piloto](docs/architecture/polyglot-pilot.md). | H1-05/06 cerrados; imagen derivada por proyecto aceptada |
| D03 — RESUELTA PARA H3 | Primer entorno evaluable | Demo controlada local con endpoint loopback `/deployment`, SHA de checkout limpio/detached y polling concreto. Integración corporativa sin acceso confirmado. [Evidencia H3](docs/validation/h3-local-2026-10-26.md), 26/10/2026. | H3 cerrado; H4 pendiente |
| D04 — RESUELTA PARA LA DEMO | Primera evaluación | HTTP determinista de suma de enteros; suite/versiones, presupuesto y umbral fijados antes del ensayo. [H4](docs/validation/h4-local-2026-10-26.md). | H4 cerrado para demo local |
| D05 — MIT ELEGIDA | Licencia y oferta | Usuario elige MIT para el core y copia limpia pública conservando historial privado, 26/10/2026. Revisar contribuciones/dependencias y candidato antes de publicar; alcance comercial futuro sin decidir. | Preparación/publicación H5 |
| D06 | Próxima integración real | Aplazada por el usuario el 25/10/2026: no existe necesidad real ahora. GitLab no es requisito de alpha; se retoma al existir demanda. | H1-02/03 diferidos |
| D07 — INFORMATIVA PARA H4 | Gobierno de cambios | Evaluación demo informativa, sin aprobación automática ni gate de merge. Política bloqueante y auto-merge requieren necesidad, corpus representativo y decisión posterior. | Piloto/gobernanza futura |
| D08 — RESUELTA PARA EL ENSAYO EKS | Cuenta y alcance AWS | Frog-dev en eu-west-1, recursos autorizados manteniendo FREE y sin pasar a Paid. H2 cerrado; EKS/nodos destruidos a petición del usuario, RDS/VPC/NAT/ECR conservados. Costes y límites publicados en H2-06. | Sin bloqueo de H2; futuras altas requieren reanudación |
| D09 — RESUELTA PARA EL PILOTO | Workspace exacto entre runtimes | Imagen por proyecto aceptada: edición y tests en el mismo checkout/runtime, sin transferencia. Snapshot portable diferido hasta un consumidor separado; [decisión y alternativas](docs/architecture/polyglot-workspace-decision.md). | H1-07 cerrado; reabrir antes de validación separada |
| D10 | Límite comprobable core/composición | Clasificar módulos por responsabilidad y automatizar imports prohibidos en H1-12; permitir proveedores solo en adaptadores y composición/fábricas identificadas. No excluir todo `runtime` por contener selección de backends. | Cierre de frontera H1 |

## Orden de continuación confirmado

**Actualización del 25/10:** seguir el orden del roadmap, retomado por instrucción del usuario en H1-01. H8 ya está completado y no cambia esta secuencia. La auditoría previa de H5 es preparatoria; no se hará público el repositorio ni se reescribirá su historial por continuar este plan.

**Instrucción posterior del 25/10:** terminar H2, guardar sus resultados con commit/push y parar antes de H3. El usuario añadió destruir EKS y sus nodos al acabar, conservando RDS y el resto; la retirada está comprobada. La aplicación demo queda elegida para H3 cuando el usuario reanude. **Reanudación del 26/10:** H3 completado con demo local; commit/push y parada antes de H4. No se autoriza recrear EKS ni añadir recursos AWS facturables; cuenta FREE, H5 y publicación alpha fuera de alcance.

1. **H1-01, cerrado:** inventario de capacidades, Protocols, consumidores y publicación de PR.
2. **H1-02, diferido:** el usuario confirma el 25/10 que no existe necesidad real de otro proveedor.
3. **H1-03, diferido:** se retoma junto con H1-02 cuando exista una ampliación real; continuar ahora con H1-04.
4. **H1-04 y H1-12, en su posición dentro de H1:** regresiones/guía de adaptadores y prueba arquitectónica de imports, preservando composición legítima.
5. **H1-05 a H1-11:** stack adicional, comparación de diseños, decisión D09, implementación y validaciones polyglot. Resolver las decisiones de arquitectura antes de codificar sus alternativas.
6. **H2 y siguientes:** continuar por sus hitos y dependencias. Cuenta/presupuesto EKS, CI/CD corporativo y demás decisiones pendientes requieren datos reales; no se presuponen accesos ni se crean integraciones hipotéticas.
7. **H5 cuando corresponda:** retomar producto/publicación/quickstart. El diagnóstico ya realizado se conserva; licencia y tratamiento del historial no son una autorización de publicación.

Revisión del 22/10/2026: incorporado el segundo texto de feedback; se mantienen los IDs anteriores y se añade H1-12. El test arquitectónico, el snapshot portable y el quickstart siguen pendientes de implementación.

Las decisiones abiertas no autorizan implementar la alternativa más general. Cuando una afecte arquitectura, acordarla antes de cambiar código.

Continuación del 26/10/2026: el usuario reanuda desde H4 y autoriza seguir el roadmap autónomamente. H4 cerrado para la demo local. H5 se prepara con licencia MIT y copia limpia elegidas por el propietario; el historial privado se conserva. No se autoriza por ello publicar la alpha sin revisar el candidato concreto, recrear EKS ni ampliar recursos AWS.

Avance técnico H5 del 26/10: configuración UI/BD y migración, Compose/PostgreSQL/kind, documentación, licencia y candidata limpia preparados y comprobados. Suite final: 1068 PASS, 51 omisiones, 230 subtests PASS. H5-06 requiere una persona externa; H5-08/11 conservan publicación pendiente de revisión/autorización, destino y canal privado de seguridad. H5 no se declara cerrado en conjunto ni se inicia H6 sin su alcance/participantes reales.
