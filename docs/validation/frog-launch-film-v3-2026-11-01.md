# Narración Frog v3 — 1 de noviembre de 2026

## Solicitud y ejecución

El usuario señaló una pronunciación incorrecta de «pull request» y una dicción demasiado pausada y robótica. Se sustituye Sharvard por otra voz masculina de español de España, Piper `es_ES-davefx-medium`, con velocidad normal `length_scale=1.0`. Se eliminan comas innecesarias en las frases. La calidad subjetiva del timbre queda pendiente de la valoración del usuario; no se presenta síntesis como grabación humana.

No se modifican las imágenes ni el comportamiento de Frog. Se renderiza únicamente la mezcla de audio con la composición real de Remotion y se incorpora al MP4 v2 mediante copia del flujo de vídeo, sin recodificarlo. Se comparan los hashes SHA-256 de todos los paquetes de vídeo para verificar igualdad exacta.

HEAD `958a97c06406806be7eea15943afc5573535b889`, árbol modificado con cambios previos conservados. Windows, Node.js 22.18.0, Remotion 4.0.539, Python 3.12.10, Piper 1.8.0, ONNX Runtime 1.31.1 y FFmpeg n7.1. Backend afectado: render promocional local. Sin control plane, agentes, persistencia, Docker, Kubernetes ni AWS; no se usan credenciales ni servicios de síntesis externos.

## Pronunciación

El fonetizador del modelo se ejecutó sobre las grafías originales y la nueva entrada. «Pull requests» / «pul requests» producía una secuencia equivalente a `rekˈests`; «pul rikuésts» produce `rikwˈests`, con vocal inicial /i/, sonido /kw/ y acento en /e/. El script de voz verifica esta secuencia antes de sintetizar. Los textos visibles permanecen escritos correctamente como «Pull request».

Modelo SHA-256: `6658b03b1a6c316ee4c265a9896abc1393353c2d9e1bca7d66c2c442e222a917`. La ficha del modelo identifica el dataset como CC0; procedencia y enlace en `promo/VOICE-LICENSE.md`. El modelo y las dependencias se conservan localmente, excluidos del ZIP.

Duraciones medidas: 5,166 / 6,165 / 4,296 / 7,036 / 4,563 / 3,030 segundos. Las seis frases usan escala 1,0 y caben completas en sus ventanas; no hay aceleración del cierre. La muestra aislada `output/muestra-pronunciacion-v3.wav` contiene la frase de pruebas con «pull requests» para valorar articulación y ritmo. No se ha realizado una escucha crítica humana.

## Comandos y resultados

Desde `promo/`:

```powershell
npm run voice
npm run update-audio
npm run verify
npm run typecheck
python scripts/package-source.py
```

`update-audio` utiliza el modo `audio` de `scripts/render.mjs`, que evalúa las pistas y volúmenes de `Film` sin duplicar el conocimiento de mezcla o sincronización. El render completo sigue disponible mediante `npm run render`.

Se verifica el MP4 real con FFprobe, decodificación completa y comparación de los paquetes de vídeo de v2/v3. El archivo canónico y `frog-agent-platform-v3.mp4` contienen la nueva mezcla; v2 y sus pistas se conservan por separado. No hay Protocols nuevos o modificados.

Resultado: **PASS** en verificación del MP4 (1920 × 1080, 30 FPS, 1800 frames, 60,000 s, H.264 yuv420p + AAC y decodificación sin errores), TypeScript, comparación exacta de paquetes de vídeo y validación del ZIP con las seis locuciones Davefx. Tamaño final: 14.910.621 bytes. SHA-256: `ab67d22289e6b273e47ec1c2b9184b3c4b1a92b5b23b0581134fe370a39dfe1d`.
