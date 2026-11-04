# Película promocional Frog — 1 de noviembre de 2026

## Alcance y procedencia

Proyecto autónomo `promo/`, sin cambios en frontend, control plane, agentes, configuración, persistencia o despliegues. Se implementa el storyboard aportado: seis escenas, señal verde continua, interfaces ilustrativas, revisión humana y cierre tipográfico. No se aportaron imagen de referencia ni logotipo.

Repositorio local: Frog Agent Platform. HEAD al iniciar: `958a97c06406806be7eea15943afc5573535b889`. Árbol con cambios previos de otras tareas; conservados. La película se genera desde código nuevo sin commit bajo `promo/`. No se construyen imágenes Docker ni se utilizan AWS, Kubernetes, credenciales o repositorios remotos.

## Herramientas y ejecución real

- Windows; Node.js `v22.18.0`; npm `10.9.3`.
- Remotion, CLI, bundler y renderer `4.0.539`; React `19.2.0`; TypeScript `5.9.3`.
- Chrome Headless Shell descargado por Remotion: Chrome for Testing `157.0.8080.0`, Windows x64.
- FFmpeg y FFprobe del paquete `@remotion/compositor-win32-x64-msvc`.
- PowerShell 7, System.Speech, voz instalada `Microsoft Laura`, cultura `es-ES`.

Comandos desde `promo/`:

```powershell
npm install --no-fund --no-audit
npm run typecheck
npm run audio
npm run voice
npm run stills
npm run render
npm run verify
python scripts/package-source.py
```

La aceptación es el render real con Chromium y la decodificación del MP4 exportado. Las interfaces del vídeo son gráficos animados; no son capturas reales ni validan ejecuciones de agentes o integraciones de Frog.

## Revisión visual y audio

Se renderizaron fotogramas representativos de las seis escenas. Se revisaron encuadre, textos, código, informe, dashboard y cierre. Las transiciones convierten los contornos de paneles en nodos conectados y después en la siguiente composición. El exportador de verificación extrae del MP4 seis fotogramas principales y cinco muestras de cada una de las cinco transiciones.

La pista de voz usa seis WAV completos: 7,137 / 6,527 / 5,432 / 8,021 / 6,892 / 3,333 segundos. Todos caben en sus ventanas. La última frase usa velocidad TTS 4 para ajustarse al cierre de cuatro segundos. Es una voz sintética local sustituible, no una grabación de un locutor profesional. Música ambiental y efectos originales sintetizados, sin muestras de terceros ni APIs externas. No se ha realizado una escucha crítica humana.

Durante una segunda exportación de stills, Windows devolvió `UNKNOWN` al sobrescribir un PNG anterior. El comando se ajustó para guardar cada sesión de referencias en un directorio nuevo; las pruebas del MP4 extraen evidencias en rutas independientes. Los fotogramas de referencia iniciales se conservan.

## Entregables y verificación

Los resultados regenerables permanecen en `output/`, ignorado por Git salvo su `.gitignore`:

- `frog-agent-platform.mp4`: entrega final.
- `frog-agent-platform-source.zip`: código, lockfile, guion, instrucciones y pistas WAV.
- `render-manifest.json`: composición, props y duración del render.
- `verification.json`: metadatos y comprobaciones del archivo real.
- `storyboard-final.png`, `poster.png` y `qa/transitions.png`: imágenes extraídas del MP4.

Resultado: **PASS**. Resolución 1920 × 1080, 30/1 FPS, 1800 frames decodificados, vídeo/audio/contenedor de 60,000 segundos, H.264 yuv420p BT.709 y audio AAC estéreo 48 kHz. Decodificación completa sin errores y seis locuciones dentro de sus ventanas. `npm run typecheck` pasa; la nueva exportación de 30 stills termina sin errores. Inspección visual final de las seis escenas y 25 muestras de transición extraídas del MP4: sin recortes de texto ni colisiones que impidan la lectura.

El primer MP4 tenía vídeo de 60 segundos y 11 ms extra de padding AAC. Se incorporó un paso reproducible de masterización para limitar el contenedor a 60,000 segundos y convertir el rango completo de Chromium a yuv420p BT.709 limitado. El FFmpeg reducido de Remotion requiere encoders explícitos para la prueba de decodificación; el verificador usa `rawvideo` y `pcm_s16le`. Las muestras se extraen por seek y se montan con System.Drawing, sin depender de filtros opcionales de FFmpeg.

Tamaño final: 18.504.230 bytes. SHA-256 del MP4: `9c3ed53490202eb6d8f490463a0de1a038b9232edeb1545e93a698efebd5f42e`. El render original de Remotion tardó 192,053 s; la masterización se ejecutó después. `render-manifest.json` conserva ese tiempo original y describe el paso de masterización.

## Limpieza y límites

No se arrancan servicios de Frog ni se modifican instalaciones operativas. Chromium se cierra mediante `finally`. Se conservan dependencias locales, código, audio y evidencias para permitir edición y nuevos renders. No hay Protocols nuevos ni modificados. La aprobación estética final y la escucha de la locución corresponden al usuario; no se presenta TTS como locución humana profesional.
