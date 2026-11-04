# Guion de locución y sincronización — revisión 5

Frog como plataforma de agentes autónomos. Español de España; misma voz masculina Davefx y velocidad normal de la v3. Texto fonético y tiempos tienen una única fuente en `src/narration.json`, consumida por Python y Remotion.

| Escena | Intervalo | Inicio de voz | Ventana máxima | Texto en pantalla |
| --- | --- | --- | --- | --- |
| 1 | 00:00–00:10 | 00:01.400 | 8,333 s | Agentes autónomos, desde tus tickets. |
| 2 | 00:10–00:22 | 00:10.500 | 11,000 s | Cada ticket pone un agente a trabajar. |
| 3 | 00:22–00:34 | 00:22.500 | 11,000 s | Revisión automática de pull requests. |
| 4 | 00:34–00:46 | 00:34.500 | 11,000 s | Evalúa los cambios en la aplicación. |
| 5 | 00:46–00:56 | 00:46.500 | 8,667 s | Analiza tus repositorios cuando quieras. |
| 6 | 00:56–01:00 | 00:55.333 | 4,167 s | Frog Agent Platform / Automatiza parte de tu flujo de desarrollo. |

1. «Frog es una plataforma de agentes autónomos. Conecta tickets de Jira, Linear o tu sistema de ticketing mediante API».
2. «A partir de cada ticket, Frog pone a trabajar agentes como Codex o Claude para implementar las tareas sobre tus repositorios».
3. «Revisa automáticamente las pull requests de los repositorios configurados, también las de tu equipo, y devuelve hallazgos para mejorar el código».
4. «También puede evaluar sus propios cambios en la aplicación: navega, comprueba los criterios del ticket y entrega un informe con evidencias».
5. «Desde una interfaz sencilla, analiza tus repositorios cuando quieras para detectar código muerto o posibles bugs».
6. «Frog. Automatiza parte de tu flujo de desarrollo».

## Dirección sonora

El cierre de voz empieza durante la transición de marca y usa la misma velocidad normal que el resto. El script usa las grafías fonéticas «Códex», «Clod» y «pul rikuésts» únicamente como entradas al sintetizador; los textos visibles conservan los nombres originales. El motor genera los fonemas `rikwˈests`, evitando la lectura anterior `rekˈests`.

Duraciones de esta revisión: 6,583 / 7,639 / 7,953 / 7,848 / 7,256 / 2,868 segundos. Todas usan escala 1,0 y caben completas en sus ventanas, sin solapamientos. El manifiesto `public/audio/voice-manifest.json` registra las duraciones del render entregado.

Muestra de la escena de revisión: `output/muestra-narrativa-v4.wav`. No se ha realizado una escucha crítica humana.

## Precisión del mensaje

- Jira y Linear se muestran como integraciones propias; otros sistemas se conectan mediante API. No se promete compatibilidad nativa universal con cualquier plataforma de tickets.
- Se muestran PR del agente y del equipo, en repositorios configurados de GitHub/Bitbucket; sin merge ni aprobación automáticos.
- La evaluación navega una aplicación en un entorno configurado y conserva evidencias. No se muestra que Frog despliegue cualquier aplicación automáticamente.
- El análisis se lanza a demanda desde una interfaz ilustrativa, sin ticket ni PR previos. «Posible bug» no se presenta como una certeza sin evidencia.
