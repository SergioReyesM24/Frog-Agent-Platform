# Configuración inicial

## Primer arranque

Con Python y las dependencias instaladas, ejecuta:

```powershell
python -m app setup
```

El repositorio incluye el frontend compilado. Para modificar su fuente React/TypeScript, instala Node.js 20.19+ o 22.12+ y ejecuta `npm ci` y `npm run build` desde `frontend/`.

Abre `http://127.0.0.1:8000` si el navegador no se abre automáticamente. El asistente permite:

1. Seleccionar Codex CLI o Claude Code y verificar que está instalado y autenticado.
2. Activar las integraciones disponibles para polling: Jira para tareas y Bitbucket Data Center para revisiones asignadas.
3. Probar las credenciales contra la URL elegida. Las URLs pueden apuntar a instalaciones privadas, incluidos context paths de Bitbucket Data Center.
4. Definir filtro JQL, etiqueta e intervalo para Jira; además de repositorio Git, rama y carpeta de trabajo.

Las credenciales se guardan en `.env` junto al `config.json` elegido. El fichero está ignorado por Git. `config.json` contiene solo nombres de variables de entorno, configuración funcional y URLs, nunca tokens.

La URL de la API del tablero/forge y la URL Git del repositorio son campos distintos. Por ejemplo, un Bitbucket corporativo puede usar `https://git.empresa.example/bitbucket`, mientras el repositorio de trabajo puede clonarse desde GitHub Enterprise. En repositorios HTTPS privados, se puede proporcionar usuario y token Git; también se aceptan URLs SSH cuando la clave ya está configurada en el sistema.

Al guardar, el asistente muestra el comando de ejecución. Después de cerrar la pantalla de configuración, arranca la plataforma con:

```powershell
python -m app run --config config.json
```

Linear se puede usar para tareas manuales mediante `python -m app <issue-id> --source linear`; su polling continuo todavía no forma parte del arranque. El adaptador GitHub está disponible para revisión, pero aún no hay composición de polling automático desde este servidor. El asistente marca ambas limitaciones y no permite activarlas como automatizaciones.

Para cambiar de CLI o de servicios más adelante, vuelve a ejecutar `python -m app setup --config config.json`.
