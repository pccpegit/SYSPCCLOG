import client from './client';

// SYSPCC-045 — las funciones reciben `warehouseId` explícito. Las lecturas lo mandan como
// `?warehouse=<id>` (salvo los documentos pedidos por id) y las escrituras como `warehouse: <id>` en el cuerpo. Sin id (Logística con
// «Todos los almacenes») no se envía nada.
const scoped = (params, warehouseId) =>
  warehouseId == null ? params : { ...params, warehouse: warehouseId };
const readConfig = (params, warehouseId) => {
  const merged = scoped(params, warehouseId);
  return merged === undefined ? undefined : { params: merged };
};
const get = (url, params, warehouseId) => {
  const config = readConfig(params, warehouseId);
  return config ? client.get(url, config) : client.get(url);
};

// ── Almacenes (SYSPCC-045) ────────────────────────────────────────────────────

/** GET /warehouse/scope/ — almacenes accesibles del usuario y el predeterminado. */
export const getWarehouseScope = () => client.get('/warehouse/scope/');

/** GET /warehouse/warehouses/ — paginado, acotado al alcance. */
export const getWarehouses = (params) => client.get('/warehouse/warehouses/', { params });

/** GET /warehouse/warehouses/available-projects/ — proyectos activos sin almacén (Jefe Logístico). */
export const getAvailableProjects = () => client.get('/warehouse/warehouses/available-projects/');

/** POST /warehouse/warehouses/ — `{ project, name? }`. */
export const createWarehouse = (data) => client.post('/warehouse/warehouses/', data);

/** PATCH /warehouse/warehouses/{id}/ — `{ name?, is_active? }`. */
export const updateWarehouse = (id, data) => client.patch(`/warehouse/warehouses/${id}/`, data);

// ── Inventory ─────────────────────────────────────────────────────────────────

/** GET /warehouse/inventory/ — list items with stock levels */
export const getInventory = (params, warehouseId) =>
  client.get('/warehouse/inventory/', { params: scoped(params, warehouseId) });

/**
 * GET /warehouse/inventory/?serial_number= — items with exactly that serial (case-insensitive),
 * paginated. Never call it with an empty serial: the server would not filter (SYSPCC-051).
 */
export const findInventoryBySerial = (serialNumber) =>
  client.get('/warehouse/inventory/', { params: { serial_number: serialNumber } });

/** GET /warehouse/inventory/{id}/ — single item detail */
export const getInventoryItem = (id, warehouseId) =>
  get(`/warehouse/inventory/${id}/`, undefined, warehouseId);

/** POST /warehouse/inventory/ — create new item */
export const createInventoryItem = (data) =>
  client.post('/warehouse/inventory/', data);

/** PUT /warehouse/inventory/{id}/ — update item */
export const updateInventoryItem = (id, data) =>
  client.put(`/warehouse/inventory/${id}/`, data);

/** PATCH /warehouse/inventory/{id}/ — partial update (SYSPCC-025: observation, OC, packing list...) */
export const patchInventoryItem = (id, data) =>
  client.patch(`/warehouse/inventory/${id}/`, data);

/**
 * DELETE /warehouse/inventory/{id}/ — remove a product from the catalog.
 * 204 on success. 409 `item_has_movements` (it has movement history) or `item_linked_to_requests`
 * (request lines still point at it): both carry a Spanish `detail`; see `describeInventoryDeleteError`
 * in utils/almacenErrors.js for the message to show.
 */
export const deleteInventoryItem = (id) =>
  client.delete(`/warehouse/inventory/${id}/`);

/** GET /warehouse/inventory/{id}/kardex/ — movement history for one item */
export const getKardex = (id, params, warehouseId) =>
  client.get(`/warehouse/inventory/${id}/kardex/`, { params: scoped(params, warehouseId) });

/**
 * POST /warehouse/inventory/{id}/set-location/ — ubicación en texto libre de un ítem en un almacén
 * que no es el Central (SYSPCC-046). Máx. 60 caracteres; cadena vacía la borra.
 * 200 `{ inventory, warehouse, location }`.
 */
export const setItemLocation = (id, location, warehouseId) =>
  client.post(`/warehouse/inventory/${id}/set-location/`, scoped({ location }, warehouseId));

/** GET /warehouse/inventory/categories/ — distinct category list */
export const getCategories = () =>
  client.get('/warehouse/inventory/categories/');

/** GET /warehouse/inventory/alerts/ — low-stock alerts */
export const getAlerts = (warehouseId) =>
  get('/warehouse/inventory/alerts/', undefined, warehouseId);

/** GET /warehouse/inventory/summary/ — dashboard KPIs */
export const getSummary = (warehouseId) =>
  get('/warehouse/inventory/summary/', undefined, warehouseId);

// ── Movements ─────────────────────────────────────────────────────────────────

/** GET /warehouse/movements/ — list all movements */
export const getMovements = (params, warehouseId) =>
  client.get('/warehouse/movements/', { params: scoped(params, warehouseId) });

/** POST /warehouse/movements/entry/ — register an entry */
export const registerEntry = (data, warehouseId) =>
  client.post('/warehouse/movements/entry/', scoped(data, warehouseId));

/**
 * POST /warehouse/movements/batch-entry/ — register multiple entries in one request.
 * SYSPCC-046: en un almacén que no es el Central cada línea puede llevar `location` (texto libre,
 * opcional).
 */
export const registerEntryBatch = (data, warehouseId) =>
  client.post('/warehouse/movements/batch-entry/', scoped(data, warehouseId));

/** POST /warehouse/movements/exit/ — register an exit */
export const registerExit = (data, warehouseId) =>
  client.post('/warehouse/movements/exit/', scoped(data, warehouseId));

/** POST /warehouse/movements/batch-exit/ — register multiple exits in one request */
export const registerExitBatch = (data, warehouseId) =>
  client.post('/warehouse/movements/batch-exit/', scoped(data, warehouseId));

/** GET /warehouse/movements/{id}/voucher/ — voucher data for printing */
export const getVoucher = (id) =>
  client.get(`/warehouse/movements/${id}/voucher/`);

/** GET /warehouse/inventory/{id}/recent-movements/ — last 5 movements for an item */
export const getRecentMovements = (id, warehouseId) =>
  get(`/warehouse/inventory/${id}/recent-movements/`, undefined, warehouseId);

// ── Pending RQ requests for warehouse ─────────────────────────────────────

/** GET /warehouse/pending-requests/list/ — RQs pending warehouse action */
export const getPendingRequests = (params) =>
  client.get('/warehouse/pending-requests/list/', { params });

/**
 * GET /warehouse/pending-requests/deliverable/ — RQ pendientes por entregar (SYSPCC-041), para el
 * selector de la pantalla de Salida. Params: `search` (RQ, proyecto, solicitante), `page`, `page_size`.
 * Paginado `{ count, next, previous, results }`; cada fila trae `id`, `rq_number`, `project`,
 * `department`, `requested_by`, `items_pending`, `items_partial`, `items_deliverable`, `percent`.
 */
export const getDeliverableRequests = (params) =>
  client.get('/warehouse/pending-requests/deliverable/', { params });

/** GET /warehouse/pending-requests/count/ — badge count by status */
export const getPendingCount = (params) =>
  client.get('/warehouse/pending-requests/count/', { params });

// ── Picking y entregas parciales de un RQ (SYSPCC-029) ─────────────────────

/**
 * GET /warehouse/pending-requests/{rqId}/picking/ — lista de picking, resumen e historial de
 * entregas. 409 INVALID_STATE si el RQ ya no está en la etapa de almacén.
 */
export const getRqPicking = (rqId) =>
  client.get(`/warehouse/pending-requests/${rqId}/picking/`);

/**
 * POST /warehouse/pending-requests/{rqId}/deliver/ — registra una entrega parcial.
 * `{ lines: [{ request_item_id, quantity }], movement_date?, notes? }` (la guía GR-AAAA-NNNNNN la
 * genera el servidor, SYSPCC-041). 201 `{ delivery, picking }`; `delivery` trae `dispatch_guide_number`,
 * `dispatch_number`, `movement_group_id` y `first_movement_id`. No cambia el estado del RQ.
 */
export const deliverRqItems = (rqId, data) =>
  client.post(`/warehouse/pending-requests/${rqId}/deliver/`, data);

/**
 * POST /warehouse/pending-requests/{rqId}/deliveries/{dispatchId}/reverse/ — anula una entrega.
 * `{ reason, movement_date? }`. 201 `{ delivery, picking }`.
 */
export const reverseRqDelivery = (rqId, dispatchId, data) =>
  client.post(`/warehouse/pending-requests/${rqId}/deliveries/${dispatchId}/reverse/`, data);

// ── OneDrive ─────────────────────────────────────────────────────────────────

/** GET /warehouse/onedrive/status/ — check connection */
export const getOneDriveStatus = () =>
  client.get('/warehouse/onedrive/status/');

/** POST /warehouse/onedrive/connect/ — start device code flow */
export const oneDriveConnect = () =>
  client.post('/warehouse/onedrive/connect/');

/** POST /warehouse/onedrive/poll/ — poll for auth completion */
export const oneDrivePoll = (deviceCode) =>
  client.post('/warehouse/onedrive/poll/', { device_code: deviceCode });

/** POST /warehouse/onedrive/disconnect/ — remove connection */
export const oneDriveDisconnect = () =>
  client.post('/warehouse/onedrive/disconnect/');

// ── SYSPCC-025: ubicaciones, resumen de movimiento, EPP, exportaciones ─────────

/** GET /warehouse/inventory/location-layout/ — pabellones, secciones y niveles del almacén */
export const getLocationLayout = () =>
  client.get('/warehouse/inventory/location-layout/');

/**
 * POST /warehouse/inventory/assign-locations/ — asigna ubicaciones (todo o nada, máx. 300).
 * 400 => `errors: [{ index, field, error }]`.
 */
export const assignLocations = (assignments) =>
  client.post('/warehouse/inventory/assign-locations/', { assignments });

/** GET /warehouse/inventory/movement-summary/ — INV. INICIAL / INGRESOS / EGRESOS / STOCK por ítem */
export const getMovementSummary = (params, warehouseId) =>
  client.get('/warehouse/inventory/movement-summary/', { params: scoped(params, warehouseId) });

/**
 * POST /warehouse/movements/epp-delivery/ — entrega de EPP a un trabajador (exige fecha). Desde
 * SYSPCC-041 el N° de vale ya no se escribe: el servidor genera la guía `internal_guide_number`.
 */
export const registerEppDelivery = (data, warehouseId) =>
  client.post('/warehouse/movements/epp-delivery/', scoped(data, warehouseId));

/** GET /warehouse/personal-lookup/?search= — solo id, nombre, puesto y código de proyecto (mín. 3 letras) */
export const lookupPersonal = (search) =>
  client.get('/warehouse/personal-lookup/', { params: { search } });

/** POST /warehouse/movements/link-personal/ — vincula un destino en texto con un trabajador */
export const linkPersonal = (data) =>
  client.post('/warehouse/movements/link-personal/', data);

// Descargas: devuelven un Blob (se guardan con utils/download.js).
const getBlob = (url, params) => client.get(url, { params, responseType: 'blob' });

/** Excel del inventario con los filtros activos. */
export const exportInventory = (params, warehouseId) =>
  getBlob('/warehouse/inventory/export/', scoped(params, warehouseId));

/** Excel del resumen de movimiento (`include_movements: true` agrega INGRESOS y EGRESOS). */
export const exportMovementSummary = (params, warehouseId) =>
  getBlob('/warehouse/inventory/movement-summary/export/', scoped(params, warehouseId));

/** Excel de movimientos; `layout: 'excel_pcc'` entrega las hojas INGRESOS y EGRESOS de su libro. */
export const exportMovements = (params, warehouseId) =>
  getBlob('/warehouse/movements/export/', scoped(params, warehouseId));

/** PDF del vale de un grupo de movimientos. */
export const downloadGroupPdf = (groupId) =>
  getBlob(`/warehouse/movements/groups/${groupId}/pdf/`);

// ── SYSPCC-047: traslados entre almacenes ────────────────────────────────────

/** GET /warehouse/warehouses/destinations/ — Central y almacenes de obra activos, sin paginar. */
export const getTransferDestinations = () => client.get('/warehouse/warehouses/destinations/');

/** GET /warehouse/transfers/ — paginado; `warehouse` es el almacén respecto del cual se mira. */
export const getTransfers = (params, warehouseId) =>
  client.get('/warehouse/transfers/', { params: scoped(params, warehouseId) });

/** GET /warehouse/transfers/summary/ — `{ incoming_in_transit, outgoing_in_transit, pending_resolution }`. */
export const getTransferSummary = (warehouseId) => get('/warehouse/transfers/summary/', undefined, warehouseId);

export const getTransfer = (id) => client.get(`/warehouse/transfers/${id}/`);

/** GET /warehouse/transfers/export/ — Excel con los mismos filtros y alcance que la lista. */
export const exportTransfers = (params, warehouseId) =>
  getBlob('/warehouse/transfers/export/', scoped(params, warehouseId));

/** «Guía de traslado» en PDF: la alcanzan origen, destino y Logística (el vale del origen, no). */
export const downloadTransferGuide = (id) => getBlob(`/warehouse/transfers/${id}/guide-pdf/`);

/** `{ origin, destination, items: [{ inventory, quantity }], notes?, movement_date? }`. */
export const createTransfer = (data) => client.post('/warehouse/transfers/', data);

/** `{ items: [{ inventory, quantity_received }], note?, reception_date? }` (todas las líneas). */
export const receiveTransfer = (id, data) => client.post(`/warehouse/transfers/${id}/receive/`, data);

export const cancelTransfer = (id, data) => client.post(`/warehouse/transfers/${id}/cancel/`, data);

/** `{ action: 'RETURN_TO_ORIGIN' | 'WRITE_OFF', note }`. */
export const resolveTransferDifference = (id, data) =>
  client.post(`/warehouse/transfers/${id}/resolve-difference/`, data);

// ── SYSPCC-051: loans of tools and equipment ─────────────────────────────────

/**
 * GET /warehouse/tool-loans/ — paginated. Params: `status` (open|closed|overdue|cancelled|all),
 * `kind`, `personal`, `worker_key`, `inventory`, `date` (lent or returned that day),
 * `date_from` / `date_to` (by `loan_date`), `with_returns` (each loan brings `returns[]`),
 * `search`, `page`, `page_size`.
 */
export const getToolLoans = (params, warehouseId) =>
  client.get('/warehouse/tool-loans/', { params: scoped(params, warehouseId) });

/** GET /warehouse/tool-loans/{id}/ — the loan plus `returns[]`. */
export const getToolLoan = (id) => client.get(`/warehouse/tool-loans/${id}/`);

/**
 * POST /warehouse/tool-loans/ — `{ personal | worker_name, worker_position?, kind?, loan_date?,
 * due_date?, request_key, items: [{ inventory_id, quantity, note? }] }`.
 */
export const createToolLoans = (data, warehouseId) =>
  client.post('/warehouse/tool-loans/', scoped(data, warehouseId));

/** POST /warehouse/tool-loans/return/ — `{ returned_on?, items: [{ loan_id, quantity, condition?, note? }] }`. */
export const returnToolLoans = (data, warehouseId) =>
  client.post('/warehouse/tool-loans/return/', scoped(data, warehouseId));

/** POST /warehouse/tool-loans/{id}/cancel/ — `{ reason }`. */
export const cancelToolLoan = (id, data) => client.post(`/warehouse/tool-loans/${id}/cancel/`, data);

/** GET /warehouse/tool-loans/workers/ — paginated `{ worker, open_loans, overdue_loans, oldest_loan_date }`. */
export const getToolLoanWorkers = (params, warehouseId) =>
  client.get('/warehouse/tool-loans/workers/', { params: scoped(params, warehouseId) });

/** GET /warehouse/tool-loans/summary/ — `{ open, overdue, lent_today, returned_today, out_of_service_open }`. */
export const getToolLoanSummary = (warehouseId) =>
  get('/warehouse/tool-loans/summary/', undefined, warehouseId);

// ── SYSPCC-054: unserviceable tools and equipment ────────────────────────────

/**
 * GET /warehouse/out-of-service/ — paginated. Params: `status` (open|resolved|all), `reason`,
 * `resolution`, `inventory`, `search`, `page`, `page_size`. Without warehouse: everything visible.
 */
export const getOutOfService = (params, warehouseId) =>
  client.get('/warehouse/out-of-service/', { params: scoped(params, warehouseId) });

/** GET /warehouse/out-of-service/{id}/. */
export const getOutOfServiceRecord = (id) => client.get(`/warehouse/out-of-service/${id}/`);

/** POST /warehouse/out-of-service/ — `{ inventory_id, quantity, reason, note, reported_on? }`. */
export const createOutOfService = (data, warehouseId) =>
  client.post('/warehouse/out-of-service/', scoped(data, warehouseId));

/** POST /warehouse/out-of-service/{id}/repair/ — `{ quantity?, note }` -> `{ resolved, remaining }`. */
export const repairOutOfService = (id, data) => client.post(`/warehouse/out-of-service/${id}/repair/`, data);

/** POST /warehouse/out-of-service/{id}/write-off/ — `{ quantity?, note }` -> `{ resolved, remaining }`. */
export const writeOffOutOfService = (id, data) => client.post(`/warehouse/out-of-service/${id}/write-off/`, data);
