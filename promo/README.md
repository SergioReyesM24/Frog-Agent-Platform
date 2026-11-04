# Frog Agent Platform — película de lanzamiento

Proyecto Remotion + React + TypeScript independiente del frontend de Frog.
Composición `FrogLaunch`: **1920 × 1080, 30 FPS, 1800 fotogramas, 60 segundos**.

Revisión 5: Frog se presenta como plataforma de agentes autónomos. Los tickets activan agentes; las PR de los repositorios configurados reciben revisión automática; un agente puede evaluar cambios en una aplicación; los repositorios pueden analizarse a demanda desde una interfaz sencilla. Se conserva la dirección mate y la voz masculina Davefx a velocidad normal, con pronunciación fonética de «pull requests». El cierre hablado y escrito es «Frog. Automatiza parte de tu flujo de desarrollo», sin referencia al tamaño de empresa.

El mensaje distingue Jira/Linear de otros sistemas conectados mediante API. La evaluación se representa sobre una aplicación en un entorno configurado; no implica despliegue, merge o aprobación automáticos. Las escenas son ilustrativas y no representan nuevas integraciones nativas universales.

## Previsualizar

Desde `promo/`, con Node.js 22 y npm:

```powershell
npm ci
npm run studio
```

El audio generado se incluye en el ZIP de entrega. En un checkout nuevo, genera las pistas antes de abrir Studio:

```powershell
npm run audio
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt
npm run voice
```

`voice` usa Python 3.12 y Piper con el modelo `es_ES-davefx-medium`, hablante único. La primera ejecución descarga el modelo a `.cache/voices/`; la síntesis se realiza en CPU local, sin APIs ni pagos. Se usa su velocidad normal (`length_scale=1.0`), retirando la ralentización anterior. «Pull requests» entra al motor como «pul rikuésts»; se comprueba que el fonetizador genera `rikwˈests`. Los WAV están incluidos en el ZIP; no necesitas instalar Piper para previsualizar o renderizar esa entrega. Consulta [VOICE-LICENSE.md](VOICE-LICENSE.md).

En otro sistema puedes copiar los seis WAV de la entrega a `public/audio/`, o desactivar `voice` en los props de Studio. Cada WAV debe respetar la ventana indicada en [GUION.md](GUION.md). La música y los efectos se generan con Node sin servicios externos.

## Renderizar y verificar

```powershell
npm run typecheck
npm run stills
npm run render
npm run verify
```

- Vídeo: `../output/frog-agent-platform.mp4` (H.264, master CRF 16, yuv420p BT.709, AAC 320 kb/s).
- Referencias: `../output/frames/`.
- Metadatos del render: `../output/render-manifest.json`.
- Verificación del MP4: `../output/verification.json`.
- Storyboard extraído del MP4: `../output/storyboard-final.png`.
- Transiciones extraídas del MP4: `../output/qa/transitions.png`.

El render incluye un paso final con FFmpeg que convierte la imagen de Chromium a rango limitado BT.709 y ajusta el relleno AAC a 60,000 segundos. `verify` utiliza FFmpeg/FFprobe incluidos con Remotion para Windows x64 y PowerShell 7 para las hojas de contacto. Comprueba resolución, cadencia, 1800 frames decodificados, duración exacta, formatos y ventanas de voz, y decodifica el archivo completo para detectar errores. Para renderizar sin una pista:

```powershell
npm run render -- --no-voice
npm run render -- --no-music
npm run render -- --no-sfx
```

Para exportar únicamente la mezcla de audio desde la misma composición: `npm run render:audio`. Produce `../output/frog-narration-mix.wav`. Para generar la versión actual completa desde el ZIP: `npm run render`; no requiere los vídeos anteriores.

El primer render descarga Chrome Headless Shell si no está disponible. Tras instalar dependencias y descargarlo, las imágenes, las fuentes y el audio se resuelven localmente.

Para empaquetar código y audio sin incluir dependencias o cachés: `python scripts/package-source.py`. Crea `../output/frog-agent-platform-source.zip`. Los renders y WAV regenerables están ignorados por Git, pero el ZIP incluye los WAV para facilitar la edición en otro equipo.

## Edición

- `src/design.ts`: paleta, tiempos de escenas y curvas de animación.
- `src/narration.json`: texto fonético, inicio y duración máxima de cada frase; compartido por el generador Python y la composición Remotion.
- `src/components.tsx`: nodos, conexiones SVG, tarjetas y elementos del código.
- `src/scenes.tsx`: composición de las seis escenas y cierre tipográfico.
- `src/SceneTransition.tsx`: transformación de paneles en nodos y nuevas composiciones.
- `src/Film.tsx`: trayectoria continua de la señal, cámara, ambiente y sincronización de audio.
- `scripts/voice-neural.py`: selección de voz masculina, comprobación de fonemas y duraciones a partir del guion común.
- `scripts/soundtrack.mjs`: música ambiental y señales sonoras originales.

Toda animación visual depende del frame de Remotion: no hay temporizadores, aleatoriedad ni animaciones CSS basadas en tiempo real. Los diagramas e interfaces son representaciones gráficas del guion, no capturas de una instalación ni evidencia de ejecuciones reales. Los nombres e IDs de tareas son ilustrativos.

No se proporcionó una imagen de referencia ni un logotipo oficial; se utiliza la dirección artística descrita y una composición tipográfica, sin inventar un símbolo corporativo.

## Audio y fuentes

La música y los efectos son síntesis original; no contienen samples de terceros. Se han reducido sus niveles en esta revisión. Las fuentes Inter, Lora y JetBrains Mono se empaquetan desde Fontsource, con licencias SIL Open Font License en sus respectivos paquetes. Los nombres de productos de terceros se muestran como texto. La locución usa un modelo neuronal; sigue siendo síntesis, no una grabación humana.
