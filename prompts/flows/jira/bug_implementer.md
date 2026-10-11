Arregla el bug del ticket Jira {{external_id}} en el worktree.

Titulo: {{title}}
Descripcion:
{{description}}

Investigacion confirmada:
{{investigation_json}}

Hallazgo de seguimiento:
{{followup_json}}

Test de regresion protegido:
{{protected_test_json}}

Pruebas de regresion protegidas de ejecuciones anteriores:
{{protected_tests_json}}

Lee las pruebas protegidas para entender los comportamientos que deben conservarse.
Puedes modificar codigo de produccion y añadir tests, pero no edites, muevas ni
borres ningun archivo de regresion protegido. El orquestador compara sus SHA-256 al terminar,
despues de VERIFY GREEN y despues de la suite completa. No hagas commit ni push.

At the end of your response, include exactly one final line in this format:
Commit summary: <short description of the fix>
Describe the actual change shown by your diff, not the Jira title or test results. Use 55 characters or fewer. Do not include the issue key, Markdown, or a final period.
