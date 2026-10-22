# Golden E2E Docker — Codex como orquestador — 2026-10-22

## Resultado y objetivo

**PASS del escenario golden.** Codex planificó y liberó cuatro tickets reales, Frog ejecutó agentes y reviews en Docker, y Codex verificó y fusionó las cuatro PRs. Se probaron continuaciones reales y recuperación con el control plane detenido. Los fallos y reintentos históricos están incluidos; no se presentan como ejecuciones exitosas.

La limpieza PASS se refiere a los recursos creados por este escenario. La instalación ya contenía dos ejecuciones RUNNING antiguas en otra base de datos y cuatro contenedores Frog detenidos. Se conservan y documentan en las limitaciones; no se afirma que toda la instalación heredada esté limpia.

Evidencia estructurada completa, sin payloads de checkpoint ni credenciales: [golden-e2e-docker-codex-orchestrator-2026-10-22.json](golden-e2e-docker-codex-orchestrator-2026-10-22.json). El control plane sigue activo en el puerto 8080 para consultar las conversaciones y el historial. Los logs y la base durable permanecen en `docs_local/golden_e2e/` (ignorados por Git). Timestamps en UTC; Madrid era UTC+02:00.

## Versiones y configuración utilizada

- Frog inicial: `ebbd037a9e6c2c459f3f8aaf0719634cca905f80`, checkout limpio de `main`, coincidente con `origin/main` al inspeccionarlo.
- Frog final ejecutado y validado: `da7e2e85d3a90525e32c3ae3feb03788a2983091`. El commit que añade este informe puede consultarse con `git log -1 -- docs/validation/golden-e2e-docker-codex-orchestrator-2026-10-22.md`; no altera el código validado.
- Baseline `Prueba-codex/main`: `20c61faf3c80d6b18abcf2c8db5aa2a75a106f15`. Solo README, `.gitignore`, requisitos pytest y configuración de tests; sin funcionalidades anticipadas.
- HEAD funcional final de `Prueba-codex/main`: `9888fa87e2606f96e8f43b4121425d2555e1d161`.
- Linear: [Prueba codex](https://linear.app/sergioreyesmartin/project/prueba-codex-2aa7c869236e), proyecto `ebf81bcf-3b1b-4316-9f27-1a576f4d1558`, equipo SER `bebb8e00-8fe1-4179-acca-ba9ee6697237`.
- Repository key: `Prueba-codex`; Git HTTPS `https://github.com/SergioReyesM24/Prueba-codex`; base `main`; forge GitHub para publicación y polling de reviews.
- Binding Linear único y exacto `(team_id, project_id) → Prueba-codex`; poller filtrado al mismo proyecto. Se retiró del ensayo el fallback general que apuntaba a Frog.
- Señal de liberación: etiqueta existente `agent-ready`; lifecycle `agent-processing`, `agent-done`, `agent-failed`. Backlog sin ready hasta liberación externa; estado Done confirmado tras merge.
- Runtime de tareas y reviews: Docker, imagen `frog-agent-runner:golden-20261022`. Imagen final `sha256:87b4ea676773c944236ced1572934e7213b2c6de4a8707422cf0e30efe509457`; imágenes anteriores y sus cambios quedan registrados en los logs de build.
- Codex CLI `0.162.1`, Azure, deployment existente `gpt-6-luna`; mismo proveedor y versión durante las continuaciones.
- Control plane local único: `python -m app run --config config.json`, `ORCHESTRATOR_HOST=0.0.0.0`, puerto 8080, bootstrap `http://host.docker.internal:8080`.
- Persistencia SQLite durable de este ensayo: `docs_local/golden_e2e/orchestrator.db`; se reutilizó intacta en todos los reinicios. Checkpoints de 16 MiB, retención de dos anteriores y versión esperada `0.162.1`.
- Test command canónico: `["python", "-m", "pytest"]`; implementadores y aceptación adicional también ejecutaron pytest real.
- Credenciales por nombre: `LINEAR_API_KEY`, `GITHUB_TOKEN`, `AZURE_OPENAI_API_KEY`, `GIT_READ_USERNAME`, `GIT_READ_TOKEN`. Por instrucción expresa del usuario, `GIT_READ_TOKEN` reutiliza el valor de `GITHUB_TOKEN`: no es una credencial independiente de solo lectura y no acredita mínimo privilegio. No se alteró la validación de Frog ni se incluyeron valores en specs o informes.

Arquitectura utilizada: Codex decide dependencias, liberaciones, continuaciones y merges; Linear mantiene planificación; Frog mantiene ejecución y efectos durables; Docker aísla cada turno; GitHub conserva código y PRs. No se añadió scheduling de dependencias, auto-merge permanente, compatibilidad legacy, Protocol ni hardcodes del repositorio en Frog.

## Backlog y merges

Workload: Expense Ledger, biblioteca Python y CLI para persistencia JSON, importación CSV transaccional y resúmenes exactos con Decimal. Dependencias: SER-17 → SER-18 y SER-19; SER-17/SER-18/SER-19 → SER-20. Se eligió ejecución secuencial para evitar conflictos en README y exportaciones.

| Ticket | Función | PR | HEAD revisado | Merge en main |
|---|---|---|---|---|
| [SER-17](https://linear.app/sergioreyesmartin/issue/SER-17/expense-ledger-validated-entries-and-deterministic-json-persistence) | Expense Ledger: validated entries and deterministic JSON persistence | [#1](https://github.com/SergioReyesM24/Prueba-codex/pull/1) | `0c887faedf8f6a6934777fa4c29413b9fbd6acd6` | `9bf86000446abba0bcc97af136398d76f76d607c` |
| [SER-18](https://linear.app/sergioreyesmartin/issue/SER-18/expense-ledger-atomic-csv-import-with-duplicate-protection) | Expense Ledger: atomic CSV import with duplicate protection | [#2](https://github.com/SergioReyesM24/Prueba-codex/pull/2) | `4b81c1f097fe6cc61c33febd2b4b0023c2ee8abd` | `cafba8224aedd83e89320e86f7f2428f9adf02f6` |
| [SER-19](https://linear.app/sergioreyesmartin/issue/SER-19/expense-ledger-exact-monthly-and-category-summaries) | Expense Ledger: exact monthly and category summaries | [#3](https://github.com/SergioReyesM24/Prueba-codex/pull/3) | `ca2fe8d09e105058412c55ed0bd4e5754bf15c0d` | `d620078a239221487fe5e86b42bffae993aa658c` |
| [SER-20](https://linear.app/sergioreyesmartin/issue/SER-20/expense-ledger-cli-for-import-listing-and-summaries) | Expense Ledger: CLI for import, listing and summaries | [#4](https://github.com/SergioReyesM24/Prueba-codex/pull/4) | `9f88c71d7ae710648765fe2c5d92ce0e03801cc8` | `9888fa87e2606f96e8f43b4121425d2555e1d161` |

## Ejecuciones y continuidad Git

Todos los specs comprobados usan `schema_version=2`, el repository key/URL anteriores, base `main`, y las APIs modernas por `execution_id`. El JSON adjunto contiene specs, WorkItems, IDs completos, timestamps y ramas.

| Ticket / turno | execution_id | Runtime Docker (prefijo) | Inicio Git | Commit resultante | Estado / validación |
|---|---|---|---|---|---|
| SER-17 / intento 1 | `eee7ef5e-1a8b-49ce-a895-2b84d2b9e5ce` | `4aea84889521` | `20c61faf3c80` | `d430a1f89bde` | FAILED / FAILED |
| SER-17 / intento 2 | `fe027b08-a276-4d5b-ba9e-f5946fa5213c` | `9571e80efcbc` | `d430a1f89bde` | `d430a1f89bde` | SUCCESS / PASS |
| SER-17 / continuación | `b8c0dddd-3400-413e-942d-57ac03cd9ab2` | `df7dd87ff6c7` | `d430a1f89bde` | `dc69d46d39ce` | SUCCESS / PASS |
| SER-17 / continuación | `e0481dbf-7c12-49b8-b973-2bc08d80fcdf` | `1b9d9d5bdc57` | `dc69d46d39ce` | `0528f5b3378f` | SUCCESS / PASS |
| SER-17 / continuación | `442f225a-1523-4d4f-b847-5adef320858c` | `d3daed986665` | `0528f5b3378f` | `0c887faedf8f` | SUCCESS / PASS |
| SER-18 / intento 1 | `3f9ec7be-f79d-4efc-8352-63de618364cf` | `45298a4bfd8f` | `9bf86000446a` | `5381b704328d` | SUCCESS / PASS |
| SER-18 / continuación | `4827eff5-fb52-4332-9427-f66071f26b92` | `a8d2706faf3b` | `5381b704328d` | `4b81c1f097fe` | SUCCESS / PASS |
| SER-19 / intento 1 | `45865e41-3033-4ec9-9262-5407457af6c1` | `6c7637e75082` | `cafba8224aed` | `ca2fe8d09e10` | SUCCESS / PASS |
| SER-20 / intento 1 | `7befaafc-bc96-4e91-a91e-7e57cd0f845e` | `afe081b41823` | `d620078a2392` | `9f88c71d7ae7` | SUCCESS / PASS |

Se contrastó cada ejecución inicial con el SHA de main observado al liberarla. Cada continuación fija `start_commit_sha` y `expected_remote_head_sha` al commit publicado anterior, conservando la rama. No hubo force push, rebase oculto ni publicación manual de PRs.

## Reviews reales

Las reviews usan agentes y contenedores distintos de los implementadores. En modo comment_response el contrato conserva el summary anterior y publica la respuesta marcada al comentario disparador; se verificó la respuesta exacta contra la submission del SHA actual. SER-18 usa esta modalidad. Frog publica mediante comentarios marcados y actualizables en GitHub. La aceptación exigió resultado durable SUCCESS, SHA igual al HEAD y ausencia de findings pendientes; no se usó la mera existencia de una fila SUCCESS como prueba.

| PR | Ejecución de review | HEAD | Estado / resultado | Runtime (prefijo) |
|---|---|---|---|---|
| #1 | `review-403401d5ea89d80db5e682a9-1` | `d430a1f89bde` | SUCCESS / 0 findings; incapaz de inspeccionar, NO aceptada | `c2196bb6484c` |
| #1 | `review-de1c3bacc98b97319d217873-1` | `dc69d46d39ce` | SUCCESS / 0 findings; incapaz de inspeccionar, NO aceptada | `4b082b11984e` |
| #1 | `review-8960d93ee242b30f3fcde0f3-1` | `dc69d46d39ce` | SUCCESS / 1 findings | `8f0c63d93786` |
| #1 | `review-5eeef41f1eb75e6b2f665c47-1` | `0528f5b3378f` | FAILED / Review worker exited without a successful result | `5f2447334e87` |
| #1 | `review-59d0fa8efc44d2da2dd78cda-1` | `0528f5b3378f` | FAILED / Review workflow failed at review: Required MCP tool submit_review was not called | `11ea88ffd454` |
| #1 | `review-9fea8030169c80dad66355b0-1` | `0528f5b3378f` | SUCCESS / 1 findings | `c0b6206f63a8` |
| #1 | `review-bc0df919bddb5eb514adb661-1` | `0c887faedf8f` | SUCCESS / 0 findings | `c6851d19cb49` |
| #2 | `review-7a23f32ce77240e2a31bb305-1` | `5381b704328d` | SUCCESS / 1 findings | `b44b8cf98809` |
| #2 | `review-afb7738a0f2a1378f75a2312-1` | `4b81c1f097fe` | FAILED / Review workflow failed at review: Required MCP tool submit_review was not called | `8762c11306f0` |
| #2 | `review-66ed4a352d264aac0c3b439e-1` | `4b81c1f097fe` | SUCCESS / 0 findings | `1d76198c7a40` |
| #3 | `review-6feedf5c89b76493681b497a-1` | `ca2fe8d09e10` | SUCCESS / 0 findings | `66fe8382fd8f` |
| #4 | `review-8d7b9a9700c041e929e529bb-1` | `9f88c71d7ae7` | SUCCESS / 0 findings | `450b9336ac61` |

Los reintentos del mismo SHA fueron solicitudes explícitas tras fallo o diagnóstico, con disparadores distintos. Las primeras reviews incapaces de inspeccionar no se aceptaron. Se conservan los rechazos por omitir `submit_review`; no se fabricó una submission ni se debilitó el contrato.

## Conversaciones, checkpoints y recovery

La conversación principal `6781bbf0-afb6-4cc1-b62c-4048f59a0cf2` conservó el provider session ID `01a16271-e748-7200-9083-b0bacff80f8b` en tres continuaciones. La conversación de SER-18 también se continuó para corregir el límite de magnitud. Los specs contienen referencias al checkpoint y ejecución anterior; los IDs provienen de la salida real `thread.started`, no de copiar mensajes a un prompt nuevo.

| Conversación | Proveedor / sesión | Inicial → última Execution |
|---|---|---|
| `d68d7ce3-a7f8-464c-add3-c59362eb5735` | codex_cli / `01a1626d-a2ae-7a30-9f12-d2b2f364377d` | `eee7ef5e-1a8b-49ce-a895-2b84d2b9e5ce` → `eee7ef5e-1a8b-49ce-a895-2b84d2b9e5ce` |
| `6781bbf0-afb6-4cc1-b62c-4048f59a0cf2` | codex_cli / `01a16271-e748-7200-9083-b0bacff80f8b` | `fe027b08-a276-4d5b-ba9e-f5946fa5213c` → `442f225a-1523-4d4f-b847-5adef320858c` |
| `4e0c7292-56da-4368-b92b-6834e8cd0510` | codex_cli / `01a1628b-7ef1-71e3-97d8-38ca6822d095` | `3f9ec7be-f79d-4efc-8352-63de618364cf` → `4827eff5-fb52-4332-9427-f66071f26b92` |
| `1d8b7149-0893-465a-8bd7-4d5048001587` | codex_cli / `01a16297-8eaa-78f0-b259-741fb7ac48a6` | `45865e41-3033-4ec9-9262-5407457af6c1` → `45865e41-3033-4ec9-9262-5407457af6c1` |
| `78e8981d-57f0-442d-999f-7771ec985c25` | codex_cli / `01a1629c-f421-7172-ac8f-700a937c3b9a` | `7befaafc-bc96-4e91-a91e-7e57cd0f845e` → `7befaafc-bc96-4e91-a91e-7e57cd0f845e` |

Los runtimes anteriores ya estaban eliminados antes de los turnos siguientes. Se verificaron checkpoints `codex-rollout-v1`, gzip, checksum y versión `0.162.1`; el GC normal puede podar checkpoints históricos, conservando las referencias actuales. Las conversaciones siguen consultables mediante `/api/agent-sessions/{id}`.

Recovery obligatorio: se detuvo abruptamente el control plane durante `eee7ef5e-1a8b-49ce-a895-2b84d2b9e5ce`; al arrancar observó de nuevo el mismo runtime `4aea84889521…`, sin crear intento nuevo. Ese turno acabó fallando por la configuración pytest descrita abajo, conservando código y checkpoint.

Prueba adicional con control plane caído: Execution `e0481dbf-7c12-49b8-b973-2bc08d80fcdf`, runtime `1b9d9d5bdc57…`. El agente acabó su invocación y el runner permaneció vivo reintentando la entrega del checkpoint; se observaron seis reintentos por conexión. Tras arrancar el servidor, el PUT recibió 204 y el checkpoint se persistió a `07:22:03.488173Z`. La misma Execution validó y publicó `0528f5b3378f8ad8deed2c1c03c2148af54298d1`; cleanup a `07:22:08.642670Z`. No hubo ejecución ni runtime sustitutos ni PR adicional. Durante posteriores recargas también se conservó la Execution de SER-19.

El runtime no termina antes del ACK del checkpoint: se probó finalización del agente con control plane caído y espera durable de entrega, no una falsa terminación del contenedor sin checkpoint.

## Problemas, causas y correcciones

| Clase | Causa | Corrección y evidencia |
|---|---|---|
| Configuración | Binding general y GitHub apuntaban a Frog; el workload no tenía main | Binding exacto, filtro de proyecto, catálogo/publicación/review coherentes y bootstrap mínimo; routing validado antes de ready |
| Configuración | Se introdujo `-q` en el argv configurado, incompatible con el perfil Python canónico | Reproducción de ValueError; argv corregido y reintento explícito. Se mantuvo el spec fallido inmutable; misma rama y PR adoptada/promovida |
| Plataforma | Bubblewrap de Codex no puede crear namespaces dentro de Docker sin privilegios | `8b33860035015c69cfe64e2d7afb805b35d01607`: Landlock ABI 3 aplicado a CLI e hijos, escritura limitada a home/tmp; pruebas reales de lectura y denegación de escritura, borrado, rename, truncado, hardlink y symlink |
| Plataforma | El exit no cero sobrescribía el error estructurado del worker | `41fbb30791bd47db2f1dd895b65009ccd7e412b8`: conservar el error validado; emitir fallo estructurado también en excepciones del entrypoint; tests de regresión |
| Diagnóstico | La omisión de submit_review carecía de salida contextual después de cleanup | `da7e2e85d3a90525e32c3ae3feb03788a2983091`: registrar salida fallida acotada y redactada en logs del control plane; test de redacción. Los rechazos se mantienen como FAILED |
| Workload | Guardado atómico perdía bits de permisos y luego uid/gid | Correcciones por continuaciones de SER-17; tests POSIX y de fallo previo a replace; review final verificó la solución |
| Workload | Exponente decimal enorme podía provocar expansión desproporcionada | Validador único con máximo `999999999999.99`; tests directos/CSV de límites y conservación del ledger; review final verificó la solución |

No se añadieron ni modificaron Protocols. Los cambios de plataforma están separados de la implementación funcional, realizada exclusivamente por agentes de Frog en Prueba-codex.

## Validación, idempotencia y limpieza

- Suite inicial: **843 passed, 45 skipped, 209 subtests**. Suite final: **848 passed, 47 skipped, 1 warning, 209 subtests passed in 630.49s (0:10:30)**. Los skips incluyen casos Linux/opt-in; no se contabilizan como recorridos externos ejecutados.
- Linux real en Docker: **4 tests** de Landlock aprobados. Integración opt-in del worker de review con Docker/Git/proceso servidor real: **1 passed**; usa agente sintético y se presenta como cobertura complementaria, separada del golden externo.
- Tests de regresión Frog: siete nuevos y actualización del test de selección de sandbox. Grupos afectados aprobados; no se debilitaron validaciones, asserts ni tipos.
- Frontend: `npm --prefix frontend run build` **PASS**. El ensayo no alteró frontend ni contrato API público.
- Ruff global: 65 errores; mypy global: 38 errores en 15 archivos. Ambos totales también se reprodujeron en una copia del commit inicial. El módulo nuevo pasó Ruff y mypy; no se hicieron refactors ajenos para eliminar deuda previa.
- 9 Executions de tareas y 12 de review, todas Docker y terminales; sus runtime IDs son distintos y todos tienen cleanup confirmado. Docker confirmó su ausencia.
- Exactamente cuatro PRs, una por rama/ticket, todas integradas en main. Un único comentario summary de Frog por PR; la revisión final se publicó como summary o respuesta según su intent, vinculada al HEAD final revisado y antes del merge; no se encontraron cuerpos de comentarios duplicados en GitHub ni Linear.
- Las transiciones de Linear y los reintentos se conservan en history; el retry de SER-17 fue deliberado. Los cuatro tickets están Done y agent-done, sin ready/processing/failed residuales.
- El reporte/comentarios usa marcas estables; publicación de PR adopta por repo/head/base; el transporte de eventos deduplica por execution/secuencia. Los reinicios reales ejercitaron replay y la adopción del runtime. No se inyectó una caída específica entre éxito de API y commit DB de publicación; no se afirma haber cubierto todas las ventanas de fallo.
- Aceptación funcional final en Docker: **81 passed in 2.50s** en main, más importación/listado/resúmenes, precisión 0.10+0.20, filtros combinados, rollback de duplicados, entradas inválidas y help. Véase resultado en evidencia JSON/log local.

## Cronología de las acciones del orquestador

Las tablas anteriores incluyen cada intento y sus SHAs; el JSON conserva created/start/finish/cleanup. Aquí se recogen las decisiones y reinicios, sin repetir snapshots de polling.

| UTC | Acción | Referencia |
|---|---|---|
| 2026-10-22T07:02:17.680454+00:00 | configuration |  |
| 2026-10-22T07:02:23.405699+00:00 | baseline | 20c61faf3c80d6b18abcf2c8db5aa2a75a106f15 |
| 2026-10-22T07:02:39.084230+00:00 | routing_preflight |  |
| 2026-10-22T07:03:39.307614+00:00 | issue_created |  |
| 2026-10-22T07:03:39.837810+00:00 | issue_created |  |
| 2026-10-22T07:03:40.304680+00:00 | issue_created |  |
| 2026-10-22T07:03:41.104862+00:00 | issue_created |  |
| 2026-10-22T07:03:41.578399+00:00 | dependency_created |  |
| 2026-10-22T07:03:42.285096+00:00 | dependency_created |  |
| 2026-10-22T07:03:42.750507+00:00 | dependency_created |  |
| 2026-10-22T07:03:43.451183+00:00 | dependency_created |  |
| 2026-10-22T07:03:43.951405+00:00 | dependency_created |  |
| 2026-10-22T07:04:46.711357+00:00 | ticket_released | SER-17 |
| 2026-10-22T07:05:32.803080+00:00 | restart_before |  |
| 2026-10-22T07:06:36.258237+00:00 | restart_after | eee7ef5e-1a8b-49ce-a895-2b84d2b9e5ce |
| 2026-10-22T07:09:39.705425+00:00 | configuration_corrected_and_retry_released | SER-17 |
| 2026-10-22T07:12:32.905255+00:00 | continuation_requested | b8c0dddd-3400-413e-942d-57ac03cd9ab2 |
| 2026-10-22T07:16:48.778608+00:00 | rereview_requested |  |
| 2026-10-22T07:19:23.991866+00:00 | review_fix_continuation_requested | e0481dbf-7c12-49b8-b973-2bc08d80fcdf |
| 2026-10-22T07:19:53.958294+00:00 | control_plane_stopped_for_checkpoint_delivery | e0481dbf-7c12-49b8-b973-2bc08d80fcdf |
| 2026-10-22T07:21:38.655505+00:00 | offline_checkpoint_wait_confirmed | e0481dbf-7c12-49b8-b973-2bc08d80fcdf |
| 2026-10-22T07:22:13.993862+00:00 | offline_checkpoint_test_after | e0481dbf-7c12-49b8-b973-2bc08d80fcdf |
| 2026-10-22T07:26:34.538612+00:00 | diagnostic_review_retry_requested |  |
| 2026-10-22T07:30:47.533612+00:00 | review_submission_retry_requested |  |
| 2026-10-22T07:32:46.670860+00:00 | ownership_fix_continuation | 442f225a-1523-4d4f-b847-5adef320858c |
| 2026-10-22T07:37:16.401731+00:00 | merged | SER-17 |
| 2026-10-22T07:37:21.582938+00:00 | ticket_released | SER-18 |
| 2026-10-22T07:43:50.684877+00:00 | csv_magnitude_fix_continuation | 4827eff5-fb52-4332-9427-f66071f26b92 |
| 2026-10-22T07:49:17.558475+00:00 | review_diagnostic_retry |  |
| 2026-10-22T07:50:37.951475+00:00 | merged | SER-18 |
| 2026-10-22T07:50:43.801197+00:00 | ticket_released | SER-19 |
| 2026-10-22T07:51:36.504104+00:00 | diagnostic_reload_before | 45865e41-3033-4ec9-9262-5407457af6c1 |
| 2026-10-22T07:56:30.641021+00:00 | merged | SER-19 |
| 2026-10-22T07:56:40.650892+00:00 | ticket_released | SER-20 |
| 2026-10-22T08:03:38.314749+00:00 | merged | SER-20 |

## Limitaciones y recomendación EKS

- Este resultado acredita el recorrido de una réplica del control plane con Docker local. No acredita EKS, múltiples réplicas, split-brain ni todas las carreras posibles de publicación.
- La credencial Git compartida fue una excepción solicitada por el usuario. No se generó otra ni se presentan sus permisos como solo lectura.
- El historial de Linear consultado no mostró una entrada separada para la primera activación de SER-17; ese hito está respaldado por los logs del control plane y la observación de su claim. No se afirma una auditoría interna exhaustiva de Linear.
- El primer fallo de review perdió su diagnóstico original antes de la corrección; esa causa interna histórica no puede reconstruirse. Las posteriores omisiones de MCP quedaron identificadas, rechazadas y registradas. Las reviews finales sí corresponden al SHA integrado.
- No se ejecutó la prueba opcional REMOTE_BRANCH_MOVED para no alterar el golden principal. Se verificó continuidad exacta sin force push.
- Estado heredado conservado fuera de la DB del ensayo: `data/orchestrator.db` tenía RUNNING `9361579d-c76b-4cfb-bee4-138277e0738d` y `c1ba9733-5d4b-4355-bbe9-dc48bfaa8042`, vinculadas a contenedores ya detenidos `0743b6018100…` y `3ae174a675a9…`. También existían detenidos `eedd43f34921…` y `5d832e51234c…`. No son recursos creados por este golden; no se modificaron sus estados ni se reportó a sus tickets ajenos. La limpieza global de ese inventario sigue pendiente.
- No hay defectos reproducibles pendientes del flujo golden aceptado. Las incidencias y los intentos fallidos permanecen visibles en evidencia; no se descartaron del historial.

**Recomendación:** preparados para repetir este mismo golden sobre AWS/EKS con una sola réplica, conservando los mismos gates. Antes de liberar trabajo allí hay que comprobar Landlock ABI 3 en nodos, imagen exacta, SecretRefs, acceso Git y red de bootstrap/checkpoints, y PostgreSQL durable. No se recomienda declarar EKS validado ni aumentar réplicas a partir de este PASS local.

Referencia consultada al diagnosticar el sandbox: [documentación oficial de OpenAI](https://learn.chatgpt.com/docs/sandboxing). La evidencia determinante fue la reproducción con la CLI fijada y las pruebas del kernel dentro de Docker.
