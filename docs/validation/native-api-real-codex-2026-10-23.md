# API nativa: golden con Codex real, Docker y GitHub

Fecha: 23/10/2026. **PASS; cierre H8-06.** El usuario autorizó expresamente usar `Prueba-codex` con Codex real y publicar commit/push y PR. El ensayo no configuró Jira ni Linear, no fusionó la PR ni cambió `Prueba-codex/main`.

## Resultado

`POST /api/tasks` autenticado → tarea/intento durables → Docker → Codex CLI con Azure → workflow/pruebas → commit/push → PR GitHub → consulta de resultado y limpieza del runtime.

La tarea añadió un ejemplo ejecutable del CLI Expense Ledger y un enlace en README. Importa dos gastos `0.10` y `0.20` en un directorio temporal, comprueba listado y suma exacta `Food=0.30`, y funciona invocado por ruta absoluta desde otro directorio. La plataforma realizó commit, push y publicación de PR; no se fabricó estado ni se editó la base de datos para completar el ensayo.

- PR real, abierta para revisión: [Prueba-codex #5](https://github.com/SergioReyesM24/Prueba-codex/pull/5).
- Baseline de `main`: `9888fa87e2606f96e8f43b4121425d2555e1d161`.
- Commit publicado: [`ff6a41e1889fc16ae76d7343668b5d3f1d9c89d0`](https://github.com/SergioReyesM24/Prueba-codex/commit/ff6a41e1889fc16ae76d7343668b5d3f1d9c89d0).
- Únicos archivos modificados: `README.md` y `examples/native_api_smoke.py`.
- Resultado durable: `SUCCESS`, validación `PASS`, publicación `PUSHED`, PR no draft.
- Workflow: `setup`, `implement`, `setup-after-agent` y `tests`, todos `SUCCESS`/exit 0. **81 tests PASS**, 1,76 s en el paso de pruebas.
- Verificación independiente del commit publicado: ejemplo PASS y **81 tests PASS**, 2,22 s, en otro contenedor sin red ni credenciales, con checkout montado de solo lectura. El checkout permaneció limpio.

## Identidad y versiones

| Dato | Valor |
|---|---|
| Frog ejecutado | `30ca33a3d5851ba50aa2476530334a9c2198cda8` |
| Origen / scope | `native_api` / `native-golden-20261023` |
| Task ID | `nt_596cbf9c6d8d4f2ab6bea86bf7d11f77` |
| Execution ID / attempt | `b81c5062-7bce-49c6-a4df-61bb9254d229` / 1 |
| Runtime Docker | `f4bb03de7c8d05e5c0b79c180eaf3e69612f5ac2414ed699cb17197d0e5b89af` |
| Codex CLI / proveedor | `0.162.1` / Azure, deployment `gpt-6-luna` |
| Sesión del agente | `01a16983-7fdb-7c33-bf1b-28cc80f41858` |
| Imagen | `frog-agent-runner:native-20261023` |
| Image ID | `sha256:6b9d0daa639526b85d6dedca68a8722ae0a5bcfc057ff30dd7bced07cb0f5375` |
| Bundle de fuentes | `753446c4657a3642eb82a3358eb024ccd5796c39798dae7d92e0ed44b5be2dcc` |
| Inicio / fin UTC | `16:06:19.907265` / `16:07:16.298209` |
| Cleanup UTC | `16:07:16.671099` |

El bundle coincide con el código del checkout y la imagen. Su algoritmo está documentado en el [ensayo local anterior](native-api-local-2026-10-23.md). El control plane fue una composición nativa aislada con Uvicorn, puerto 8093 y SQLite propio; conservó el catálogo configurado y el publicador GitHub del repositorio de prueba. Se retiraron las secciones de tracker/polling del ensayo, sin alterar el `config.json` habitual. El runtime descargó su entrada por el bootstrap existente y guardó el checkpoint Codex mediante su capability separada.

## Idempotencia y reinicio real

Se repitió el POST con la misma clave durante ejecución y tras terminar. Siempre devolvió la misma tarea, execution y attempt; no produjo otra PR. Se detuvo abruptamente solo el proceso servidor aislado mientras la fila estaba `RUNNING`, con el runtime ya adjunto. Al reconstruir el servicio sobre la misma base, recuperó ese mismo contenedor y terminó el workflow.

| Comprobación | Resultado |
|---|---|
| Replay terminal | HTTP 202, mismos IDs, attempt 1, estado SUCCESS |
| Datos durables tras restart y replays | 1 WorkItem, 1 task execution, 1 asociación de clave |
| Identidad Docker antes/después del reinicio | La misma `f4bb03de…`; no se creó un runtime sustituto |
| Consulta sin bearer | HTTP 401 |
| Misma clave con título distinto | HTTP 409 |
| Body con campo `provider` inyectado | HTTP 422, sin nueva admisión |
| PRs para la rama/base de este intento | Exactamente 1, la #5 |
| Recursos finales | Contenedor eliminado; servidor aislado detenido tras verificar el resultado |

El historial y las evidencias locales se conservan en `docs_local/native_real_20261023/`, incluida la base SQLite. La [evidencia estructurada versionada](native-api-real-codex-2026-10-23.json) contiene únicamente campos seleccionados; excluye tokens, cabeceras, payloads de checkpoint y logs brutos del agente.

## Alcance y seguimiento

Este golden acredita la entrada nativa con Docker + Codex CLI 0.162.1 + Azure `gpt-6-luna` + Python/pytest + GitHub para el escenario descrito. La cancelación y el fallo de lanzamiento quedan cubiertos por la [validación dirigida y Docker sintético](native-api-local-2026-10-23.md); no se presentan como nuevas pruebas destructivas con proveedor real. No acredita otros CLIs/runtimes, multi-réplica, multi-tenant ni un tablero completo de ticketing.

Las credenciales Git conservan los nombres configurados `GIT_READ_USERNAME`/`GIT_READ_TOKEN`; este último comparte valor con `GITHUB_TOKEN`, como en la instalación de prueba anterior. El ensayo no acredita mínimo privilegio de esos tokens. El token del cliente nativo fue generado solo para el ensayo y no se envió al agente. La política durable confirma únicamente los nombres `AZURE_OPENAI_API_KEY`, `GIT_READ_TOKEN` y `GIT_READ_USERNAME` como entorno reenviado; no contiene configuración de trackers ni la sección de autenticación nativa.

Se corrigió el ejemplo nativo para usar el argv Python canónico `["python", "-m", "pytest"]`, sin `-q`: el perfil añade sus propios argumentos JUnit. Se comprobó la construcción del comando mediante `create_repository_test_profile().build_test_command()` sin debilitar validación. No fue necesario modificar código de producción ni añadir Protocols para superar el golden. Los 19 avisos Ruff auditados siguen en H0-06.
