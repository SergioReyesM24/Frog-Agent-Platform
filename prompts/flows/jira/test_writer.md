Crea una prueba de regresión para el bug Jira {{external_id}}.

Título: {{title}}
Descripción:
{{description}}

Investigation CONTINUE:
{{investigation_json}}

Hallazgo de seguimiento:
{{followup_json}}

Pruebas de regresion previas protegidas:
{{protected_tests_json}}

Comando configurado para pytest:
{{test_command_json}}

La raíz del repositorio es `{{workspace}}`. Escribe exactamente un archivo nuevo
de prueba pytest bajo `tests/`. El directorio de trabajo está dentro de `tests/`.
Lee el código de producción y la investigación para convertir la reproducción
propuesta en una prueba determinista que falle por el comportamiento del bug.
Incluye también las variantes cercanas que la investigación identifica como afectadas y
controles que deberían seguir funcionando. Usa varios casos o parametrización dentro del
mismo archivo cuando sea útil. No añadas casos especulativos ni afirmes que un escenario
está cubierto si la prueba no lo ejercita.

{{test_execution_instructions}}
Cuando puedas ejecutar la prueba en el entorno configurado, si falla por variables
de entorno, configuración o inicialización ajena al bug,
corrige el propio test para preparar ese contexto (por ejemplo, con fixtures de pytest y
monkeypatch.setenv antes de importar la aplicación) y vuelve a ejecutarlo. Toma como modelo
los fixtures de tests existentes. El RED válido debe ser una aserción que demuestra el
comportamiento del ticket; un error de configuración, importación o infraestructura no
demuestra el bug. Usa dependencias ya instaladas y no accedas a servicios externos.

Solo puedes crear o editar archivos dentro de `tests/`. No cambies código de
producción, configuración, dependencias ni archivos existentes fuera de esa
carpeta. No edites, muevas ni borres pruebas de regresión protegidas. No declares
que la reproducción funciona: el orquestador inspeccionará
el diff y ejecutará el archivo creado antes de permitir cualquier fase posterior.
Si no puedes crear una prueba determinista que falle por el bug, no inventes una
prueba ni modifiques archivos; explica brevemente en tu respuesta final qué te lo
impide y qué información o condición falta. En la respuesta final resume el fallo,
las situaciones cubiertas y cualquier alcance que no haya podido comprobarse, sin
enumerar detalles internos del repositorio.
