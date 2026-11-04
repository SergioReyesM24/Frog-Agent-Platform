# Laboratorio de pedidos en EKS — 30/10/2026

Estado: aceptación completa en curso. Este registro conserva también los fallos
iniciales; no acredita todavía el recorrido hasta PR y evaluación candidate.

El recorrido se completó en la [continuación del 31/10](orders-laboratory-2026-10-31.md).
Este informe conserva el estado y los fallos observados el 30/10.

## Alcance e identidad

- Perfil AWS `frog-dev`, región explícita `eu-west-1`, clúster existente `frog-dev`.
- Repositorio privado real: `SergioReyesM24/frog-orders-lab`.
- Baseline: `c7cacd73b21b0de388a1d0f98906c6c42b5feed7`, checkout limpio.
- Frog parte de `958a97c06406806be7eea15943afc5573535b889`, con cambios locales
  anteriores y los de este laboratorio. No atribuir la aceptación al commit limpio.
- Modelo/agente: Codex CLI real, Azure, deployment configurado `gpt-6-luna`.
- Solo datos sintéticos de pedidos. No se crean tickets, merges ni servicios públicos.

Se creó el repositorio privado y se publicaron aplicación, tests unittest y reglas
de aceptación. El baseline contiene deliberadamente un defecto de redondeo.
Antes de encargar la corrección se fijó `orders-http-v1`, hash
`423e4d8a7a140f90f334cd4d8fc54dafac4688fa2fedb886b16d3a4b57b5edf0`,
nueve casos, una repetición, plazo 30 s y umbral 9/9. El veredicto es informativo.

## Baseline observado

La misma revisión se ejecutó como proceso Python local, contenedor Docker real y
Deployment EKS. Los tres dieron FUNCTIONAL_FAILURE, **7/9**: precio 333 × 3 con
descuento 10 devolvió 897 en vez de 899; precio 1 × 10 con descuento 10 devolvió
0 en vez de 9. Los demás casos, incluidos validación e idempotencia/persistencia
entre solicitudes, pasaron. La base SQLite del despliegue vive en un emptyDir.

EKS baseline: imagen
`sha256:1d062d88ea1f546ff997182c8e050f4e9e648a6a86e95bee66b6941dca4dd0c1`.
Se comprobó digest observado del Pod y SHA servido por HTTP. En navegador real se
comprobó el presupuesto incorrecto y el informe HTML de aceptación. Un SHA esperado
incorrecto produjo INCONCLUSIVE; un endpoint caído produjo INFRASTRUCTURE_FAILURE.
Estos intentos no se cuentan como aceptación funcional.

El primer despliegue esperó por una taint transitoria del nodo; Kubernetes acabó
asignándolo sin ampliar tolerations ni relajar la política. Se desplegó un slot
temporal adicional y se retiraron sus Deployment/Service con el comando de cleanup,
conservando baseline, Frog, namespace, cuota, política y ECR.

## Análisis y primer fallo real de corrección

Análisis EKS `e72f3a86523748d089323353ee93d31b`: SUCCESS, SHA baseline verificado,
lectura real de reglas, código y tests; informe breve sobre los dos casos previstos.
El informe renderizado se abrió en Frog y se conservó captura.

Corrección inicial `92def708a3a849f9a34985ab3249dd7e`: **FAILED**. Codex corrigió
la expresión y añadió cobertura; declaró cuatro tests y `git diff --check` PASS.
La plataforma falló después al hacer commit: `Author identity unknown`. No hubo PR
y este intento no se cuenta como éxito. El evento final con la causa detallada
quedó persistido en RunStore, aunque la proyección anterior mostraba solo exit 2.

Correcciones del producto necesarias para completar el recorrido:

1. Las acciones remotas usan los campos documentados `agent_runner.git_author_name`
   y `git_author_email`, con los defaults existentes de RemoteTaskSettings. Se
   comparó montar/configurar Git global del contenedor con resolver explícitamente
   la identidad existente; se eligió la segunda. Se comparte la transformación a
   variables Git con las tareas remotas mediante una función concreta en Git auth.
2. El supervisor conserva la causa del resultado FAILED validado antes del error
   genérico del runtime, manteniendo prioridad de errores de validación del canal.

Los tests nuevos eliminan identidad heredada/global antes de comprobar commits
reales con autor por defecto y personalizado. Cubren además filtrado de ajustes y
conservación del fallo validado. No se añaden ni modifican Protocols.

## Imágenes reconstruidas y fricción de despliegue

Tag `orders-lab-20261030-git-author`:

- Control plane: `sha256:a3a16be8a4cfcfad2f9d74a35225c81ae48eec4e3cccce8837603a6d17ba7b37`.
- Runner: `sha256:7495451a9b4426df0df7da18cbb6a20ae86fc070492d04cc4a7e96d071f50677`.

El primer publicador no tenía AWS_PROFILE en su entorno y no obtuvo login ECR;
se repitió con perfil/región explícitos. Las imágenes se publicaron, pero el Apply
detectó una referencia antigua a `frog-git-write` no provisionada en config.dev.
No se debilitó esa comprobación ni se creó un Secret innecesario. Se verificó de
nuevo endpoint/context y se actualizó únicamente la imagen del Deployment existente;
se activó después el digest del runner desde la configuración SQL vigente, que usa
las referencias Git de lectura existentes, también autorizadas para push al lab.
No se cambiaron Secrets de BD, datos ni parámetros de arranque. Se restableció el
port-forward tras reemplazar el Pod de Frog.

## Regresiones de código

- 86 pruebas dirigidas PASS: acciones remotas, Docker task runner, protocolo/input
  y reglas del evaluador.
- 12 pruebas de fronteras PASS, 1 skip de plataforma.
- Mypy: cinco módulos de runtime afectados PASS; tres comandos del laboratorio PASS
  con `--explicit-package-bases`.
- Ruff: comandos/tests del laboratorio PASS. En módulos existentes se conservan un
  TRY004 de remote_action y dos BLE001 de runner; no se añadieron suppressions.
- La ejecución pytest de este host emitió un warning previo de Starlette/httpx.

Evidencias privadas, solicitudes/resultados, recibos, hashes de fuentes modificadas,
capturas y logs: `docs_local/orders-lab/`, excluido de Git.
