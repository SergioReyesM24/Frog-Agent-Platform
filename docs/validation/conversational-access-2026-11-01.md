# Acceso al laboratorio conversacional — 01/11/2026

Solicitud: volver a disponer de Frog y de la aplicación para uso del operador,
incluido EKS. Perfil `frog-dev`, región explícita `eu-west-1`.

La sesión AWS estaba caducada; el propietario la renovó en su terminal. Después
se verificaron identidad y clúster: `frog-dev` seguía **ACTIVE**, con Frog y los dos
despliegues conversacionales READY. El plan Terraform nuevo indicó **No changes**.
No se ejecutó apply, no se recreó EKS y no se modificaron imágenes, configuración,
Secrets ni datos. Los scripts de restauración preparados no se ejecutaron.

Se creó un kubeconfig dedicado bajo `docs_local/conversation-restore-20261101/`,
contexto `frog-conversation-20261101`, sin cambiar el contexto global. Se abrieron
port-forwards con kubeconfig/contexto explícitos:

| Servicio | Acceso local | Comprobación |
|---|---|---|
| Frog | `http://127.0.0.1:8093` | `/api/health`: HTTP 200, status ok |
| Aplicación final | `http://127.0.0.1:8101` | READY, SHA `e72d6ccb4a50e7ab5a732ab83a88fcc97a96f22e` |
| Baseline | `http://127.0.0.1:8100` | READY, SHA `668f90e9aaa3baab3fe96a38c93c0c2cc477bc0d` |

El digest observado del candidato coincide con el aceptado el 31/10:
`sha256:89ccb0b96a79d2371a39f4c423e9099bd4e0bb4b3c8667d67685db9a2ea40bda`.
El informe durable `bcd8d953e30642c6a02b9761c88878b4` sigue disponible en Frog.

Se abrió una sesión nueva en el navegador, se visualizaron tarjetas y chat, y
una pregunta enviada desde el front recibió respuesta real del modelo. Captura,
health y metadata sanitizada de Pods bajo el directorio ignorado de evidencia.
No se repitió la suite completa ni se acredita una nueva evaluación por agente;
es comprobación de disponibilidad y uso de la versión previamente aceptada.

Se dejan EKS, aplicaciones y conexiones locales activos para la revisión del
usuario. Los enlaces loopback funcionan en este ordenador mientras permanezcan
abiertas esas conexiones; no se han creado endpoints públicos.
