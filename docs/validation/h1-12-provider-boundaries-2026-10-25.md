# H1-12 — Frontera automática de imports de proveedores

Fecha: 25/10/2026. Base: `8f59a2f`.

## En qué consistía el hito

Convertir la separación entre reglas neutrales y adaptadores concretos en una comprobación ejecutable, preservando la selección explícita de proveedores en composición.

Se añade [test_provider_boundaries.py](../../tests/architecture/test_provider_boundaries.py), implementado por GPT-6 Luna con razonamiento alto y revisado y ejecutado por el agente principal. No se modifica código de producción ni se añaden Protocols.

## Regla y alternativas

Se consideraron una comprobación textual y un recorrido del AST de Python. Se elige AST para resolver imports relativos y alias, y revisar funciones y otros ámbitos anidados sin ejecutar los módulos ni depender de su formato. El helper permanece local al test: no requiere un framework ni un contrato nuevo.

La regla descubre recursivamente archivos Python bajo `app/runtime/`, `app/workflows/`, `app/reviews/` y `app/storage/`, además de `app/domain.py`. Rechaza los prefijos concretos `app.integrations.trackers.jira`, `app.integrations.trackers.linear`, `app.integrations.forges.github` y `app.integrations.forges.bitbucket`, incluidos sus submódulos. Los proveedores futuros deberán añadirse a esa lista al incorporarse.

Cada hallazgo identifica ruta, línea y módulo importado. Se comprueban `import`, `from`, alias de módulos hijos, imports relativos y paquetes `__init__.py`. La inspección de las 39 fuentes protegidas actuales no encuentra dependencias prohibidas; no hay código que trasladar ni excepciones dentro de esas raíces.

La composición queda fuera de las raíces neutrales por responsabilidad: `app/__main__.py` y `app/runner.py` seleccionan componentes de ejecución; `app/web/composition.py` compone servicios web; `app/integrations/forges/publication.py` selecciona la publicación configurada. La prueba sintética permite imports concretos en esos módulos. No se excluyen paquetes protegidos para permitir reglas de dominio dependientes de proveedores.

## Validación

```powershell
.venv/Scripts/python.exe -m pytest tests/architecture/test_provider_boundaries.py -q -W error::starlette.exceptions.StarletteDeprecationWarning
.venv/Scripts/python.exe -m ruff check tests/architecture/test_provider_boundaries.py
```

Resultado: **7 pruebas aprobadas**, Ruff aprobado. Cinco casos detectan imports prohibidos absolutos, desde módulos padre, relativos, en un paquete y dentro de una función. Otro permite lifecycle neutral, un prefijo parecido y composición legítima; el último inspecciona el repositorio real. El test se descubre con pytest junto con la suite existente; no se añade ni se presupone un workflow de CI.

## Límites

La comprobación cubre sintaxis estática de imports. No resuelve loaders dinámicos, strings ni acceso posterior a proveedores mediante atributos de un módulo padre importado. No acredita comportamiento de APIs externas. Las regresiones funcionales siguen documentadas en [H1-04](h1-04-adapter-regressions-2026-10-25.md). No se repite la suite global por este cambio limitado a pruebas y documentación.
