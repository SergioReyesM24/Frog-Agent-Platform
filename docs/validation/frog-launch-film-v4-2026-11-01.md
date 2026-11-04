# Frog, plataforma de agentes autónomos — vídeo v4, 1 de noviembre de 2026

## Encargo y precisión del mensaje

Reorientación solicitada por el usuario: agentes autónomos a partir de tickets, revisión automática de PR, evaluación de los propios cambios sobre aplicaciones, análisis de bugs/código muerto a demanda y público de empresas grandes y pequeñas. Se conserva la estética mate y la voz Davefx de la v3.

Se consultaron `AGENTS.md`, el runbook de entornos reales, arquitectura de evaluación con navegador/API nativa y guías de evaluaciones de cambios, acciones de repositorio, API nativa y matriz de soporte. Las afirmaciones del guion se acotan al alcance documentado:

- Jira/Linear y otros sistemas conectados mediante API; no una integración nativa universal con cualquier ticketing.
- Revisión automática de PR en repositorios configurados, incluidas PR del equipo. La pieza identifica GitHub/Bitbucket.
- Un agente puede evaluar una aplicación en un entorno configurado frente a criterios del ticket y producir evidencias. No se muestra despliegue, merge, aprobación ni bucle de corrección automáticos.
- Análisis de repositorio a demanda, desde un panel, sin ticket/PR previa; los bugs se presentan como posibles hallazgos.
- «Empresas grandes y pequeñas» es posicionamiento de audiencia, no certificación de SSO, multitenancy o alta disponibilidad.

## Cambios de la pieza

1. 0–10 s: plataforma de agentes autónomos, fuentes Jira/Linear/API y activación por ticket.
2. 10–22 s: agente trabajando sobre el código del repositorio.
3. 22–34 s: PR del agente y del equipo entran en revisión automática; aparecen comentarios y hallazgos.
4. 34–46 s: agente evaluador navega una aplicación, comprueba un formulario y contrasta tres criterios con evidencias.
5. 46–56 s: análisis manual desde un panel sencillo, con posibles bugs, código sin uso, informe y logs.
6. 56–60 s: cierre «Automatiza parte de tu flujo de desarrollo» y voz dirigida a empresas grandes y pequeñas.

Se retiran las escenas y componentes antiguos que dejaron de usarse. `src/narration.json` concentra textos fonéticos e inicios/ventanas de voz para el sintetizador Python y la composición React. No se añaden Protocols ni fronteras de arquitectura de producto.

## Ejecución real afectada

Solo se modifica el proyecto promocional `promo/`. No se cambia ni se arranca Frog, su base de datos, agentes, pollers o despliegues. Las interfaces son gráficos ilustrativos y no evidencia de ejecuciones reales del producto. No se realizan operaciones AWS, Kubernetes, Docker o de Git remoto.

Código base: HEAD `958a97c06406806be7eea15943afc5573535b889`, con árbol modificado y cambios previos conservados. Versiones: Windows, Node.js 22.18.0, npm 10.9.3, Remotion 4.0.539, React 19.2.0, TypeScript 5.9.3, Chrome Headless Shell 157.0.8080.0, FFmpeg n7.1, Python 3.12.10, Piper 1.8.0 y ONNX Runtime 1.31.1.

Voz `es_ES-davefx-medium`, modelo SHA-256 `6658b03b1a6c316ee4c265a9896abc1393353c2d9e1bca7d66c2c442e222a917`, escala 1,0 en las seis frases. Se conserva la entrada «pul rikuésts» y su comprobación de fonemas `rikwˈests`. Duraciones: 6,583 / 7,639 / 7,953 / 7,848 / 7,256 / 3,634 s; todas completas, dentro de las ventanas y sin solapamientos. Procedencia/licencia en `promo/VOICE-LICENSE.md`. No se ha realizado una escucha crítica humana.

Comandos desde `promo/`:

```powershell
npm run voice
npm run typecheck
npm run stills
npm run render
npm run verify
python scripts/package-source.py
```

Se revisan 30 referencias de escena/transición. El MP4 final se comprueba mediante FFprobe, decodificación completa y extracción de seis escenas y 25 muestras de transición. El verificador también contrasta el texto y las ventanas del manifiesto de voz con el guion común y comprueba que ninguna frase invade la siguiente.

## Resultado final

**PASS**: TypeScript, MP4 real de 1920 × 1080, 30 FPS, 1800 frames, 60,000 segundos en vídeo/audio/contenedor, H.264 yuv420p BT.709 + AAC, decodificación completa sin errores y seis frases completas sin solapamientos. ZIP verificado con guion común y pistas correspondientes, sin modelos, dependencias ni entornos instalados.

Se inspeccionaron las seis escenas y 25 muestras de transición extraídas del MP4 final. El ejemplo de revisión se vincula a la PR #18 de paginación del equipo; la evaluación del formulario mantiene el contexto FRG-128 del agente. El storyboard usa fotogramas donde los informes de evaluación/análisis están completos.

Render y masterización final: 144,778 s. Tamaño del MP4: 16.733.395 bytes. SHA-256: `a60ec140073ef77f2396fca4e9c5ba3a75192505cc60f36745194a0a3d789d8a`.

## Conservación y entregables

Las versiones 1–3 se conservan en sus archivos versionados. Los WAV de v3 y su manifiesto se guardan en `output/revisions/v3/` antes de regenerar la narración. Se ofrece MP4 v4, ZIP editable con audio, guion legible y storyboard extraído del MP4. Modelos, entornos Python, dependencias instaladas y cachés no se empaquetan.
