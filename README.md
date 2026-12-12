<p align="center">
  <img src="app/web/ui/frog-agent-mark.png" width="92" alt="">
</p>

<h1 align="center">Frog Agent Platform</h1>

<p align="center"><strong>De una tarea a una pull request con agentes de programación autónomos</strong></p>
<p align="center">Proyecto personal de aprendizaje · Alpha experimental · <a href="LICENSE">MIT</a></p>
<p align="center">
  <a href="docs/guides/alpha-quickstart.md">Instalación</a> ·
  <a href="docs/architecture/estructura-proyecto.md">Arquitectura</a> ·
  <a href="docs/guides/support-matrix.md">Pruebas y límites</a> ·
  <a href="ROADMAP.md">Roadmap</a>
</p>

Empecé Frog para aprender qué hace falta para que un agente de programación pueda trabajar en un repositorio y dejar un cambio que otra persona pueda revisar. Una pregunta acabó dando forma al proyecto **¿qué pasa si la plataforma se reinicia mientras el agente sigue trabajando?**

Frog coordina agentes de línea de comandos, prepara el entorno de trabajo, ejecuta pruebas y conserva los resultados. Desde un panel en React y TypeScript puedes seguir las ejecuciones, revisar evidencias y configurar repositorios. El backend está escrito en Python.

> **Estado del proyecto** · Lo publico para compartir lo que he aprendido y las decisiones que sigo revisando. Hay recorridos probados en entornos reales, otros simulados y combinaciones pendientes de validar. La instalación está pensada para un entorno de desarrollo controlado.

## Una tarea de principio a fin

Imagina que quieres añadir paginación a un endpoint. Creas la tarea desde el tablero o la [API de Frog](docs/guides/native-tasks-api.md), eliges el repositorio y defines qué pruebas deben pasar. También puedes partir de una incidencia de Jira o Linear.

```mermaid
flowchart LR
    A[Tarea] --> B[Preparar repositorio]
    B --> C[Ejecutar agente]
    C --> D[Validar cambios]
    D --> E[Guardar resultados]
    E --> F[Panel de ejecuciones]
    E -->|Según el flujo| G[Pull request]
```

Al terminar puedes revisar qué cambió y qué pruebas se ejecutaron. Si el flujo incluye publicación, Frog puede abrir una PR en GitHub o Bitbucket. También puede [comparar dos revisiones de una demo](docs/guides/demo-evaluation.md) con las mismas pruebas HTTP. La decisión de integrar el cambio queda en manos de quien lo revisa.

## Lo que aprendí construyendo Frog

| Pregunta de diseño | Cómo la abordé |
| --- | --- |
| ¿Qué ocurre si el cliente reenvía una tarea porque perdió la respuesta? | Usé una [clave de idempotencia](app/web/documentation/native-tasks.md) para recuperar la ejecución original sin lanzar un segundo agente. |
| ¿Cómo se recupera el trabajo después de un reinicio? | Separé el estado persistente del proceso que ejecuta la tarea. En una [prueba con Kubernetes](docs/validation/native-tasks-kubernetes-2026-11-02.md) reinicié el servidor y comprobé que retomaba el seguimiento del mismo Job. |
| ¿Cómo se cambia de proveedor sin reescribir el flujo? | Separé los [adaptadores de Jira, Linear, GitHub y Bitbucket](app/integrations/) de la [lógica de ejecución](app/workflows/). |
| ¿Cómo sé qué funciona fuera de los tests? | Documenté qué partes se probaron con servicios reales y cuáles se simularon en la [matriz de soporte](docs/guides/support-matrix.md). |

<details>
<summary>Ver el panel de configuración durante una prueba local</summary>

![Configuración de agentes y credenciales en la interfaz de Frog](docs/validation/media/h5-setup-2026-10-26.png)

</details>

## Probarlo en local

Necesitas Git, Docker con contenedores Linux, Compose v2 y el puerto 8000 libre. Revisa antes las [consideraciones de seguridad](SECURITY.md). La instalación usa el socket de Docker, que da acceso administrativo al host. Utiliza un entorno de confianza y un repositorio de prueba.

```sh
git clone https://github.com/SergioReyesM24/Frog-Agent-Platform.git
cd Frog-Agent-Platform
docker compose up --build -d
docker compose ps
```

Abre [Configuración](http://127.0.0.1:8000/setup). En PowerShell puedes copiar el token de administración al portapapeles con este comando.

```powershell
docker compose exec -T app cat /var/lib/frog/admin-token | Set-Clipboard
```

Sigue la [guía de inicio](docs/guides/alpha-quickstart.md) para conectar el agente y configurar un repositorio. El token de administración, el de la API de tareas y las credenciales del proveedor son independientes. Puedes empezar sin Jira ni Linear.

## Explorar el código

- **Ejecución** · [Agentes](app/agents/), [entornos de ejecución](app/runtime/), [repositorios](app/repositories/) y [revisiones](app/reviews/).
- **Seguimiento** · [API](app/web/), [interfaz](frontend/src/), [persistencia](app/storage/) y [evidencias](app/evidence/).
- **Validación** · [Pruebas automatizadas](tests/), [informes](docs/validation/) y [acciones por repositorio](docs/guides/repository-actions.md).

Para ejecutar las pruebas de la plataforma en Docker, desde la raíz del proyecto usa el siguiente comando.

```sh
docker compose run --build --rm tests
```

Consulta la [documentación completa](docs/README.md) para profundizar en el [uso de Docker en repositorios gestionados](docs/guides/docker-repositories.md), el [despliegue en Kubernetes](docs/guides/kubernetes.md) o la [configuración de instalaciones anteriores](docs/guides/product-configuration.md).

## Contribuir

Si encuentras un fallo, incluye los pasos para reproducirlo y el entorno que usaste. Evita publicar credenciales, registros privados o datos de terceros. Consulta la [guía de contribución](CONTRIBUTING.md) y la [política de seguridad](SECURITY.md).

El código de Frog se distribuye bajo [licencia MIT](LICENSE). Las dependencias y herramientas externas conservan sus [propias licencias](THIRD_PARTY_NOTICES.md).
