# Borrador de anuncio — no publicado

Frog Agent Platform prepara su primera developer preview self-hosted para equipos técnicos que quieren ejecutar tareas y revisiones con agentes CLI dentro de sus repositorios y workflows. El core usa MIT.

La candidata `0.1.0-alpha.1` incorpora instalación Compose, configuración desde UI sin `.env`, credenciales cifradas y estado durable. La API nativa admite tareas idempotentes sin Jira/Linear; los adaptadores existentes conservan sus capacidades. El workflow determina pruebas y publicación de PR. La demo HTTP controlada permite verificar el SHA y comparar resultados con una suite determinista informativa.

El ensayo nuevo usa Docker Desktop/Windows, SQLite, PostgreSQL y kind local, con datos sintéticos. No atribuirle un onboarding humano de menos de 15 minutos ni una nueva ejecución de modelo alojado. Los goldens anteriores acreditan sus combinaciones concretas; no todas las posibles. No hay planificación de producto, merges automáticos, múltiples réplicas ni SSO/RBAC empresarial.

Antes de anunciar: revisar candidato limpio, derechos/avisos y enlaces públicos, establecer canal privado de seguridad, acordar destino de repositorio/registro, realizar onboarding externo y obtener autorización de publicación. Ningún enlace de piloto privado debe acompañar al anuncio.

Captura de instalación vacía con autenticación y panel de credenciales, inspeccionada visualmente, sin valores reales:

![Asistente de configuración administrada](media/h5-setup-2026-10-26.png)
