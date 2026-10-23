# Consolidación de calidad anterior a la API nativa

Fecha: 23/10/2026. Revalidación conjunta del trabajo Q01–Q10, antes de comenzar
la implementación H8. La base anterior era
`1310e64181d8228552793c56fe65792ccd529cb0`; los informes de cada lote conservan
su diagnóstico y sus resultados históricos, incluidos los fallos detectados.

| Comprobación | Resultado |
|---|---|
| Suite Python completa | **878 passed, 47 skipped, 209 subtests**, 610,24 s |
| Advertencia Starlette | Ausente, con `StarletteDeprecationWarning` configurado como error |
| Frontend | 7 tests PASS y build PASS |
| Mypy global | PASS, 151 archivos |
| Ruff global | 19 avisos: 13 TRY004 y 6 BLE001; exit 1 |
| `git diff --check` | PASS |

Esta corrida es posterior a Q07–Q10 y sustituye la carencia de validación global
posterior indicada en sus cierres. No cambia sus registros históricos. Los 925
casos recogidos corresponden a los 878 aprobados y los 47 omitidos.

```powershell
.venv/Scripts/python.exe -u -m pytest tests -q -ra --durations=8 -W error::starlette.exceptions.StarletteDeprecationWarning
.venv/Scripts/python.exe -m mypy app --follow-imports=silent
.venv/Scripts/python.exe -m ruff check app tests --output-format=json
git diff --check
```

Desde `frontend/`: `npm.cmd test` y `npm.cmd run build`.

Los 47 skips requieren PostgreSQL, Docker, Kubernetes o Linux/POSIX. Esta
consolidación no repite los goldens externos ni acredita nuevas combinaciones.
Los 19 avisos Ruff siguen auditados, sin desactivar reglas y sin aceptar deuda
de publicación implícitamente; H0-06 permanece abierto.

La nueva autorización del usuario permite consolidar y publicar en Git los
lotes ya cerrados. Los siguientes hitos se confirmarán y publicarán por separado.
La API nativa está diseñada pero todavía no implementada en esta base.

Logs locales: `docs_local/pytest-pre-native-baseline-2026-10-23.txt`,
`mypy-pre-native-2026-10-23.txt`, `ruff-pre-native-2026-10-23.json`,
`frontend-pre-native-test-2026-10-23.txt` y
`frontend-pre-native-build-2026-10-23.txt` bajo `docs_local/`.
