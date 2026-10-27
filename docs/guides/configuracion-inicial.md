# Configuración inicial

## Primer arranque

Con Python y las dependencias instaladas, ejecuta:

```powershell
python -m app run
```

El repositorio incluye el frontend compilado. Para modificar su fuente React/TypeScript, instala Node.js 20.19+ o 22.12+ y ejecuta `npm ci` y `npm run build` desde `frontend/`.

Abre `http://127.0.0.1:8000` si el navegador no se abre automáticamente. El asistente permite:

1. Seleccionar Codex CLI o Claude Code. Para Codex, elegir OpenAI o Azure OpenAI; Azure prueba el deployment con una solicitud breve.
2. Activar Jira o Linear para tareas, y Bitbucket Data Center o GitHub para revisiones.
3. Probar las credenciales contra la URL elegida. Las URLs pueden apuntar a instalaciones privadas, incluidos context paths de Bitbucket Data Center.
4. Cargar proyectos de Jira o equipos/proyectos de Linear y asociarlos a sus repositorios. El JQL de Jira se genera automáticamente al elegir ese modo; los filtros personalizados se conservan en opciones avanzadas. La etiqueta de activación indica qué tickets ejecutar.

Al leer repositorios de GitHub o Bitbucket, los nuevos aparecen sin marcar y se conservan las selecciones existentes entre los repositorios descubiertos. Busca por nombre o proyecto y usa **Seleccionar resultados** o **Quitar selección de resultados** para actuar sobre todas las coincidencias, aunque solo se muestren las primeras 50. **Quitar toda la selección** también desmarca los repositorios ocultos por el filtro. Estas selecciones determinan qué repositorios reciben revisiones de PR; los repositorios accesibles siguen disponibles en el catálogo para análisis manuales.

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

En instalaciones nuevas, la configuración y las credenciales cifradas se guardan en la base de datos, sin `.env` ni `config.json`. En modo legacy explícito se conservan esos archivos: el JSON contiene referencias y el `.env` local contiene los valores. Consulta [administración y migración](product-configuration.md).

La URL de la API del tablero/forge y la URL Git del repositorio son campos distintos. Por ejemplo, un Bitbucket corporativo puede usar `https://git.empresa.example/bitbucket`, mientras el repositorio de trabajo puede clonarse desde GitHub Enterprise. En repositorios HTTPS privados, se puede proporcionar usuario y token Git; también se aceptan URLs SSH cuando la clave ya está configurada en el sistema.

Guarda y pulsa **Empezar**. Frog pasa al servicio operativo en el mismo proceso. En los arranques posteriores basta con:

```powershell
python -m app run --config config.json
```

Linear consulta el team (y proyecto opcional) configurado y procesa una sola vez cada issue que tenga la etiqueta de activación. GitHub consulta las PR abiertas del repositorio con una solicitud de revisión para el usuario del token; ejecuta el workflow común en un worktree aislado y vuelve a revisar cambios de código o comentarios humanos nuevos. Si una review falla, el sondeo consume ese disparador y no repite la misma review en cada ciclo: GitHub requiere un cambio en los SHA base/head o un comentario humano nuevo; Bitbucket requiere resolver de nuevo el comentario generado «solicitar otra revisión». Los cursores locales también evitan repetir issues y revisiones sin cambios.

El token de GitHub necesita leer el repositorio y publicar comentarios de revisión; la prueba de conexión solo verifica identidad y acceso de lectura, sin escribir en la PR. El repo de Git configurado debe corresponder con `owner/repository` y permitir clonar el commit de la PR.

Para cambiar de CLI o servicios, abre `/setup` en el servicio que ya está funcionando. Entra directamente en la sección que necesites; las conexiones guardadas no necesitan comprobarse de nuevo si sus datos no cambian. Guarda y pulsa **Aplicar cambios** sin reiniciar la aplicación; si hay tareas en curso se esperará a que terminen. `python -m app setup --config config.json` se conserva como acceso explícito de administración, pero no es necesario un segundo comando para empezar.
