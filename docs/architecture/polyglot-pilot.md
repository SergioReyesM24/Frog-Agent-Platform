# Piloto polyglot — Node/TypeScript y Go

## H1-05: elección del piloto

El usuario confirma el 25/10/2026 **Node/TypeScript + Go**. La elección cierra D02 y H1-05; no acredita todavía soporte de extremo a extremo.

- **Node/TypeScript:** primer golden adicional, con dependencias reales fijadas por el lockfile del proyecto, cambio de código, tests/build, PR y review. Node ya forma parte de `Dockerfile.runner` por las necesidades de los CLI; este golden acredita el recorrido, pero no independencia de toolchain.
- **Go:** segundo golden, con versión y dependencias explícitas del proyecto. Debe ejecutarse sin instalar Go en la imagen común del runner ni modificar el motor para el lenguaje. Este es el caso que obliga a resolver el entorno del proyecto separado de los supuestos actuales del runner.

Python mantiene su regresión. Java queda fuera del alcance de este piloto. Las versiones concretas, proyectos y comandos reproducibles se registrarán con los goldens H1-10/11; no se afirma que un repositorio existente ya tenga esos requisitos.

## Criterios para los siguientes hitos

H1-06 compara imagen del runner con herramientas del proyecto y validación separada coordinada por el control plane. Debe cubrir tanto tests/build como la posibilidad del agente de usar herramientas al editar, sin acceso al daemon Docker ni credenciales administrativas.

La [comparación H1-06](polyglot-execution-options.md) recomienda una imagen derivada por proyecto, aceptada por el usuario el 25/10/2026.

[H1-07 resuelve D09 para este diseño](polyglot-workspace-decision.md): agente y validación comparten checkout y runtime, incluidos los cambios sin commit de RED/GREEN. No se implementa transferencia entre validadores ni se presenta la huella `WorktreeSnapshot` como contenido portable. Ese transporte se difiere hasta que exista un consumidor separado.

H1-08/09 implementan y prueban el diseño acordado; H1-10/11 aportan evidencia real y actualizan la matriz de soporte. H1-05 no cambia contratos, configuración de producción, dependencias ni Protocols.
