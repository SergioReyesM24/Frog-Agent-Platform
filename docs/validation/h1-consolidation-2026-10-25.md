# H1 — Revalidación conjunta

Fecha: 25/10/2026. Código Frog: `e613543`, con el ajuste pendiente de `deploy/runners/Dockerfile.go` que expone Go y gofmt también en shells de login. Ese ajuste pertenece a la imagen derivada; la imagen común no incorpora Go. Los goldens [Node/TypeScript](h1-10-node-typescript-golden-2026-10-25.md) y [Go](h1-11-go-golden-2026-10-25.md) identifican sus propias imágenes, commits y límites.

| Comprobación | Resultado |
|---|---|
| Suite Python completa, `tests/` | **984 passed, 51 skipped, 224 subtests passed**, 690,09 s |
| Mypy, `app` | **PASS**, 153 archivos |
| Frontend | **7 tests PASS**, build TypeScript/Vite PASS |
| Ruff, `app tests` | **18 avisos**, exit 1: 12 TRY004 y 6 BLE001, deuda ya registrada en H0-06 |
| Regresiones dirigidas de arquitectura y selección/lanzamiento Docker | **50 passed, 25 subtests passed** |
| Imagen común, comprobación Docker sin red ni credenciales | Python 3.12.15 y Node 20.20.2 disponibles; Go ausente de PATH |

La suite completa es posterior a los cambios de selección de imagen y al arreglo del orden de argumentos Docker de H1-09. Los 51 saltos conservan sus condiciones opt-in/plataforma; no se presentan como ejecutados. Ruff sigue siendo una comprobación fallida por deuda conocida, sin excepciones nuevas ni aceptación de publicación implícita.

Comandos:

```powershell
.venv/Scripts/python.exe -m pytest tests -q -W error::starlette.exceptions.StarletteDeprecationWarning
.venv/Scripts/python.exe -m mypy app
.venv/Scripts/python.exe -m ruff check app tests --output-format concise
.venv/Scripts/python.exe -m pytest tests/architecture tests/runtime/test_docker_agent_runner.py tests/runtime/test_agent_runner.py -q
# Desde frontend/:
npm test -- --run
npm run build
```

La primera invocación de pytest omitió el argumento `tests` y recolectó también checkouts locales de otros proyectos en `docs_local/`, causando errores de imports y colisiones de módulos. Se corrigió el comando conforme al README; esa corrida fallida no se etiqueta como PASS ni se modificó la colección o las reglas para resolverla.

La comprobación de la imagen común usó `frog-agent-runner:polyglot-base-20261025`, UID 10001, raíz de solo lectura, `--network none`, `bash -lc`, y terminó con exit 0 comprobando ausencia de Go antes de consultar Python/Node. El contenedor se eliminó con `--rm`.

Esta consolidación no acredita EKS, nuevos proveedores, aislamiento entre agente y tests ni recuperación de cambios sin commit tras perder el runtime. H1-02/03 y el transporte portable de workspace conservan las decisiones de aplazamiento documentadas. No se añadieron ni modificaron Protocols.
