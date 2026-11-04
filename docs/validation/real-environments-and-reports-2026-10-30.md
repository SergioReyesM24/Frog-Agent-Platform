# Aceptación real de entornos, informes y logs — 30/10/2026

## Código y alcance

Checkout base `958a97c06406806be7eea15943afc5573535b889`, con cambios locales sin commit. Se probaron las fuentes modificadas y sus imágenes, no se atribuyen estos resultados al commit limpio. No se publicaron ramas, PRs, comentarios ni tickets.

Repositorio real: `https://github.com/SergioReyesM24/Prueba-codex`, rama `main`, SHA admitido y observado `9888fa87e2606f96e8f43b4121425d2555e1d161`. Agente Codex contra Azure, deployment configurado `gpt-6-luna`. No se interceptó HTTP ni se sustituyó el modelo. La configuración y los datos de aceptación se guardaron aparte de la instalación habitual; se deshabilitaron pollers ajenos. El ensayo local inicial reutilizó la caché Git configurada, con worktrees de aceptación separados; no se editaron archivos de producto de la instalación habitual.

El prompt final pidió ejecutar `git rev-parse HEAD` y leer README y un módulo fuente, con informe Markdown en español, sin editar, ejecutar tests del repositorio ni hacer una auditoría exhaustiva. Los informes identifican `README.md` y `expense_ledger/ledger.py` y coinciden con el SHA fijado. Esto acredita el recorrido del análisis, no una auditoría de bugs completa, correcciones/PR, trackers ni todos los proveedores/CLIs.

## Resultados reales

| Recorrido | Action ID | Estado | Caracteres del informe |
|---|---|---|---|
| local | `3087dc724a83473987309a111cb8df82` | SUCCESS | 1171 |
| docker | `acec5a863081440c9e711ece0f008480` | SUCCESS | 963 |
| compose | `f8e53a61241a479d92a4ab1326ed1bf4` | SUCCESS | 978 |
| eks | `cf7cfa7936ee46fc9f73cceabe5409c7` | SUCCESS | 897 |

- `local`: servidor y Codex en Windows; SQLite propia.
- `docker`: servidor en el host y agente en contenedor Linux real.
- `compose`: control plane y agente en Docker, volumen SQLite del proyecto `frog-real-20261030`.
- `eks`: control plane y Job reales en `frog-dev`, `eu-west-1`; PostgreSQL en la BD de aceptación `frog_acceptance_20261030`, separada de la BD histórica.

En los cuatro recorridos se inició sesión y se lanzó desde Chrome real. Se abrió el informe, se comprobó su renderizado y se descargó Markdown idéntico a la respuesta persistida. Se siguió el enlace del informe a la ejecución, se comprobó que los detalles técnicos estuviesen plegados y se abrieron logs persistidos. La salida contiene progreso más respuesta; el informe contiene solo la respuesta final. También se verificó móvil de 390 px sin desbordamiento del diálogo ni errores JavaScript.

## Fallos encontrados y corregidos

1. El informe se extraía de stdout acumulado. `AgentResult` distingue la respuesta final de la salida; Codex conserva el último mensaje y Claude su resultado final. Los comandos de texto siguen usando stdout; stderr no se convierte en informe vacío.
2. Las acciones remotas no transportaban salida al visor. El worker emite fragmentos `repository_action_output`, validados antes de persistir, con límite de 16.000 caracteres. El visor consulta esos eventos de RunStore después del cleanup. No se añaden tablas ni Protocols ni se representan acciones como tareas.
3. El worker de análisis no activaba la composición de Codex para contenedores. El primer Compose devolvió un texto de bloqueo por Bubblewrap y quedó SUCCESS a nivel de proceso; **no se cuenta como análisis válido**. Se reutiliza `externally_sandboxed=True` y el guard Landlock existente. El análisis real posterior leyó el repositorio. Un probe Docker independiente verificó lectura permitida, escritura del repositorio denegada por el kernel y escritura de home/tmp permitida, sin relajar el aislamiento.
4. El publicador EKS esperaba literalmente `frog-control-plane:dev`, aunque el manifiesto utiliza la versión alpha. Se valida el contenedor `server` y una imagen presente antes de sustituirla, conservando las validaciones de contexto/endpoint. El despliegue real posterior pasó.
5. El catálogo Git del control plane Kubernetes tomaba `cluster-secret-reference` como credencial. Ahora usa las credenciales activas del control plane; las referencias de Secrets permanecen en el contexto del worker. Antes se obtuvo HTTP 502 al descubrir ramas; después se descubrió la rama y se admitió/lanzó el Job real.
6. El informe local enlaza su execution ID durable y el remoto enlaza su runtime execution ID. La vista muestra los datos esenciales y pliega metadata/pasos/actividad; el diagnóstico del proceso queda separado. Se conserva el estado de fallo de la acción actual aunque el worker haya terminado con éxito.

El primer ensayo Docker agotó los 900 segundos configurados en esa instancia temporal. Se conservó como FAILED y se repitió con el presupuesto de runtime corregido a 7200 segundos y un análisis acotado. El ensayo local amplio se canceló desde el botón real de la UI y quedó CANCELLED antes de reiniciar la instancia de aceptación; tampoco se cuenta entre los cuatro informes válidos.

## AWS y operación

AWS CLI `2.37.4`; Terraform `1.16.4`; kubectl `v1.34.1`; EKS `1.34`; Docker Engine `29.1.2`; Compose `v2.40.3-desktop.1`. Codex del host `0.165.0-alpha.1.2`; runner `0.162.1`. Se utilizaron perfil `frog-dev` y región explícita `eu-west-1`; la región del perfil y AGENTS.md quedan fijadas a esa región.

Se comprobó que no había cluster, se revisó un plan actual y se recreó EKS: **37 altas, 1 modificación de ingreso PostgreSQL y 0 bajas**. La IP actual del operador se añadió como `/32` junto a los CIDR anteriores en el tfvars local ignorado. No se restauró state antiguo. Se empleó kubeconfig dedicado y se conservó el contexto global. El acceso sigue por ClusterIP y port-forward loopback, sin Ingress/LoadBalancer público.

Se crearon Secrets sin imprimir valores y una BD de aceptación mediante un Job administrativo propio. Ese Job y su Secret temporal ya se retiraron. Los runners conservan el pool `frog-runners-deny` y NetworkPolicy. En el primer arranque del nodo nuevo se observó un fallo transitorio de sandbox CNI al configurar la política; Kubernetes reintentó y el Pod arrancó sin relajar la política. El Job real terminó y Frog lo eliminó después de importar informe y logs: `frog-runners` quedó sin Jobs ni Pods.

El publicador lee Terraform outputs: no ejecutarlo mientras `terraform apply` mantiene bloqueado el state. ECR utiliza tags inmutables; los intentos de despliegue posteriores usaron tags nuevos. Se conserva la configuración operativa, claves, kubeconfig, planes y logs en ubicaciones ignoradas, no en este informe.

## Regresiones y límites

- Suite dirigida de agentes, acciones locales/remotas y protocolo: 83 PASS y 6 subtests PASS; después del último ajuste de presentación, su regresión específica también PASS.
- Fronteras de arquitectura/Git: 12 PASS, 4 subtests PASS y 1 skip de plataforma.
- Frontend: 60 PASS en 10 archivos y build TypeScript/Vite PASS.
- Guard read-only: pruebas de host con skips Linux esperados, complementadas por el probe real en Docker descrito arriba.
- Mypy de seis módulos afectados: PASS. Ruff conserva tres BLE001 previos en `actions.py` y un TRY004 previo en `remote_action.py`; no se añadieron suppressions ni se debilitó configuración.

No se volvió a acreditar Claude, Bitbucket, publicación de PR/reviews, Jira/Linear, HA ni una auditoría completa. El nuevo evento exige actualizar control plane y runners conjuntamente. Los informes y runtimes históricos que no emitían salida no recuperan logs retroactivamente. La generación de texto por un modelo exige comprobar el alcance declarado del informe; un exit code correcto por sí solo no prueba que haya podido inspeccionar el repositorio.

Las capturas, descargas, respuestas, scripts y JSON de aceptación están en `docs_local/real-validation-20261030/`, excluidos de Git. La guía operativa reproducible está en [entornos reales](../guides/real-environments.md).


## Cierre y artefactos del despliegue

Control plane final: tag `real-20261030-ui`, digest `sha256:40a6dc7357e287741ff0715a1154cde633f1a2edd0ccca8f250ef690a9d199cd`. Runner seleccionado para próximas ejecuciones: tag `real-20261030-final`, digest `sha256:fc2ca700d88717379410c575ac84f81c7b7a1c0beea6e768494f133f5d462340`. El análisis EKS de la tabla utilizó `real-20261030-git-discovery`, digest `sha256:9c80cae27f5abb1d28cf71aaf71abcc560c16eae56aa5020da997baf74c6cf1c`; los ajustes posteriores fueron la presentación del estado y la retirada de una etiqueta fija incorrecta de «Entorno local».

Tras sustituir el Pod del control plane y activar la configuración final, se reabrieron por HTTP real el informe y sus logs en PostgreSQL. El registro EKS conserva SUCCESS, cleanup confirmado y 12 eventos durables (5 de salida). Se repitieron descarga, detalle móvil, ausencia de la etiqueta incorrecta y captura con tema oscuro, sin errores JS. Esto acredita la lectura posterior a reinicio; no se provocó recuperación de un Job activo porque el análisis ya había terminado.

Al cierre, el Deployment EKS está 1/1 Ready y `frog-runners` no tiene Jobs/Pods. Se detuvieron los dos servidores temporales del host y se retiraron contenedores/red del proyecto Compose propio; su volumen `frog-real-20261030_frog-data` se conserva. El despliegue EKS, sus imágenes y la BD de aceptación se mantienen disponibles para revisión, junto con el port-forward loopback `8093:8000`. No se ejecutó destroy ni se eliminaron recursos compartidos. El contexto Kubernetes global permaneció intacto.

Se revisó el diff y se comprobó que los archivos entregables modificados/nuevos no contienen los valores de secretos configurados. No se añadieron ni modificaron Protocols. El historial de estos análisis se conserva en Repositorios y sus enlaces durables; esta aceptación no amplía la reconstrucción del Kanban de acciones remotas tras reiniciar el control plane.
