# Changelog

Todos los cambios relevantes de SYSPCC se registran aquí. Formato [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y versionado [SemVer](https://semver.org/lang/es/). El detalle de cada ticket está en `TICKETS.md` y en su PR. Proceso: `docs/09_Flujo_Git_y_Releases.md`.

## [Sin publicar]

## [1.2.1] - 2026-12-30

Correcciones detectadas al preparar la capacitación de Almacén y Logística (SYSPCC-050). Sin migraciones.

### Corregido
- Logística (Coordinador, Supervisor y Jefe) ya puede registrar un proveedor con «+ Nuevo» al agregar una cotización; antes el sistema respondía «Error al crear proveedor» salvo para un administrador. Editar y eliminar proveedores sigue reservado al administrador (SYSPCC-050).
- Al registrar un proveedor con un RUC repetido o mal escrito, el aviso dice cuál es el problema (SYSPCC-050).
- La lista de proveedores de la cotización muestra todos los proveedores registrados; antes solo los primeros 20 (SYSPCC-050).
- Los paneles y ventanas del almacén y de Recursos Humanos («Gestionar» en RQ Pendientes, anular un traslado, crear un almacén, entre otros) cubren toda la ventana; antes quedaban recortados al contenido de la página y había que desplazarse dentro de ellos (SYSPCC-050).
- El panel «Gestionar» de RQ Pendientes muestra el proyecto o departamento y el nombre de quien pidió el requerimiento; antes mostraba «—» y un número (SYSPCC-050).
- «Unidades en stock», en el Dashboard del almacén y en la cabecera de Inventario, muestra el stock real; antes sumaba los movimientos y difería cuando había stock sin movimiento que lo respaldara (SYSPCC-050).

### Seguridad
- El RUC de un proveedor se valida en el servidor (11 dígitos) y el alta deja registro de quién la hizo (SYSPCC-050).

## [1.2.0] - 2026-12-29

Multi-almacén: un almacén por obra además del Almacén Central, cada almacenero con el suyo, y traslados entre almacenes (SYSPCC-043 a SYSPCC-048).

### Agregado
- Almacén: entidad Almacén (Central, de proyecto, de oficina e histórico de obra); stock, movimientos, vales, despachos e importaciones quedan enlazados a su almacén. Primera etapa (base) del multi-almacén (SYSPCC-043).
- Comando `sync_warehouse_fk` para asignar almacén a las filas que no lo tengan; corre en el predeploy (SYSPCC-043).
- Almacén: selector del almacén en la cabecera de `/almacen`. Quien tiene uno solo ve su nombre; quien tiene varios elige, y Logística puede además consultar «Todos los almacenes». Para registrar siempre hay que elegir uno concreto (SYSPCC-045).
- Pantalla `/almacen/almacenes`, solo para el Jefe Logístico: crear el almacén de obra de un proyecto, renombrarlo, desactivarlo (solo sin stock) y reactivarlo (SYSPCC-045).
- Comando `assign_legacy_site_warehouse` para pasar el stock y los movimientos del almacén de obra histórico al almacén de un proyecto, con simulación previa (`--dry-run`) (SYSPCC-045).
- Almacén de obra (y demás almacenes distintos del Central): ubicación libre y opcional por ítem, de hasta 60 caracteres (por ejemplo «Estante 3»). La registra quien opera ese almacén, en la columna «Ubicación» de Inventario o al registrar un Ingreso; dejar vacía la casilla de Inventario la borra, y en Ingreso vacía no cambia la actual (SYSPCC-046).
- Búsqueda por ubicación en el inventario de esos almacenes, y la ubicación a la vista en Ingreso, Salida y Kardex (SYSPCC-046).
- El Kardex con «Todos los almacenes» y los exportes a Excel de inventario y resumen de movimiento incorporan el almacén (SYSPCC-046).
- Traslados entre almacenes (menú «Traslados», `/almacen/traslados`), en dos pasos: el almacén de origen envía el material, que sale de su stock con guía `GR-`, y el de destino confirma la recepción contando lo que llegó. Mientras tanto queda «En tránsito»: no está en ningún almacén. Se puede enviar al Almacén Central o a un almacén de obra, y la recepción es una sola (SYSPCC-047).
- Recepción con diferencia: se puede recibir menos de lo enviado (nunca más), con una nota obligatoria. El Jefe o el Supervisor Logístico la concilia: «Devolver al origen» (lo que faltó vuelve a su stock) o «Dar de baja». Debe ser una persona distinta de quien envió o recibió el traslado (SYSPCC-047).
- Anulación de un traslado en tránsito, con motivo, por quien opera el origen o el Jefe Logístico: lo enviado vuelve al stock del origen y no se borra nada (SYSPCC-047).
- «Guía de traslado» en PDF, con origen, destino, ítems, cantidades y firmas de quien entrega, transporta y recibe; la puede descargar también el destino (SYSPCC-047).
- Historial de traslados con filtros y búsqueda, vista «Diferencias por conciliar» para Logística y exporte a Excel de ambos, con quién hizo cada paso y lo dado de baja (SYSPCC-047).
- Kardex, Movimientos, Resumen y sus exportes identifican los envíos, recepciones, anulaciones y devoluciones de traslados, con su número y el otro almacén (SYSPCC-047).
- Contadores de traslados por recibir y enviados en tránsito en el Dashboard del almacén, aviso de unidades con diferencia por conciliar y contador en el menú (SYSPCC-047).
- Despachos de requerimientos al almacén de obra, **apagado por defecto**: el Jefe Logístico lo enciende obra por obra en «Almacenes» con «Recibir aquí los despachos de requerimientos». Desde entonces, lo que el Almacén Central entrega para un requerimiento de Operaciones de esa obra (por tandas, desde Salida o con el despacho del flujo) viaja como traslado con la misma guía `GR-`, y el almacenero de obra confirma lo que llegó en «Traslados» › «Por recibir» (SYSPCC-048).
- Lo recibido queda como stock del almacén de obra y su entrega al trabajador se registra como un egreso de ese almacén (SYSPCC-048).
- El traslado y el requerimiento se muestran enlazados: las pantallas de entrega avisan antes de enviar, el detalle del requerimiento lista sus traslados y la revisión de stock de Logística muestra, a título informativo, el stock del almacén de la obra (SYSPCC-048).

### Cambiado
- Panel de administración (`/mgmt-panel/`): hay una sección Almacenes sin alta ni borrado; código, clase, proyecto y departamento no se editan. En stock, movimientos y despachos ya enlazados tampoco se editan los campos que determinan su almacén, y en el stock tampoco el ítem (SYSPCC-043).
- El stock del Almacén Central es uno solo: un movimiento del Central con proyecto descuenta del stock común (SYSPCC-043).
- Borrar un departamento que tiene un almacén responde 409 (`RESOURCE_IN_USE`) (SYSPCC-043).
- Cada almacenero ve y opera solo su almacén: el de Obra, el almacén del proyecto que tiene asignado; el del Central, solo el Central. Logística (Coordinador, Supervisor y Jefe) los ve y opera todos. Sin almacén se muestra «Sin almacén asignado» y el almacenero de obra solo puede confirmar recepciones en «RQ Pendientes» (SYSPCC-045).
- Enviar un proyecto en un movimiento ya no crea un almacén: los crea el Jefe Logístico (SYSPCC-045).
- Solo en el Almacén Central: importar Excel, picking y entregas de RQ, alertas de stock mínimo, ubicaciones por pabellón y piso, y transferencia interna entre pisos (SYSPCC-045).
- Entregar material a un trabajador lo hace el almacenero de ese almacén; Logística no entrega a personas (SYSPCC-045).
- El catálogo es común: editar o eliminar un ítem, o crearlo con stock mínimo, queda para Almacén Central y Logística (SYSPCC-045).
- Movimientos ya no tiene los filtros Central / Obra / Oficina: se muestra el almacén elegido en la cabecera (SYSPCC-045).
- Vales en pantalla y PDF muestran el nombre de su almacén; el exporte de Movimientos pone ese nombre en la columna «Almacén». La ubicación de obra no se imprime en el vale (SYSPCC-046).
- Los PDF de los almacenes distintos del Central se suben a `Documentos/SYSPCC-Almacen/Almacenes/<código>/`. Los ya subidos no se mueven (SYSPCC-046).
- El Almacén Central no cambia su forma de trabajar: ubicaciones por pabellón, sección y nivel, su vale y su carpeta de OneDrive son los de siempre. Sus exportes solo añaden la columna del almacén (SYSPCC-046).
- La importación de Excel, que es solo del Almacén Central, rechaza un libro exportado desde otro almacén y lo explica en la vista previa, para que su stock no se cargue por error al Central (SYSPCC-046).
- El material que llega de otro almacén se recibe en «Traslados» › «Por recibir», no en Ingreso. El origen de ingreso «Transferencia entrante» pasa a llamarse «Transferencia interna (entre pisos)» y solo está disponible en el Almacén Central. La «Transferencia interna» entre pisos del Central no cambia (SYSPCC-047).
- Una salida no puede tener otro almacén como destino: para eso se registra un traslado (SYSPCC-047).
- No se puede desactivar un almacén con traslados en tránsito (SYSPCC-047).
- Los indicadores de ingresos y egresos de hoy del Dashboard ya no cuentan los traslados (SYSPCC-047).
- Con el interruptor encendido, una entrega se puede anular solo mientras su traslado siga en tránsito (se anulan juntos y el stock vuelve al Central); una vez recibida en obra ya no se anula. Ese traslado no se anula desde «Traslados» (SYSPCC-048).
- Al conciliar un faltante de un traslado de requerimiento con «Devolver al origen», la cantidad vuelve a quedar pendiente de entrega solo si el requerimiento aún admite entregas (en stock o con calidad aprobada). Si ya fue despachado o avanzó, o si se elige «Dar de baja», sigue figurando como entregado. La conciliación queda en el historial del requerimiento (SYSPCC-048).
- Los flujos de requerimientos no cambian: la confirmación de recepción en obra del flujo no exige ni reemplaza la recepción del traslado. Con el interruptor apagado, en requerimientos de Administración o en una obra sin almacén activo, se entrega como hasta ahora (SYSPCC-048).

### Corregido
- Un carácter de control en una observación ya no rompe los exportes a Excel: se quita al exportar (SYSPCC-047).
- Dependencias: `kombu` queda fijado en 5.6.2. La 5.7.0 exige redis-py 6.1 o superior y, con `redis==5.2.1`, Celery no podía conectarse a Redis: una imagen construida de nuevo habría dejado sin tareas en segundo plano a producción (SYSPCC-044).

### Seguridad
- El alcance por almacén lo comprueba el servidor en consultas, exportaciones, vales, PDF y registros: pedir un almacén ajeno se rechaza, y sin rol o sin proyecto no se ve nada (SYSPCC-045).
- El correo de stock bajo escapa la descripción y el código de los ítems (SYSPCC-045).
- Pendiente de decisión: el módulo de requerimientos sigue mostrando el stock del Almacén Central a quien arma o consulta un RQ, también al almacenero de obra (SYSPCC-045).

### Notas de despliegue
- Cada Almacén de Obra necesita su proyecto asignado en `/sistema` y el Jefe Logístico debe crear el almacén de cada proyecto; sin eso no verá stock ni podrá registrar. Si hay stock en el almacén de obra histórico, asignarlo con `assign_legacy_site_warehouse`. Tras desplegar, recargar las pestañas abiertas: con la versión anterior en caché, Movimientos y el Vale muestran error. Detalle en `docs/08_Guia_Despliegue_DigitalOcean.md`, "Versiones con pasos propios de despliegue" (SYSPCC-045).
- Antes: diagnóstico SQL de solo lectura y respaldo; desplegar fuera de horario y sin importaciones en curso. Después: correr `sync_warehouse_fk` a mano. La suma de filas repetidas no se deshace con el rollback. Detalle en `docs/08_Guia_Despliegue_DigitalOcean.md`, "Versiones con pasos propios de despliegue" (SYSPCC-043).
- La ubicación libre y los documentos por almacén no añaden pasos ni migraciones (SYSPCC-046).
- Traslados: la migración `warehouse.0017` solo añade tablas e índices y la aplica el predeploy. **El rollback es solo de imagen: nunca revertir a `0016` si ya se crearon traslados.** Detalle en `docs/08_Guia_Despliegue_DigitalOcean.md`, "Versiones con pasos propios de despliegue" (SYSPCC-047).
- Despachos al almacén de obra: la migración `warehouse.0018` añade una columna con valor por defecto en la base. **No encender el interruptor durante el despliegue**, y antes de volver a una imagen anterior cerrar los traslados de requerimientos. Detalle en `docs/08_Guia_Despliegue_DigitalOcean.md`, "Versiones con pasos propios de despliegue" (SYSPCC-048).

## [1.1.0] - 2026-11-02

### Agregado
- Almacén: N° de guía automático `GR-AAAA-NNNNNN` en toda salida (Salida, entregas de EPP, ajustes, entregas de Picking y despacho automático), impreso en el PDF; correlativo único por año, sin duplicados ni saltos (SYSPCC-041).
- Salida: selector opcional de RQ pendientes por entregar; una salida vinculada cuenta como entrega del RQ y actualiza el Master de RQ (SYSPCC-041).

### Cambiado
- Salida y Picking ya no piden N° de vale ni guía escritos a mano; los vales físicos históricos y la importación del Excel se conservan (SYSPCC-041).
- El filtro y el indicador «Egresos sin vale» excluyen las salidas con guía automática (SYSPCC-041).

### Seguridad
- Límite de salidas por usuario, protección contra salidas duplicadas por doble envío y rechazo de vales que imitan una guía (SYSPCC-041).

### Corregido
- Kardex y vales sin consultas repetidas por fila (N+1) (SYSPCC-041).

## [1.0.0] - 2026-10-30

Primera versión en producción (DigitalOcean App Platform). Reúne SYSPCC-001 a SYSPCC-040. Desde esta versión producción se despliega solo desde `main`.

### Agregado
- Requerimientos (RQ) con los flujos de gerencia Operaciones y Administración (WorkflowEngine, 5 fases), aprobaciones por rol, cotizaciones, órdenes de compra, recepción con control de calidad y ciclo de reclamo a proveedor.
- Almacén de EPP: catálogo, ubicaciones `{Pabellón}{Sección}-{Nivel}`, ingresos y egresos, kardex, entregas de EPP con vale, importación del libro Excel en dos pasos, despacho con stock real y entregas parciales por RQ (SYSPCC-025, 028, 029, 032).
- Vínculo de ítems de RQ con el catálogo del almacén y disponibilidad de stock para logística (SYSPCC-026).
- Master de RQ: seguimiento por ítem con exportación a Excel (SYSPCC-030).
- RR. HH.: contratos desde plantillas Word y análisis masivo de CVs con Claude (SYSPCC-022, 023).
- Administración del Sistema para superusuarios: usuarios, roles y proyectos (SYSPCC-018); tema claro/oscuro (SYSPCC-020); módulo de pasajes y soporte TI.
- Despliegue en DigitalOcean App Platform con PostgreSQL y Valkey gestionados, Spaces privados y opción Optimizada (SYSPCC-024, 033, 035).
- CI en GitHub Actions (pytest contra PostgreSQL 16, migraciones, lint, Vitest y build) y flujo GitFlow con releases versionadas (SYSPCC-037, 038).

### Eliminado
- Demo de capa gratuita en Render, Supabase y Vercel (settings, blueprint, proxy y guía); producción vive solo en DigitalOcean (SYSPCC-039).

### Corregido
- Documentos de RR. HH.: la lista ya no vuelve a la página 1 si se cambia de página antes de que corra el buscador (SYSPCC-037).
- Sesión: la renovación lee el refresh token de la cookie HttpOnly; ya no expulsa al login a los 15 minutos ni al recargar la página (SYSPCC-034).
- "Guardar Borrador" guarda el RQ como borrador en vez de enviarlo (SYSPCC-031).
- Control de acceso, concurrencia, idempotencia y manejo de errores (SYSPCC-006 a 013, 015 a 017).

### Rendimiento
- Carga inicial del frontend de 2,3 MB a 362 KB: módulos bajo demanda y ExcelJS solo al exportar (SYSPCC-036).

### Seguridad
- El login ya no trae precargada la contraseña de los usuarios demo (SYSPCC-036).
- CSRF double-submit en la autenticación por cookie, tokens de OneDrive cifrados en reposo y sin credenciales en el repositorio (SYSPCC-015 a 017).

[Sin publicar]: https://github.com/pccpegit/SYSPCCLOG/compare/v1.2.1...develop
[1.2.1]: https://github.com/pccpegit/SYSPCCLOG/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/pccpegit/SYSPCCLOG/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/pccpegit/SYSPCCLOG/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/pccpegit/SYSPCCLOG/releases/tag/v1.0.0
