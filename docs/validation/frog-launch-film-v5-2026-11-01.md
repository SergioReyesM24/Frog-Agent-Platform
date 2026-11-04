# Vídeo Frog v5 — cierre sin referencia al tamaño de empresa

Fecha: 1 de noviembre de 2026. El usuario pide quitar «empresas grandes y pequeñas» del cierre. Se sustituye únicamente la última frase por «Frog. Automatiza parte de tu flujo de desarrollo», coincidiendo con el texto que ya aparecía en pantalla.

Se actualizan `src/narration.json`, el guion y README. Se sintetiza solo `voice-6.wav` con la misma voz Davefx y parámetros: escala 1,0, noise 0,6, noise_w 0,75, volumen 0,8. Nueva duración: 2,868 s, dentro de su ventana de 4,167 s. Las cinco primeras pistas se comparan byte a byte con el ZIP v4 y son idénticas. El audio y manifiesto anteriores del cierre se conservan en `output/revisions/v4/`.

Ejecución real: síntesis local Piper, mezcla con `npm run render:audio`, incorporación mediante FFmpeg copiando el flujo de vídeo v4 y codificando la nueva mezcla a AAC. Los hashes de todos los paquetes de vídeo v4/v5 son idénticos. No se modifica la imagen ni se recodifica el vídeo. El generador habitual `npm run voice` sigue reconstruyendo la locución completa a partir del guion actualizado.

HEAD: `958a97c06406806be7eea15943afc5573535b889`, árbol modificado con cambios previos conservados. Node.js 22.18.0, Remotion 4.0.539, Python 3.12.10, Piper 1.8.0 y FFmpeg n7.1. Solo afecta al artefacto promocional; no se arranca ni cambia Frog, persistencia, agentes, Docker, Kubernetes o AWS. No se añaden ni modifican Protocols.

Resultado **PASS**: `npm run typecheck`, comparación de paquetes de vídeo, comparación de los primeros cinco WAV, `npm run verify` sobre el MP4 real y ZIP con fuente/audio actualizados. El archivo conserva 1920 × 1080, 30 FPS, 1800 fotogramas y 60,000 s; decodificación completa sin errores y frases sin cortes ni solapamientos. Se conserva v4 y se entrega también un enlace nuevo `frog-agent-platform-v5.mp4`.

MP4 final: 16.852.799 bytes; SHA-256 `eb5935cf62346ececea0e90f6bbc7bec47c1638c1a69e2dc5aaf98a3170b8d5d`. El cambio no implica una nueva validación de integraciones o entornos del producto; las imágenes ilustrativas son las ya revisadas en v4.
