# Evaluar la demo por HTTP (H4)

Primero identifica una demo H3 lista mediante su [guía](demo-environments.md), usando una revisión que incluya `/sum`. Desde la raíz de Frog y con sus dependencias:

```powershell
python -m app.demo_evaluation --database data/runs.db --id acceptance-1 --environment demo-attempt-1
```

El resultado durable contiene SHA, suite/hash, assertions y clasificación. Código de salida 0 significa PASS histórico de ese SHA; otros resultados devuelven 1. El mismo ID devuelve el resultado original. Para otra ejecución, usa un ID nuevo y una observación válida. La evaluación es informativa: no aprueba ni fusiona cambios.

Con el servidor local de Frog usando esa misma BD, abre `/evaluations` para ver resultados y enlaces de evidencia JSON. Las rutas solo admiten clientes loopback y no deben publicarse mediante un reverse proxy local. No hay credenciales en las respuestas. Los resultados permanecen en la BD; solo los 100 más recientes se listan. Conserva la BD para recuperación y auditoría.

## Reproducir mejora y regresión

```powershell
python -m scripts.validate_h4_local
python -m pytest tests/test_demo_evaluation.py tests/reviews/test_evaluation_publication.py -q
```

El harness crea tres repositorios/commits demo limpios y detached, ejecuta sus procesos con entorno mínimo sin tokens, verifica sus SHAs con H3 y llama al evaluador. Baseline 2/4 → candidate 4/4 acredita mejora; candidate 4/4 → regresión 1/4 la detecta. Exporta JSON y limpia procesos, repositorios y BD temporal. No necesita agentes, Docker ni AWS. No usar Python `-O`, porque el harness conserva assertions de verificación.

Las pruebas incluyen DB fallida después de HTTP, admisión caducada, errores de infraestructura/timeout/respuesta, cambio de revisión y acceso al dashboard. La prueba de publicación usa el adaptador GitHub real con HTTP simulado: no afirma haber escrito en una PR externa.

## Publicar explícitamente el resumen en una PR GitHub

Solo para una evaluación cuyo repositorio declarado sea `OWNER/REPO`, y una PR autorizada de ese repositorio. El token queda en el entorno del control plane:

```powershell
python -m app.integrations.forges.github.evaluation --database data/runs.db --evaluation acceptance-1 --owner OWNER --repository REPO --pr 7 --token-env GITHUB_TOKEN --dashboard-url http://127.0.0.1:8000
```

La URL de evidencia debe ser accesible por el revisor. En esta demo local, el enlace loopback solo sirve para el mismo operador; no se promete acceso remoto. No publiques metadatos internos en una PR pública. Repetir el comando adopta/actualiza el mismo comentario; si cambió HEAD, pasa a STALE. Repetir es también la operación para refrescarlo: no hay un worker permanente. Se conserva el resultado histórico y nunca se emite una aprobación. No se publica en tracker porque esta demo no tiene uno.

Estados, límites de confianza, conservación y criterios de comparación: [arquitectura H4](../architecture/demo-evaluation.md).
