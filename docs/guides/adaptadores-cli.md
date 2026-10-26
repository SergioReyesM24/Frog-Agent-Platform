# Configuración de CLI adicionales

## Endpoint de Claude Code

El asistente permite guardar `claude_code.base_url` y un `claude_code.model` opcional. La URL es la raíz de una API compatible con Anthropic, incluido el prefijo del gateway si existe; no debe contener credenciales, query, fragmento ni terminar en `/v1/messages`. El adaptador entrega `ANTHROPIC_BASE_URL` al proceso Claude y usa `--model` si se ha seleccionado un modelo. La misma configuración se conserva en inputs de tareas, reviews y acciones remotas, y en terminales de continuación locales. La clave se guarda por separado como credencial y solo se entrega al agente permitido.

La comprobación usa la autenticación API key de Claude (`x-api-key`): sin modelo consulta `/v1/models`; con modelo hace una petición pequeña a `/v1/messages`, que puede consumir cuota. Esta segunda opción permite probar gateways que no ofrecen discovery de modelos. Un gateway que requiera otro mecanismo de autenticación necesita su configuración específica; esta opción no convierte formatos OpenAI/Bedrock/Vertex a Anthropic. Referencia: [gateways de Claude Code](https://code.claude.com/docs/en/llm-gateway).

## Comandos adicionales

La composición acepta un bloque `cli_backends` con comandos explícitos. El prompt se envía por stdin, el proceso se ejecuta en el worktree y el resultado se obtiene de stdout/stderr y el código de salida.

Las invocaciones de agentes pasan por `ExecutionBackend`. `execution.backend` acepta `local` y usa el `ProcessRunner` existente; si se omite, se selecciona `local`. Otros valores se rechazan hasta que exista su implementación. Esta interfaz cubre el lanzamiento de un CLI.

En las tareas Jira y Linear, `AgentRunner` es la frontera superior: el servidor persiste y envía un `AgentExecutionSpec` portable junto a un `LocalRunnerContext` al proceso `python -m app.runner`, que ejecuta el workflow completo. El proceso local recibe eventos de estado y cancelación por un canal separado del JSON. La [guía de AgentRunner](../architecture/agent-runner.md) describe sus límites actuales. Docker y Kubernetes todavía no son backends de ejecución del agente.

```json
{
  "cli_backends": {
    "mi_cli": {
      "argv": ["mi-cli", "run"],
      "read_only": false,
      "repository_checks": false,
      "json_submissions": ["issue_comment", "review"],
      "credential_environment": ["MY_CLI_API_KEY"]
    }
  },
  "agents": {
    "implementer": {
      "backend": "mi_cli",
      "session_persistence": "transient"
    }
  }
}
```

`argv` contiene argumentos independientes, sin interpretación por un shell. Los nombres no pueden colisionar con un backend instalado. Las dos capacidades declaran lo que el comando configurado puede garantizar mediante sus argumentos; no añaden flags automáticamente ni constituyen un sandbox.

`json_submissions` declara los modos de resultado estructurado que el comando puede producir. La salida estándar debe contener exactamente un documento JSON con esta forma, sin mensajes de progreso ni bloques Markdown mezclados:

```json
{"kind":"review","payload":{"summary":"...","findings":[],"responses":[]}}
```

El `kind` debe coincidir con la política resuelta para la llamada y el `payload` se valida con el mismo esquema estricto que usa MCP. La salida inválida, mezclada o de otro modo hace fallar el paso; stderr permanece disponible para logs. Sin una política de submission, stdout conserva su semántica de texto normal. No se infiere JSON por el nombre del comando.

`credential_environment` permite pasar únicamente las variables de autenticación del CLI seleccionado. Sus valores se registran para redacción y no se heredan en los comandos de tests. No admite credenciales del tracker, Git ni del gestor de paquetes. El cargador `.env` acepta nombres de variables válidos de cualquier adaptador y conserva los valores ya definidos en el entorno.

`session_persistence` acepta `transient` o `resumable` y configura explícitamente la política de ese rol. Si se omite, cada planner conserva su política actual. Un comando arbitrario debe configurarse como `transient`; el backend rechaza sesiones reanudables porque no tiene un protocolo de sesión configurado. Codex y Claude mantienen adaptadores específicos para sus protocolos MCP y sesiones. El override solo cambia la persistencia de sesión: permisos y contrato de submission siguen viniendo del planner.

La reanudación usa `ResumeBackendRegistry` separado: un backend puede aportar `command(session_id) -> ResumeCommand` e inyectarse en retención. La composición de la aplicación crea los comandos reanudables instalados y entrega a retención una función de entorno basada en un snapshot explícito. Esa función permite solo las credenciales del CLI reanudado; retención y `ResumeBackendRegistry` no leen el entorno del proceso ni conocen credenciales de otros proveedores. `CommandCliBackend` no ofrece reanudación: su configuración no genera comandos de sesión implícitos. El lanzamiento de terminales es específico del sistema operativo; el servicio de retención no interpreta flags del CLI.

## Git privado sin vincular el tracker al host

Cada entrada de `repositories` puede declarar `credentials` con `username_env` y `password_env`. Los valores se leen del entorno en la composición, se registran para redacción y se entregan a Git mediante un helper temporal de protocolo de credenciales. No se colocan en la URL ni se heredan en los comandos de tests. La configuración es igual para cualquier host Git que acepte esa autenticación:

```json
"credentials": {
  "username_env": "MY_REPOSITORY_USERNAME",
  "password_env": "MY_REPOSITORY_TOKEN"
}
```

Si se omite el bloque, no se requiere ningún proveedor de credenciales específico de Jira, Bitbucket o GitHub. Se utiliza la configuración normal de Git para el remoto elegido.
