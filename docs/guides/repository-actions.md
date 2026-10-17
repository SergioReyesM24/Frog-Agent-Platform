# Acciones por repositorio

Con la plataforma arrancada (`python -m app run --config config.json`), abre `/repositories` y selecciona un repositorio del catálogo `repositories` de la configuración. No se necesita un ticket ni una PR previa. También puede arrancarse una configuración que solo contenga repositorios, sin pollers.

## Analizar y configurar prompts

Las acciones incluyen revisión de código, búsqueda de bugs, detección de código muerto, auditoría de experimentos obsoletos, investigación de tests inestables y optimización de CI. Estas últimas cuatro incorporan los enfoques del artículo [Maintaining software with the GPT-6 family](https://developers.openai.com/blog/maintaining-software-with-the-gpt-6-family): rastrear usos indirectos, reunir pruebas antes de eliminar código, proteger flags operativos y priorizar mejoras de CI según su impacto medible. Cada análisis se ejecuta en un worktree aislado, con acceso de solo lectura, y genera un informe Markdown descargable. El informe registra la revisión Git analizada. No modifica la rama base ni publica ramas o PRs.

Los informes distinguen entre hallazgos verificados y casos que requieren datos de CI, telemetría o configuración remota. Si esos datos no están disponibles para el agente, debe decirlo y no presentar una suposición como evidencia. La búsqueda de tests inestables prioriza causas claras y arreglos simples; la optimización de CI mantiene las comprobaciones y cobertura.

En **Prompts y agentes** se pueden editar la plantilla común, el agente configurado y el tiempo máximo. La opción **Este repositorio** guarda una personalización; **Usar plantilla común** vuelve a heredarla. La plantilla **Correcciones desde un informe** configura el agente que aplica los hallazgos. Los trabajos encolados conservan el prompt que tenían al lanzarlos.

Los informes y ajustes se conservan junto a la configuración, en `data/repository-actions/`. Los workflows y sus logs usan la base de datos existente. Los trabajos en espera se recuperan al reiniciar; los que estaban ejecutándose se marcan interrumpidos. La cola ejecuta una acción manual cada vez. Los pollers mantienen su funcionamiento independiente.

## Generar una PR

Abre un informe completado y pulsa **Generar PR con correcciones**. Esta es una ejecución nueva: parte de la revisión analizada, aplica las correcciones, prepara el entorno de pruebas y ejecuta el perfil de validación configurado para ese repositorio. Solo tras superar las pruebas se hace commit, push y publicación. Si no hay cambios o las pruebas fallan, no se publica una PR.

Las ramas generadas usan el prefijo `codex/`. El publicador crea PRs en borrador en GitHub y PRs abiertas para revisión en Bitbucket Data Center. No realiza merges. Los reintentos de publicación buscan la PR existente por rama y evitan repetir el trabajo del agente si la rama ya se publicó.

GitHub público se reconoce por el remoto. Para GitHub Enterprise o un servidor con un destino distinto puede declararse en la entrada del repositorio:

```json
"pull_request": {
  "provider": "github",
  "api_url": "https://github.example/api/v3",
  "owner": "equipo",
  "repository": "servicio",
  "token_env": "GITHUB_ENTERPRISE_TOKEN"
}
```

Para Bitbucket Data Center se usa `provider: "bitbucket"`, `api_url` con su URL base, `owner` con la clave del proyecto y `repository` con el slug. Si la URL base coincide con la conexión Bitbucket configurada, el remoto permite resolver el proyecto y el slug automáticamente.

Se reutilizan las credenciales del proveedor o las credenciales Git explícitas del repositorio; `token_env` permite elegir un token distinto para GitHub. Los secretos siguen en variables de entorno o en el `.env` cargado por la plataforma. Deben tener permisos para publicar la rama y crear la PR. Si el destino o las credenciales no están configurados, la vista explica el motivo y mantiene disponible el análisis.

La ejecución manual usa el backend CLI de procesos configurado, como las revisiones de PR. El perfil de pruebas respeta la configuración local o Docker del repositorio. La configuración `agent_runner` de workflows completos para tickets no se utiliza en estas acciones.

Contratos de publicación: [GitHub Pull Requests](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request) y [Bitbucket Data Center Pull Requests](https://developer.atlassian.com/server/bitbucket/rest/v814/api-group-pull-requests/).

## Monitorización

El Kanban permite filtrar por repositorio y por **Análisis de repositorios**, además de PRs y tickets. Las identidades `owner/repository` de los proveedores se relacionan con el nombre del catálogo cuando la correspondencia es única. Desde el detalle de una acción se puede volver al informe y consultar sus logs.
