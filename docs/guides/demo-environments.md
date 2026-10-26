# Identificar un entorno demo listo (H3)

Requisitos: Python y dependencias de Frog instaladas, Git y puertos loopback disponibles. No hace falta Docker, AWS, agentes ni credenciales. El flujo observa una aplicación aportada; no evalúa su comportamiento (H4).

## Evidencia automática reproducible

Desde la raíz de un checkout que contenga este cambio:

```powershell
python -m scripts.validate_h3_local
```

El comando resuelve HEAD una vez, crea un worktree detached temporal, ejecuta **el archivo de la demo de ese SHA**, observa readiness/SHA por HTTP real y comprueba reapertura de BD, replay del mismo intento, SHA discordante, caducidad, checkout modificado y timeout con el proceso detenido. Emite JSON con SHA, snapshots y resultados; elimina proceso, worktree y BD temporal. El SHA impreso permite repetir con `--revision <SHA completo>`. Sus assertions deben estar habilitadas: no usar Python `-O`. Las pruebas de fallos de persistencia, destinos rechazados y resultados tardíos están en `tests/test_environments.py`.

## Operación manual y recuperación

1. Elige un commit candidato inmutable y crea un worktree detached limpio. En PowerShell, desde la raíz de Frog:

```powershell
$sha = git rev-parse HEAD
git worktree add --detach ../frog-h3-demo $sha
python ../frog-h3-demo/examples/h3-demo/server.py --port 8765 --ready-after 2
```

La consola mantiene la demo activa. El SHA anunciado se calcula desde su checkout, sin usar un argumento con el valor esperado. El disparador es el operador, no Frog ni una pipeline. TTL de observación no mata esta aplicación.

2. En otra consola, desde la raíz de Frog, crea `docs_local/h3-request.json` (directorio local ignorado) con tu SHA completo y un responsable real:

```powershell
$sha = git rev-parse HEAD
New-Item -ItemType Directory -Force docs_local | Out-Null
@{
  repository = 'Frog-Agent-Platform/examples/h3-demo'
  expected_sha = $sha
  endpoint = 'http://127.0.0.1:8765/deployment'
  cleanup_owner = 'operador-local: detener demo y retirar worktree'
  timeout_seconds = 30
  ttl_seconds = 300
} | ConvertTo-Json | Set-Content -Encoding utf8NoBOM docs_local/h3-request.json
python -m app.environments --database data/runs.db --id demo-attempt-1 --request docs_local/h3-request.json --wait
```

La salida incluye solicitud, estado durable, SHA observado y fechas Unix UTC. Retorno 0 significa READY; retorno 1 significa PREPARING sin `--wait` o un estado terminal. La admisión invalida produce un error y no un resultado acreditado. No pongas secretos en nombres, ID ni JSON: esta demo no los requiere. La configuración general de Frog conserva el mecanismo actual; esto no implementa configuración desde UI ni H5.

3. Para recuperar tras cerrar el observador, repetir una petición o volver a verificar:

```powershell
python -m app.environments --database data/runs.db --id demo-attempt-1 --wait
```

Conservar BD e ID conserva SHA, timeout y TTL. El comando vuelve a verificar READY y materializa caducidad. No arranca otra demo. Cambiar el request con el mismo ID se rechaza; después de timeout, fallo o caducidad, decide explícitamente si procede **otro ID**. Nunca interpretes una fila READY leída directamente de SQL como disponibilidad vigente.

4. El operador declarado limpia la demo, incluso si falló el observador: Ctrl+C en su consola y, después, `git worktree remove ../frog-h3-demo`. Frog no borra recursos ajenos. El harness automático sí retira lo que él mismo creó; tras una terminación forzosa, comprueba su proceso local y `git worktree list` antes de retirar únicamente sus recursos temporales.

## Para un cliente diferente

Antes de implementar otra integración, aportar: repositorio y origen del commit candidato, disparador y propietario del despliegue, endpoint de readiness y evidencia independiente de revisión desplegada, comportamiento cuando cambia una rama, autenticación mínima, destinos/red permitidos, TTL/timeout y propietario/comprobante de limpieza. Indicar si Frog observa o dispara la pipeline y cómo se adopta un despliegue tras una confirmación perdida. No inventar un proveedor universal ni compartir credenciales de despliegue con runners/evaluadores.

Detalles de estados, límites de confianza y recuperación: [arquitectura H3](../architecture/demo-environments.md).
