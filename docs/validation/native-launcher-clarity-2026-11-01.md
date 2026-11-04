# Claridad de la creación de tareas desactivada — 01/11/2026

## Problema y cambio

El tablero y el detalle de ejecuciones mostraban «Nueva tarea» deshabilitada,
«Pendiente de configurar» y «Configurar API», con un enlace genérico a `/setup`.
En la instalación EKS esa entrada ni siquiera admite el runtime seleccionado:
las tareas nativas siguen limitadas a Docker. No existía una sección independiente
de configuración llamada «API». El aviso confundía esa capacidad con las acciones
de repositorio y la evaluación de PRs, que sí funcionan en EKS.

La composición publica ahora el runtime seleccionado junto a la disponibilidad
existente en la documentación. La interfaz describe el motivo, ofrece
**Ir a Repositorios** y enlaza a **Ver requisitos de activación**. La guía explica
la ruta real «Configuración → Credenciales y configuración avanzada → Ajustes
avanzados → Configuración JSON», los bloques necesarios y la diferencia entre
credencial administrativa, token nativo y sesión de Frog.

El destino usa el ancla estable `/docs#native-task-setup`. La aceptación real
detectó que el fragmento no desplazaba la página cuando el documento llegaba
asíncronamente; se añadió el desplazamiento después del render y su regresión.
No se habilitó la API nativa, cambió el runtime, editó configuración operativa,
amplió el soporte Kubernetes ni se añadieron Protocols.

## Validación

- 34 pruebas Python de documentación y API nativa; Mypy de los cuatro módulos
  Python afectados. Conservan las rutas y autenticación nativas existentes.
- 65 pruebas frontend y compilación TypeScript/Vite. Cubren la explicación para
  Kubernetes, ausencia del enlace engañoso, alternativa a Repositorios, destino
  existente y salto tras carga asíncrona. Son regresiones con fixtures, no prueba
  de una nueva tarea/modelo real.
- Servicio real en EKS `frog-dev`, perfil AWS `frog-dev`, región `eu-west-1`.
  Se verificaron cuenta, estado ACTIVE y endpoint del kubeconfig dedicado antes
  del despliegue; se mantuvo el contexto global y no se ejecutó Terraform.
- Metadata real: `native_enabled=false`, `task_runtime_backend=kubernetes`.
  HTTP 200 del endpoint de salud.
- Navegador contra EKS: aviso nuevo visible, sin «Configurar API» ni un botón de
  creación deshabilitado; captura inspeccionada en presentación estrecha. El
  enlace de requisitos abrió «Antes de empezar», con su título a unos 100 px
  del inicio del viewport después de cargar. Regreso al Kanban e **Ir a
  Repositorios** comprobados; el destino ofrece **Evaluar cambio**.

No se ejecutó otra tarea, modelo o PR para validar este cambio de mensajes y
documentación. El recorrido Docker habilitado mantiene cobertura de regresión;
no se presenta como una nueva aceptación real de admisión en Docker. Tampoco se
declara soporte nativo en EKS por cambiar el texto.

## Fuente, imágenes y evidencia

Base Git `958a97c06406806be7eea15943afc5573535b889`, árbol modificado con trabajo
anterior y este cambio, sin commit/push del repositorio de Frog.

Se reconstruyó `Dockerfile.control-plane` después de compilar el front y se
desplegó la imagen inmutable:
`387229419510.dkr.ecr.eu-west-1.amazonaws.com/frog-control-plane@sha256:0ae69c14a94067062fadb04b954b38c39c5f10803418eb7fe310c689698bc3d6`.
El runner conserva su imagen: la ejecución del agente no cambió. Se conservan
hashes de módulos empaquetados, identidad de imagen, metadata y capturas bajo
`docs_local/native-launcher-clarity-20261101/`, ignorado.

EKS queda disponible en el acceso existente `127.0.0.1:8093`. Se renovó únicamente
el port-forward propio al nuevo Pod; se conservaron datos y workloads existentes.
