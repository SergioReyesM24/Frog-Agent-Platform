# H0-05 — Baseline del roadmap, 22/10/2026

## Propósito y revisión

Comprobar el estado actual antes de ampliar capacidades o preparar la alpha. Este
informe corresponde a `1310e64181d8228552793c56fe65792ccd529cb0`, ejecutado en
Windows con el entorno de desarrollo existente. Al comenzar había modificaciones
documentales en `README.md`, `docs/README.md` y un `ROADMAP.md` sin seguimiento.
No había cambios locales en código, tests ni dependencias. No se modificaron
reglas, tipos, assertions ni código de producción para obtener estos resultados.

No es una instalación desde cero ni un golden externo. Los resultados históricos
de Docker y Kubernetes conservan el alcance de sus respectivos informes.

## Entorno y reproducción

- Python 3.12.10; pytest 9.1.1; Ruff 0.17.1; mypy 2.4.0.
- Node 22.18.0; npm 10.9.3; dependencias frontend ya instaladas.
- httpx 0.28.1; pydantic 2.14.0; SQLAlchemy 2.1.4.
- Ruff utiliza su configuración predeterminada; no hay configuración propia en
  el repositorio. Los totales dependen también de la versión de la herramienta.

Desde la raíz, en PowerShell:

```powershell
.venv/Scripts/python.exe -m pytest tests -q -ra
.venv/Scripts/python.exe -m ruff check app tests
.venv/Scripts/python.exe -m ruff check app --statistics
.venv/Scripts/python.exe -m mypy app --follow-imports=silent
npm --prefix frontend test
npm --prefix frontend run build
```

Para repetir en otro entorno se deben instalar las dependencias de Python y del
frontend antes de esos comandos. Esta ejecución no demuestra que las dependencias
no fijadas resuelvan siempre al mismo entorno; esa garantía pertenece al trabajo
de instalación y release H5-05/08.

## Resultados

| Comprobación | Resultado | Exit code |
|---|---|---|
| Suite Python | PASS: 848 passed, 47 skipped, 209 subtests passed; 1 warning; 733,79 s | 0 |
| Tests frontend | PASS: 2 archivos, 7 tests | 0 |
| Build frontend | PASS: TypeScript y Vite; sin cambios en estáticos versionados | 0 |
| Ruff `app` | 65 avisos | 1 |
| Ruff `app tests` | 137 avisos: 65 en aplicación y 72 en tests | 1 |
| Mypy `app --follow-imports=silent` | 38 errores en 15 archivos; 151 archivos analizados | 1 |

Diagnóstico adicional de la zona del último progreso visible durante la suite:
`python -m pytest tests/integrations/forges/bitbucket/test_bitbucket_review.py -q
-o faulthandler_timeout=30`: **16 passed, 6 subtests passed** en 0,75 s.
Esta ejecución parcial no sustituye la suite completa.

Se recogieron 895 tests. La advertencia proviene de `fastapi.testclient`:
Starlette anuncia la deprecación de su uso de httpx. Se conserva como deuda de
compatibilidad de dependencias, sin suprimir la advertencia ni cambiar paquetes
durante el baseline.

Desglose de las 47 omisiones según los motivos emitidos por pytest:

| Motivo | Tests omitidos |
|---|---:|
| PostgreSQL real: falta `STORAGE_TEST_DATABASE_URL` | 26 |
| Docker opt-in o imágenes de integración no configuradas | 10 |
| Kubernetes opt-in o imágenes de integración no configuradas | 7 |
| Requisitos Linux/POSIX: Landlock, shell y symlinks de venv | 4 |

Los 65 avisos Ruff de aplicación y los 38 errores mypy coinciden en número con el
golden del 22/10. Esa coincidencia no demuestra por sí sola que cada diagnóstico
sea idéntico. El baseline registra deuda abierta; no convierte lint y tipos en
checks aprobados ni concede una excepción de release.

## Seguimiento inicial de deuda — H0-06

Estos son lotes concretos de diagnóstico/corrección, pendientes de ejecución.
La prioridad se basa en el riesgo señalado por el análisis estático y deberá
ajustarse si la suite revela un fallo funcional. Un error de tipos no demuestra
por sí solo un defecto en ejecución.

| Lote | Trabajo y criterio de cierre | Prioridad |
|---|---|---|
| Q01 — Composición y ejecución | Revisar los contratos señalados en `app/__main__.py`, `app/runtime/agent_runner.py`, `app/review_runner.py` y `app/integrations/trackers/jira/orchestrator.py`. Distinguir reutilización de nombres/diccionarios mal tipados de incompatibilidades reales de llamadas. Corregir en el módulo propietario y cubrir cualquier cambio de comportamiento con regresiones. | Primera revisión |
| Q02 — Datos y resultados | Revisar valores opcionales de discovery GitHub/Bitbucket y setup, y retornos de publicación/acciones remotas. Cerrar con validación explícita de entradas o tipos que expresen el comportamiento real, sin casts que oculten estados inválidos. | Después de Q01 |
| Q03 — Tipado restante | Resolver los diagnósticos de backend, perfiles de tests, tareas, cola de acciones y servidor; decidir el tratamiento de tipos del SDK Kubernetes en su adaptador. Conservar el alcance del comando mypy y las validaciones existentes. | Después de Q01/Q02 |
| Q04 — Lint con posible efecto funcional | Revisar closures B023, redefiniciones F811 y manejo de excepciones antes de aplicar correcciones automáticas. Confirmar qué hallazgos son defectos reales y añadir regresiones cuando corresponda. | Antes del lote mecánico |
| Q05 — Lint mecánico | Ordenar imports y resolver símbolos sin uso y avisos de estilo en lotes pequeños. No aplicar `--unsafe-fixes` ni eliminar comprobaciones para bajar el contador. | Posterior |
| Q06 — Dependencias de tests HTTP | Revisar la advertencia Starlette/httpx con las versiones registradas. Acordar versiones compatibles y comprobar TestClient y frontend sin silenciar la advertencia. | Antes de fijar dependencias de release |

H0-06 continúa abierto: este inventario inicia el triaje, pero aún no acredita
defectos corregidos ni decide la aceptación de deuda para el alcance publicado.

## Evidencia y límites

Las salidas completas de esta ejecución se conservan localmente en
`docs_local/roadmap-baseline-2026-10-22/` (carpeta ignorada por Git): `pytest.txt`,
`collection.txt`, `frontend-test.txt`, `frontend-build.txt`, `ruff.txt`,
`ruff-relative.json`, `ruff-settings.txt`, `ruff-app-statistics.txt`, `mypy.txt`,
`python-packages.txt` y `bitbucket-review-check.txt`.
El informe versionable conserva comandos, revisión, versiones y resultados;
los logs locales no se distribuyen automáticamente como contenido público.

Las pruebas omitidas no cuentan como recorridos ejecutados. Esta tanda no
acredita un nuevo golden con trackers/forjas/CLIs reales, aislamiento Linux,
EKS, recovery cloud ni compatibilidad polyglot remota. Tampoco cierra la matriz
H0-07 ni la instalación desde clon limpio H5-05.

No se añadieron ni modificaron Protocols.

H0-05 queda cerrado como medición reproducida del estado elegido. H0 no queda
cerrado: siguen pendientes alcance, recursos, matriz de soporte y resolución o
aceptación explícita de la deuda. La revisión final confirmó que código, tests y
frontend no tienen diferencias respecto al HEAD identificado; `git diff --check`
no encontró errores de whitespace.
