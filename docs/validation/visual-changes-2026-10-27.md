# Cambios visuales integrados con el asistente

27/10/2026. Se incorporan los cambios visuales que estaban pendientes en el checkout sobre `5bfae4f`, junto a la configuración simplificada ya cerrada. Se sustituye el antiguo fondo `PointerGlow` por `SignalBand`, con siete filas SVG y segmentos que reaccionan al puntero. Se retira el bloque decorativo inferior de la barra lateral y se regeneran los estáticos desde todas las fuentes actuales.

- Frontend: **21 tests PASS** en cuatro archivos (`npm test`), incluidos seis casos de interacción, reentrada, animación, alineación, movimiento reducido y limpieza de recursos de `SignalBand`.
- TypeScript y Vite: **build PASS** (`npm run build`).
- Navegador Chrome, configuración sintética y HTTP local: siete filas presentes, reacción al puntero, eliminación de segmentos al activar movimiento reducido y ausencia de errores JavaScript: **PASS**. Se inspeccionó la captura clara; se capturó también el tema oscuro. Evidencia privada en `docs_local/visual-combined-{tests,build,browser}.txt` y `docs_local/visual-combined-{light,dark}.png`.
- El test Python que inspeccionaba textualmente el componente eliminado se sustituye por las pruebas de comportamiento de su sucesor; no se rebajan aserciones del asistente.

Sin cambios en backend, credenciales, infraestructura ni Protocols. El servidor de previsualización temporal se cerró después de la revisión. La copia para el propietario debe exportarse desde el commit que incorpora estas fuentes y los estáticos, conservando privados el historial y la configuración operativa.
