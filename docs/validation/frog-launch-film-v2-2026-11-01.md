# Película Frog — revisión visual y voz, 1 de noviembre de 2026

## Solicitud y alcance

El usuario pidió reducir el predominio del verde, combinarlo con negro y otros colores, eliminar brillos y adoptar una estética menos futurista. Eligió una voz masculina, cálida y pausada. Se modifica únicamente el proyecto promocional `promo/` y sus entregables; no cambia el comportamiento de Frog ni sus despliegues.

HEAD: `958a97c06406806be7eea15943afc5573535b889`, con árbol modificado, incluyendo cambios previos ajenos a esta pieza. No se crea un commit. No se usan Docker, Kubernetes, AWS, agentes, bases de datos ni credenciales. La ejecución real afectada es el render Remotion/Chromium y la exportación MP4.

## Cambios

- Fondo negro `#101112`, tarjetas grafito `#202225`, texto marfil `#EEEAE2`, azul grisáceo `#91A5BD` y arena `#C5B590`. Verde salvia `#79B38D` para el avance y estados.
- Superficies mate, sin halos, reflejos, partículas ambientales, degradados o luces difusas. Se conserva una sombra neutra ligera para separar tarjetas. Menos perspectiva, nodos planos y títulos Lora de aspecto editorial.
- Voz Windows retirada; Piper neuronal `es_ES-sharvard-medium`, hablante masculino `M` / 0, sintetizado localmente. Piper `1.8.0`, ONNX Runtime `1.31.1`, Python `3.12.10`. Síntesis con `length_scale=1.24` en las seis frases, sin aceleración del cierre. Modelo SHA-256 `40febfb1679c69a4505ff311dc136e121e3419a13a290ef264fdf43ddedd0fb1`.
- Locución final adelantada a 55,333 s para dejar más espacio. Duraciones completas: 5,840 / 6,258 / 5,259 / 7,988 / 6,107 / 3,773 s. La escena 5 termina antes del inicio de la última frase.
- Música y efectos originales a menor volumen. Muestra de voz aislada disponible para valorar la nueva síntesis.

Procedencia del modelo y atribución del corpus en `promo/VOICE-LICENSE.md`. La voz continúa siendo síntesis; no se presenta como locutor humano ni como clonación de una persona.

## Ejecución y comprobaciones

Node.js `22.18.0`, npm `10.9.3`, Remotion `4.0.539`, Chrome Headless Shell `157.0.8080.0`, FFmpeg `n7.1` incluido con Remotion. Se añade Lora `5.3.0` con licencia OFL.

Comandos ejecutados desde la raíz o `promo/`, según corresponda:

```powershell
python -m venv promo/.venv
promo/.venv/Scripts/python.exe -m pip install piper-tts
npm install --save-exact @fontsource/lora@5.3.0 --no-audit --no-fund
npm run voice
npm run typecheck
npm run stills
npm run render
npm run verify
python scripts/package-source.py
```

La primera invocación del script npm de voz usaba barras de ruta incompatibles con cmd.exe. Se corrigió el comando, se ejecutó correctamente y se generaron los seis WAV. Dependencias y modelos quedan aislados en `.venv/` y `.cache/`, ignorados y excluidos del ZIP.

Se revisaron fotogramas de la nueva dirección visual, incluyendo tarea, código, pruebas y cierre. Se exportaron 30 referencias. La verificación final comprueba 1920 × 1080, 30 FPS, 1800 frames, duración exacta del vídeo/audio/contenedor, H.264 yuv420p BT.709, AAC y decodificación completa sin errores. Extrae seis escenas y 25 muestras de transición del MP4 final.

Resultado final: **PASS** en TypeScript, exportación de 30 stills y verificación del MP4 completo. Vídeo, audio y contenedor duran 60,000 segundos. Se inspeccionaron las hojas finales de seis escenas y 25 transiciones extraídas del MP4. ZIP validado (31 archivos, seis locuciones, sin modelos, entornos Python ni dependencias instaladas). Render y masterización: 133,393 s. Tamaño del MP4: 14.841.185 bytes. SHA-256: `5d380e5f5d2dd27ff2572aba220fdab68c0c668960decea9888f9a451d8c3dfc`.

## Conservación y límites

La primera versión y sus pistas se conservan en `output/revisions/v1/`. La segunda entrega se ofrece también con sufijo `-v2` para distinguirla del enlace anterior. Código editable, audio, atribución, guion y scripts se incluyen en el ZIP; el motor y modelo de voz se descargan aparte al regenerar.

No hay Protocols nuevos o modificados. No se ha realizado una escucha crítica humana; la calidad subjetiva de la nueva voz se puede valorar con la muestra aislada. No se ha validado una instalación real de Frog porque este cambio afecta a una pieza promocional, no al producto.
