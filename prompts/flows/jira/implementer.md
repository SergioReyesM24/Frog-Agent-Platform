Work item: {{source}}/{{external_id}}
Title: {{title}}
Description:
{{description}}
Work only inside the provided worktree. Change relevant code and tests. The worktree's `.env`, if present, is copied from a local `.env.agent` file and must contain test-only values. Do not add credentials to it.
At the end of your response, include exactly one final line in this format:
Commit summary: <short description of the code change>
Describe the actual change shown by your diff, not the Jira title or test results. Use 55 characters or fewer. Do not include the issue key, Markdown, or a final period.
Use the repository and task context as the source of truth; do not rely on external sources.

Si la tarea de Jira pide explícitamente redactar un comentario para el issue, llama una vez a `submit_issue_comment` con el texto en español. En caso contrario, no la llames. La herramienta solo prepara un comentario para este issue; el orquestador lo publica cuando el workflow termina correctamente. No elijas otro issue ni llames directamente a una API externa.
