# Ensayo externo de onboarding H5-06

Pendiente de una persona ajena al desarrollo. No usar un subagente como sustituto ni declarar el objetivo de 15 minutos cumplido por un smoke automatizado. Ejecutar en un host de prueba autorizado, con Docker Desktop/Compose y un repositorio demo donde la persona pueda revisar y retirar los cambios. La candidata está identificada en el [informe H5](../validation/h5-local-2026-10-26.md); no hace falta publicar el repositorio para ensayar su copia local.

Registrar versión/manifest, sistema operativo y Docker/Compose, fecha y rol de la persona (sin datos personales innecesarios). Medir por separado:

1. Preparación total: Docker/red, descarga/build, permisos Git/forge, acceso al modelo y elección del repo demo. Registrar costes/esperas, instalación extra y ayuda recibida.
2. Desde requisitos y credenciales disponibles: seguir el [quickstart](alpha-quickstart.md), entrar en `/setup`, comprobar conexiones, configurar repo/tests, guardar y pulsar Empezar/Aplicar cambios sin tareas en curso. No crear `.env` ni instalar Python/Node/BD/frontend en el host.
3. Crear una tarea pequeña con criterio de aceptación claro y pruebas, usando la API nativa o un tracker ya autorizado. Guardar la clave idempotente. Medir hasta la primera PR revisable; conservar errores, intentos, intervenciones y tiempo de cada ayuda. Si falla o solo produce resultado sin PR, registrar ese resultado.
4. Revisar el SHA final y pruebas independientemente antes de aceptar. Registrar URL de PR en evidencia privada, resultado, tiempo y fricciones; no atribuir merge automático. Cancelar pendientes y retirar ramas/contenedores/datos solo bajo la responsabilidad del operador. Conservar lo necesario para reproducir el fallo.

Objetivo: menos de 15 minutos en el tramo 2–3 una vez disponibles los requisitos; reportar también el total y el número/tipo de intervenciones. Una sola persona y tarea es evidencia inicial, no una estimación estadística ni validación empresarial. Nunca copiar tokens, archivos de clave, `.env`, cookies o logs sin sanitizar al informe. El propietario revisa el resultado antes de publicación; H6 necesita además repositorios corporativos, responsables y alcance acordados.
