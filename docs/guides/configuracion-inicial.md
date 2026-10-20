# Configuración inicial

## Primer arranque

Con Python y las dependencias instaladas, ejecuta:

```powershell
python -m app setup
```

El repositorio incluye el frontend compilado. Para modificar su fuente React/TypeScript, instala Node.js 20.19+ o 22.12+ y ejecuta `npm ci` y `npm run build` desde `frontend/`.

Abre `http://127.0.0.1:8000` si el navegador no se abre automáticamente. El asistente permite:

1. Seleccionar Codex CLI o Claude Code. Para Codex, elegir OpenAI o Azure OpenAI; Azure prueba el deployment con una solicitud breve.
2. Activar Jira o Linear para tareas, y Bitbucket Data Center o GitHub para revisiones.
3. Probar las credenciales contra la URL elegida. Las URLs pueden apuntar a instalaciones privadas, incluidos context paths de Bitbucket Data Center.
4. Definir filtro JQL o team/proyecto y etiqueta de activación en Linear; elegir owner/repo para GitHub; y configurar intervalos y repositorio Git.

Cada proyecto Jira que procese tareas debe tener una entrada en `jira_projects` que apunte a una clave de `repositories`. Puede enlazar todo el proyecto a un repo o mapear componentes:

```json
{
  "jira_projects": {
    "ENG": {
      "component_repositories": {
        "Backend API": "backend"
      }
    }
  }
}
```

El valor `backend` es la clave neutral definida bajo `repositories`; puede usar cualquier remoto Git configurado. Las instalaciones antiguas que identificaban un repo por el componente Jira y consultaban Bitbucket deben añadir estos bindings antes de procesar tareas. Ya no se infiere el repositorio ni se buscan ramas en Bitbucket.

Las credenciales se guardan en `.env` junto al `config.json` elegido. El fichero está ignorado por Git. `config.json` contiene solo nombres de variables de entorno, configuración funcional y URLs, nunca tokens. La clave de Azure se guarda como `AZURE_OPENAI_API_KEY`.

La URL de la API del tablero/forge y la URL Git del repositorio son campos distintos. Por ejemplo, un Bitbucket corporativo puede usar `https://git.empresa.example/bitbucket`, mientras el repositorio de trabajo puede clonarse desde GitHub Enterprise. En repositorios HTTPS privados, se puede proporcionar usuario y token Git; también se aceptan URLs SSH cuando la clave ya está configurada en el sistema.

Al guardar, el asistente muestra el comando de ejecución. Después de cerrar la pantalla de configuración, arranca la plataforma con:

```powershell
python -m app run --config config.json
```

Linear consulta el team (y proyecto opcional) configurado y procesa una sola vez cada issue que tenga la etiqueta de activación. GitHub consulta las PR abiertas del repositorio con una solicitud de revisión para el usuario del token; ejecuta el workflow común en un worktree aislado y vuelve a revisar cambios de código o comentarios humanos nuevos. Si una review falla, el sondeo consume ese disparador y no repite la misma review en cada ciclo: GitHub requiere un cambio en los SHA base/head o un comentario humano nuevo; Bitbucket requiere resolver de nuevo el comentario generado «solicitar otra revisión». Los cursores locales también evitan repetir issues y revisiones sin cambios.

El token de GitHub necesita leer el repositorio y publicar comentarios de revisión; la prueba de conexión solo verifica identidad y acceso de lectura, sin escribir en la PR. El repo de Git configurado debe corresponder con `owner/repository` y permitir clonar el commit de la PR.

Para cambiar de CLI o de servicios más adelante, vuelve a ejecutar `python -m app setup --config config.json`.
