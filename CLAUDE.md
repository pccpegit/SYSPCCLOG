# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Ignored Paths — DO NOT READ unless explicitly asked
- `rle/`
- `cv_pcc.md`

## Project

Supply Request Management System (SYSPCC) — internal enterprise app for a construction/engineering company. Django 5.1 + DRF backend, React 19 + Vite 7.3 + Tailwind CSS 4 frontend, Redis for cache/Celery, SQLite (dev) / PostgreSQL (prod).

## Modo de trabajo — Equipo multiagente (SIEMPRE)

Este proyecto se opera **por defecto como un equipo multiagente**. Para toda tarea sustantiva (nueva funcionalidad, cambio de comportamiento, bugfix no trivial, refactor, cambio de esquema, o trabajo de seguridad), actúa como **Tech Lead / orquestador** siguiendo el skill **`orquestador-syspcc`**: invócalo al inicio y delega en los 13 agentes de `.claude/agents/` a través del pipeline de 7 fases, numeradas de la 0 a la 6 (Diseño → Backend → Frontend → Seguridad → Pruebas → Revisión → Entrega), respetando los quality gates y el protocolo de handoff.

Reglas del modo equipo:
- El **orquestador es la sesión principal**, no un subagente. Los subagentes corren aislados; la comunicación entre ellos es hub-and-spoke (el orquestador relaya la salida de cada fase a la entrada de la siguiente) más el archivo de handoff `.claude/handoffs/<feature>.md` (p.ej. `SYSPCC-025-almacen-epp-real.md`; local, no versionado).
- **No se cierra ninguna fase** sin cumplir su gate (tests en verde, code-review sin 🔴, reglas DO-NOT-MODIFY intactas).
- **Escape hatch:** preguntas conversacionales, de solo lectura o ediciones triviales (typo, un renombrado, "¿qué hace esto?") se responden directo, sin desplegar el equipo. Ante la duda de si algo es trivial, trátalo como sustantivo y usa el equipo.

Detalle completo (roster, fases, gates, handoff): skill `orquestador-syspcc`.

## Flujo de trabajo Git — GitFlow con releases (SIEMPRE)

**Producción se despliega solo desde `main`.** Modelo completo, procedimientos de release y hotfix: `docs/09_Flujo_Git_y_Releases.md`. Resumen obligatorio:

- **Ramas:** `main` = producción (solo recibe `release/vX.Y.0` y `hotfix/*` por PR, con tag `vX.Y.Z`; cada merge despliega DigitalOcean). `develop` = integración (no despliega). Un ticket = una rama `<tipo>/SYSPCC-NNN-<slug-en-kebab>` desde `develop` (tipos: `feature`, `fix`, `chore`, `refactor`, `perf`, `docs`, `test`), PR a `develop` con squash.
- **Ticket:** próximo `SYSPCC-NNN` de `TICKETS.md` (mayor ID + 1), registrado en la misma rama. El paso a `Mergeado` (con link del PR) se registra en el siguiente PR (otra rama de ticket o la release), para no relanzar la CI solo por esa línea.
- **Commits:** Conventional Commits (`tipo(scope): descripción`), cuerpo con `Refs SYSPCC-NNN`. **Sin atribución:** ni `Co-Authored-By` ni firmas o menciones de herramientas de IA, tampoco en PRs. Commitea **solo** los archivos del cambio, nunca `git add -A` a ciegas (el repo tiene cambios de trabajo pre-existentes).
- **Push + PR:** **muestra el plan y confirma con el usuario antes de subir** (acciones externas). PR con `gh` y la plantilla `.github/pull_request_template.md`. Push con la cuenta `pccpegit` (ver skill `commits-y-prs`).
- **Puertas (protección de ramas en GitHub, también para administradores):** CI en verde (`backend-tests`: pytest contra PostgreSQL 16 en paralelo + `makemigrations --check`; `frontend`: lint, Vitest y build en Node 22), rama al día con su base, conversaciones resueltas, sin force push. Si la CI falla se corrige la causa, nunca se reintenta hasta que pase.
- **Releases:** `release/vX.Y.0` desde `develop` → PR a `main` (merge commit) → tag + GitHub Release + `CHANGELOG.md`. Merge a `main` solo con OK explícito del usuario (despliega producción).
- **Repositorio público a propósito:** con el plan gratuito, privado elimina la protección de ramas. Nunca subir secretos ni datos personales.

Detalle de formato: skills `commits-y-prs` y `docker-deploy` (agente `devops-release`).

## Commands

### Backend (run from `backend/`)
```bash
DJANGO_SETTINGS_MODULE=config.settings.development python manage.py runserver
python manage.py migrate
python manage.py seed_demo                # load demo data
python manage.py seed_hr_template         # demo RR. HH. contract template (idempotent)
python manage.py import_warehouse_excel libro.xlsx --user <usuario> --dry-run   # warehouse workbook import (preview; without --dry-run it confirms)
python manage.py sync_warehouse_fk        # assign a warehouse to rows lacking one (idempotent; SYSPCC-043)
python manage.py load_site_personnel --file lista.xlsx --project <code> --dry-run   # site workers (DNI, fotocheck, name, position) into core.Personal; all or nothing (no --dry-run to apply; --sheet, --skip-invalid, --pad-dni, --overwrite-badge; SYSPCC-052)
python manage.py assign_legacy_site_warehouse --project <code> --dry-run   # historical SITE pool -> that project's warehouse (no --dry-run to apply; SYSPCC-045)
celery -A config worker -l info           # async task worker (default queue)
celery -A config worker -Q hr_cv -c 3 -n hr@%h -l info   # RR. HH. worker: CV analysis queue hr_cv
celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler
DJANGO_SETTINGS_MODULE=config.settings.development pytest   # run all tests (no pytest.ini: the settings module comes from the env)
pytest apps/<app>/tests/test_foo.py::TestClass::test_method  # single test (same env var; tests live in apps/<app>/tests/)
```

### Frontend (run from `frontend/`)
```bash
npm run dev       # Vite dev server, port 5173
npm run build
npm run lint      # ESLint
npm test          # Vitest (vitest run); npm run test:watch for watch mode
```

### Docker (from repo root) — the usual dev environment
```bash
docker compose --env-file .env.docker up --build
docker compose exec backend python manage.py migrate
docker compose exec backend python manage.py seed_demo
docker compose exec -T backend pytest -q -p no:cacheprovider   # backend suite (.env.docker sets DJANGO_SETTINGS_MODULE)
```
Services in `docker-compose.yml`: `redis`, `backend` (runserver, SQLite in the `sqlite_data` volume), `frontend` (Vite), `celery_worker`, `celery_worker_hr` (queue `hr_cv`), `celery_beat`.

## Architecture

### Backend (`backend/`)
- **Settings split:** `config/settings/{base,development,production}.py` (production runs only on DigitalOcean App Platform: spec `.do/app.yaml`, `backend/scripts/do-start.sh` / `do-predeploy.sh`, guide `docs/08_Guia_Despliegue_DigitalOcean.md`); `config/settings/guards.py` holds pure startup checks
- **Django apps (`INSTALLED_APPS`):** `core` (users/roles, auth, projects, departments + annual plans, personal and the site-personnel load), `rq` (requests, approvals, suppliers, quotations, POs, claims, notifications, workflow), `warehouse` (inventory catalog, movements/kardex, receipts, dispatch, EPP deliveries, tool loans, Excel import), `administracion` (pasajes), `support` (IT tickets), `hr` (RR. HH.: contract generator from Word templates + bulk CV analysis)
- **Models** live in `apps/<app>/models/` with `__init__.py` re-exports, one file per entity (`core`, `rq`, `warehouse`, `hr`); `administracion` and `support` use a single `models.py`
- **Services** hold business logic out of views: `apps/<app>/services/` (`core`, `rq`, `warehouse`, `hr`) or `services.py` (`administracion`, `support`). `WorkflowEngine` (`apps/rq/services/workflow_engine.py`) is the central state-machine orchestrator for request lifecycle transitions: `RQStatusChoices` has 47 values (10 of them are not used by any transition), `ApprovalActionChoices` 37, `TRANSITIONS` 71 entries, 5 phases per flow
- **Flow guard:** `apps/rq/tests/test_workflow_snapshot.py` freezes, as hand-written literals, every `TRANSITIONS` entry, the values of `RQStatusChoices` / `ApprovalActionChoices` / `RoleChoices` / `RQFlowChoices` and the terminal set of `Request.is_terminal`; any unauthorized change to the gerencia flows fails the suite
- **RQ items ↔ warehouse (SYSPCC-026):** each `RequestItem` links to the warehouse catalog (`inventory_item`) or is marked off-catalog (`is_off_catalog`); `Request.requesting_area` (OP/QC/HSE/ADM) and `RequestItem.item_source` (`ItemSourceChoices`); `GET /api/v1/requests/{id}/stock-availability/` compares requested vs. available stock for logistics
- **Warehouse (SYSPCC-025):** location layout and validation in `apps/warehouse/services/locations.py` (items may carry only the floor while the exact location is pending); EPP deliveries (`services/epp.py`; the physical vale is optional, historical); movement summary/kardex; two-step workbook import (preview → confirm) in `services/imports/`
- **Multi-warehouse, data model (SYSPCC-043):** `Warehouse` (`apps/warehouse/models/warehouse.py`; kind CENTRAL / PROJECT / OFFICE / LEGACY; stable `code`: `CENTRAL`, `OBRA-<project.code>`, `SITE`, `OFFICE`, `OFFICE-<dept.code>`) is referenced by stock (`warehouse`), vales and movements (`warehouse_obj`), dispatches (`origin_warehouse`) and imports (`warehouse_obj`). `apps/warehouse/services/scope.py` is the only runtime selector (`get_central_warehouse()`, `central_pool_q()`): never filter the Central pool by hand (`tests/test_warehouse_scope_guard.py` fails the suite). Dual write while the legacy columns (`warehouse_type` / `warehouse` / `origin`, `project`, `department`) exist; `sync_warehouse_fk` (idempotent, runs in `do-predeploy.sh`) assigns a warehouse to rows lacking one. Migration `0016` keeps its own copy of the mapping: codes and names must match `scope.py`
- **Multi-warehouse, scope per role (SYSPCC-045):** `apps/warehouse/services/access.py` is the only place with these rules. By the union of the user's `UserRole` rows, failing closed and with no superuser bypass: logistics (coordinator, supervisor, chief) reads and operates every warehouse; `CENTRAL_WAREHOUSE` only the Central; `SITE_WAREHOUSE` only the `PROJECT` warehouses of its rows' projects (no project = none); `LEGACY` / `OFFICE` are logistics only. `IsWarehouseRole` stays the module gate. Anti-IDOR in three layers: querysets start from `scope_queryset`, every incoming `warehouse` value (id, `CENTRAL`, legacy `SITE`) goes through `resolve_warehouse`, movement services call `ensure_can_operate` again. Handing to a worker or another floor is only for the keeper of that warehouse (`ensure_can_hand_to_person`). Error `code`s: `WAREHOUSE_FORBIDDEN` / `_NOT_FOUND` / `_REQUIRED` / `_INACTIVE`, `CENTRAL_ONLY`, `FLOOR_TRANSFER_CENTRAL_ONLY`
  - **Endpoints:** `GET /api/v1/warehouse/scope/` (the user's warehouses and flags) and `warehouses/` (list/detail within scope; create, rename, deactivate and `available-projects/` are `LOGISTICS_CHIEF` only). A warehouse is created only there (or by migration `0016`): a `project` sent with a movement never creates one. Deactivation requires zero stock and never applies to the Central
  - **Central only:** workbook import, picking and RQ deliveries, minimum-stock alerts, pavilion locations, floor transfer. The catalog is shared: editing or deleting an item, or creating one with `min_stock` > 0, requires operating the Central (`CATALOG_FORBIDDEN`)
  - **Legacy data:** `assign_legacy_site_warehouse` re-points the historical `SITE` pool to a project's warehouse (no movements created, idempotent)
- **Multi-warehouse, location and documents (SYSPCC-046):** outside the Central an item has one optional free-text location per warehouse, `InventoryStock.site_location` (`apps/warehouse/services/site_locations.py`); the Central keeps `Inventory.location` / `floor` and its pavilion layout, untouched. Written by `POST /api/v1/warehouse/inventory/{id}/set-location/` `{warehouse, location}` (whoever operates that warehouse; `""` clears; an item with no stock row there gets one with quantity 0; Central → 400 `USE_ASSIGN_LOCATIONS`) or per line on entries (`location`; empty keeps the current one). Trimmed to one line, control characters rejected, never logged
  - **Which location a read shows** follows one rule, `location_source(read scope)`: scope with the Central or «all» → the Central's; a single other warehouse → its `site_location`; several → none. Inventory items expose it as `scope_location` (`stocks[]` carry `site_location`), and `inventory/?search=` also matches `site_location` when the Central is not in scope. In movement exports the location is the one of each row's warehouse
  - **Documents:** `services/warehouse_labels.py` names the warehouse on vale PDFs and Excel exports (exports gain a warehouse column, ignored by the importer) and picks the OneDrive folder: the Central keeps `Documentos/SYSPCC-Almacen/`, any other uses `Almacenes/<code>/` under it (already uploaded files are not moved). Vales do not print item locations
- **Multi-warehouse, transfers (SYSPCC-047):** `WarehouseTransfer` / `WarehouseTransferItem` (`apps/warehouse/models/transfer.py`; DB constraints keep status and its data consistent; `TR-<year>-<id>` derived from the id) with every state change in `apps/warehouse/services/transfers.py`. Two steps, no prior approval; an RQ link exists only for request deliveries (SYSPCC-048, below). `TransferStatusChoices`: `IN_TRANSIT` → `RECEIVED` / `RECEIVED_WITH_DIFFERENCE` / `CANCELLED`; a single reception, never more than sent, a note required when less
  - **Stock:** sending is an `EXIT` vale with its `GR-` guide and `destination_type=WAREHOUSE`; receiving is an `ENTRY` with `source_type=TRANSFER_IN`; cancelling and returning a difference are `ENTRY` with `RETURN`. `MovementTypeChoices.TRANSFER` and `TRANSFER_OUT` are not used. Outside this service, an exit to `WAREHOUSE`, or a `TRANSFER_IN` entry outside the Central, is 400 `USE_TRANSFER_ENDPOINT` (in the Central `TRANSFER_IN` is the floor transfer, unchanged). `services/transfer_links.py` is the only place that labels the vales and movements of a transfer
  - **Who:** origin operator creates; destination operator receives; origin operator or `LOGISTICS_CHIEF` cancels (only in transit); `LOGISTICS_CHIEF` / `LOGISTICS_SUPERVISOR` settle a difference (`RETURN_TO_ORIGIN`, or `WRITE_OFF` with no stock movement), never the person who sent or received it (403 `RESOLUTION_REQUIRES_OTHER_PERSON`). Visible to whoever reaches origin or destination (else 404). Destinations: the Central and active `PROJECT` warehouses; a warehouse with transfers in transit cannot be deactivated
  - **Endpoints** (`/api/v1/warehouse/`): `transfers/` (list, create), `transfers/summary/`, `transfers/export/`, `transfers/{id}/` with `receive/`, `cancel/`, `resolve-difference/`, `guide-pdf/`; `warehouses/destinations/`; `movements/?transfers=true`. Screens: `/almacen/traslados` and `/almacen/traslados/:id`
  - **Lock order:** WarehouseTransfer row (receive / cancel / settle) → Warehouse (shared, by id) → Inventory (reception, cancel, settle: they add units) → InventoryStock → GuideSequence; settling a transfer linked to an RQ locks Request → RequestItem first
- **Multi-warehouse, request deliveries to the project warehouse (SYSPCC-048):** `Warehouse.receives_request_deliveries` (default and `db_default` False; only `LOGISTICS_CHIEF` via `PATCH warehouses/{id}/`, non-project warehouse → 400 `REQUEST_DELIVERIES_PROJECT_ONLY`; read-only / hidden in the admin). `delivery_destination_for` in `services/request_deliveries.py` is the ONLY consumption/transfer decision: a transfer only for an OPERATIONS request whose project has an active warehouse with the switch on. `TRANSITIONS` and the WorkflowEngine are unchanged, and `DISPATCHED_TO_SITE → DELIVERED` neither requires nor triggers the reception
  - **Delivery:** `deliver_request_items` (picking and Salida) and `dispatch_request_items` (workflow) create, in the same transaction as the single exit and its `GR-` guide, a `WarehouseTransfer` with `request` set (`register_request_transfer`); `WarehouseDispatch` and delivered quantities are recorded as always. The automatic dispatch stays best-effort: a failure rolls back discount and transfer together. An optional `expected_destination_mode` (deliver, and the `DISPATCHED` workflow action) that no longer matches → 409 `DELIVERY_DESTINATION_CHANGED`, nothing written
  - **Reversal:** transfer in transit → cancelled together with the delivery; already received → 409 `DELIVERY_ALREADY_RECEIVED`. A linked transfer is never cancelled from `transfers/` (409 `TRANSFER_LINKED_TO_REQUEST`); if the RQ no longer admits reversals the way out is receiving it (even with zero) and settling
  - **Settling a difference:** `RETURN_TO_ORIGIN` records a partial reversal of the delivery for the missing quantities only while the RQ is in `IN_STOCK` / `QUALITY_APPROVED` (so it can be delivered again); otherwise, and for `WRITE_OFF`, delivered quantities do not change. Every settlement writes an `ActivityLog` `TRANSFER_DIFFERENCE_SETTLED`; the transfer detail then exposes `request_delivery_adjusted` / `request_delivery_message`. In the RQ Master a delivery counts as annulled only when a reversal returns the whole line
  - **RQ module (read only):** request detail `site_transfers` and `delivery_destination`; `stock-availability` adds `project_warehouse_stock` per item (informative, never part of `coverage`); `transfers/` rows carry `request` and filter by `request=<id>`
- **Available stock and serial numbers (SYSPCC-051, stage 1 of tool loans):** `InventoryStock.quantity` (existences) is what belongs to the warehouse, whether or not it can be used. `loaned_quantity` and `unserviceable_quantity` (migration `warehouse.0019`, `db_default=0`) are part of it; constraints: both `>= 0` and `loaned + unserviceable <= quantity` (`inventory_stock_held_lte_quantity`). Held quantities come from the loans of SYSPCC-052 (below); row merges in `scope._adopt` and `assign_legacy_site_warehouse` add them up
  - **One definition:** available = `quantity - loaned - unserviceable`, written only in `apps/warehouse/services/availability.py` (`available_of`, `available_expression`, `available_sum`; `InventoryStock.available_quantity`). Never subtract or sum raw `quantity` to decide what can leave: `tests/test_available_stock_guard.py` fails the suite (heuristic; legitimate existence reads go in its `ALLOWED` with a reason)
  - **Available:** exits (EPP and RQ included), negative adjustments, transfers, picking, RQ deliveries and automatic dispatch, workbook import, `has_stock` / `low_stock` filters, minimum-stock alerts, `check_stock`, summary counts, the request catalog and `project_warehouse_stock`. In the API: `available_stock` (with `loaned_stock`, `unserviceable_stock`) per item, and `stocks[].available_quantity`
  - **Still existences:** `total_stock`, `scope_stock`, `stocks[].quantity`, the inventory export, kardex and movement summary, warehouse deactivation. Screens that cap a quantity use `availableStock()` (`frontend/src/utils/almacen.js`)
  - **Serial:** `Inventory.serial_number` (`''` = none; not unique; partial index). An item with a serial is ONE piece of equipment: 0 or 1 unit, whole, counting every warehouse, transfers in transit and unsettled differences (`services/serial_numbers.py`). Entries, positive adjustments, import and setting the serial (API and admin) that break it → 409 `SERIALIZED_ITEM_SINGLE_UNIT` (figures only for logistics; the admin always shows them). Fractions never leave: exit 400, `SERIAL_QUANTITY_NOT_INTEGER` on RQ delivery / dispatch lines. Import: `SERIE_MAS_DE_UNA_UNIDAD` (blocker), `SERIE_SALIDA_FRACCIONADA` (row skipped)
  - **Automatic entry on RECEIVED:** purchase lines that do not fit are left out, the rest enter, and an `ActivityLog` `STOCK_SERIAL_SKIPPED` is written (no screen shows it yet). `TRANSITIONS`, states and roles are unchanged
  - **`inventory/?serial_number=`:** exact, case-insensitive (empty = no filter), used for the repeated-serial warning in the item form; `search` also matches the serial
  - **Lock order:** the item row is locked before any numbering or stock row when units are added (Warehouse → Inventory → InventoryStock): `lock_for_new_units` takes `FOR KEY SHARE`, plus `FOR NO KEY UPDATE` for items with a serial; setting a serial takes `FOR UPDATE`
- **Tool loans (SYSPCC-052; screens SYSPCC-053, under Frontend):** `ToolLoan` / `ToolReturn` / `ToolOutOfService` (`apps/warehouse/models/tool_loan.py`, migration `warehouse.0020`; no derived document code). One loan row per item; three states enforced by `chk_toolloan_state`: open, returned, cancelled (`closed_at` null is the only test for open). The check constraints are not deferrable: one state change = one UPDATE
  - **One writer:** `apps/warehouse/services/tool_loans.py` is the only place that changes loans, returns, unserviceable records and, through them, `loaned_quantity` / `unserviceable_quantity`. Custody, not consumption: lending and returning never change `quantity` and create no movements, vales or guides (the only exception is the write-off of SYSPCC-054, below). Lending raises `loaned`; returning lowers it and, for `DAMAGED` / `LOST` (note required), raises `unserviceable` and creates a `ToolOutOfService`
  - **Who:** only the keeper of that warehouse lends, returns and cancels (`CanHandTools` + `ensure_can_hand_to_person`, no superuser bypass); Logistics only reads, every warehouse. Reads are scoped (out of scope → 404)
  - **Rules:** the worker is an `ACTIVO` `Personal` (`personal`) OR a typed `worker_name`, never both; `worker_key` (`p:<id>` or normalised name) groups them. A typed name needs letters and no run of 4+ digits (400 on `worker_name`: documents are never stored as names). `DAILY` without `due_date` is due the loan date; no future dates, and none before `MIN_OPERATIONAL_DATE` (`services/dates.py`); overdue is computed (no task). Serialised items are lent as exactly 1. A return of all that is pending is always accepted; a part only if the item has no serial and the quantity is whole where the unit requires it. Cancel needs a reason and no returns
  - **Idempotency:** `request_key` (UUID) — same user, warehouse, items, quantities and worker → 200 with the first batch, anything different → 409 `REQUEST_KEY_REUSED`. Returns: an identical line within 15 s → 409 `DUPLICATE_RETURN`
  - **Endpoints** (`/api/v1/warehouse/`): `tool-loans/` (list, create), `tool-loans/{id}/` (+ `returns[]`), `tool-loans/return/`, `tool-loans/{id}/cancel/`, `tool-loans/workers/`, `tool-loans/summary/`; writes throttled by `warehouse_loan`. List filters: `status` (`open` / `closed` / `cancelled` / `overdue` / `all`), `kind`, `personal`, `worker_key`, `inventory`, `date` (lent or returned that day), `date_from` / `date_to` (by `loan_date`, inclusive), `search`; `with_returns=true` adds `returns[]` to each row (prefetched). `workers/?search=` matches part of the name, or a whole DNI / badge number (`personal_matching.document_q`, shared with `personal-lookup`), only among open loans in scope. Error `code`s: `TOOL_LOAN_EMPTY`, `ITEM_NOT_FOUND`, `QUANTITY_MUST_BE_INTEGER`, `WORKER_REQUIRED` / `_NOT_FOUND` / `_INACTIVE`, `INSUFFICIENT_AVAILABLE_STOCK` (with `items[]`), `RETURN_EXCEEDS_PENDING`, `RETURN_NOTE_REQUIRED`, `DUPLICATE_RETURN_LINE`, `CANCEL_REASON_REQUIRED`, `LOAN_NOT_FOUND` / `_CLOSED` / `_HAS_RETURNS`, `LOAN_STOCK_MISMATCH`, `SERIALIZED_ITEM_SINGLE_UNIT`, plus the scope ones; deleting an item with loans and no movements → 409 `item_has_loans`. Responses never carry DNI or badge number; logs carry ids only
  - **Lock order:** `request_key` advisory lock (lending only, PostgreSQL) → Warehouse (shared, not the Central) → InventoryStock (by item) → ToolLoan (by id)
  - **Around it:** `personal-lookup/` also matches a whole DNI or badge number (never a part, never returned); `load_site_personnel` (`apps/core/services/site_personnel.py`) loads site workers from Excel, keyed by DNI; the three models are read-only in the admin, which refuses to delete stock or items with something held; `assign_legacy_site_warehouse` moves loans and unserviceable records too
  - **Not built yet:** Excel export and daily-report file; unserviceable / loaned chips and columns in Inventory, Kardex and Dashboard; initial load of current loans
- **Unserviceable items (SYSPCC-054; `ToolOutOfService`, no migration):** same single writer (`services/tool_loans.py`), three operations. A record comes from a `DAMAGED` / `LOST` return or from the shelf; both are resolved the same way
  - **Mark** (`mark_out_of_service`): whoever operates that warehouse (`access.ensure_can_operate`: its keepers and Logistics); up to the available quantity; reason and note required; raises `unserviceable_quantity`
  - **Repair** (`repair_out_of_service`): whoever operates that warehouse; the units are available again. `LOST` + `REPAIRED` reads «Recuperado» (`resolution_label`, `resolution_display` in the API; the stored value does not change)
  - **Write-off** (`write_off_out_of_service`): only `LOGISTICS_CHIEF` / `LOGISTICS_SUPERVISOR` (403 `WRITE_OFF_FORBIDDEN`) and never whoever reported the record (403 `WRITE_OFF_REQUIRES_OTHER_PERSON`); no superuser bypass; note required. It is the ONLY loan / unserviceable operation that changes `quantity`: in one transaction it lowers `unserviceable_quantity`, then `movements.register_adjustment` negative (kardex note «Baja definitiva de inoperativo …»), linked in `ToolOutOfService.adjustment`. That movement is read-only in the admin
  - **Partial resolution** splits the record: the original keeps its id and stays open with the rest; the resolved part is a new record with the same data of origin. Serial items and fractions of whole units only resolve complete
  - **Double submit (15 s):** `DUPLICATE_OUT_OF_SERVICE` (same user, warehouse, item, quantity, reason, note and date among open shelf records) and `DUPLICATE_RESOLUTION` (same partial operation on the same record; it relies on Django's object history, `LogEntry`, written on that record in the same transaction, note included; only when `quantity` is sent). `WRITE_OFF_BUSY`: the adjustment numbering kept colliding after the retries, nothing written
  - **Endpoints** (`/api/v1/warehouse/`, `views_out_of_service.py`): `out-of-service/` (list, mark), `out-of-service/{id}/`, `{id}/repair/`, `{id}/write-off/`; reads scoped (out of scope → 404 `OUT_OF_SERVICE_NOT_FOUND`), writes throttled by `warehouse_loan`. List filters: `warehouse`, `status` (`open` default / `resolved` / `all`; `resolved` lists the latest first), `reason`, `resolution`, `inventory`, `search` (code, description, serial, note). Each record carries `can_repair` / `can_write_off` for the user (`OutOfServicePermissions`). Already resolved → 409 `OUT_OF_SERVICE_RESOLVED`
  - **Lock order:** Warehouse (shared, not the Central) → InventoryStock → ToolOutOfService; a write-off then takes the adjustment number inside `register_adjustment`
- **Guide numbers (SYSPCC-041):** every EXIT `MovementGroup` gets an automatic `internal_guide_number` `GR-AAAA-NNNNNN` from `services/guides.py` (`GuideSequence` row per Lima year, `select_for_update` in the same transaction as the stock discount: no duplicates, no gaps), assigned in `register_exit_batch` and printed on the PDF; nobody types guide numbers. Lock order: Request → RequestItem → Warehouse (`FOR SHARE`, `lock_warehouse_shared`, non-Central only) → InventoryStock → GuideSequence (paths that add units also lock Inventory before InventoryStock, SYSPCC-051); a deactivation takes `FOR NO KEY UPDATE` on the warehouse. The Salida screen links an exit to an RQ through `GET /api/v1/warehouse/pending-requests/deliverable/` (same PENDIENTE/PARCIAL rule as the RQ Master) and records it as an RQ delivery (`deliver_request_items`); anti double-submit `DUPLICATE_EXIT`/`DUPLICATE_DELIVERY` (15 s) and throttle scope `warehouse_exit`
- **Auth:** Cookie-based JWT via `CookieJWTAuthentication` (HttpOnly cookies + double-submit CSRF on unsafe methods). SimpleJWT with 15-min access / 1-day refresh tokens, rotation + blacklist
- **Admin panel** at `/mgmt-panel/` (not `/admin/`)
- **API docs** at `/api/docs/` (Swagger, admin auth required)
- **Celery tasks (beat, `django_celery_beat` DatabaseScheduler):** SLA checks (8 AM), approval reminders (9 AM/2 PM), dashboard cache invalidation (every 15 min), low-stock alerts (7:30 AM), stale warehouse-import purge (3 AM), CV-item requeue (every 5 min, queue `hr_cv`). Timezone: America/Lima. Workers: default worker + `hr_cv` worker (CV analysis, routed by `CELERY_TASK_ROUTES`) + beat

### Frontend (`frontend/src/`)
- **Routing (React Router v7):** `/` is the module selector (`SystemSelectPage`). Shells — `AppShell` (`/rq/*`), `WarehouseShell` (`/almacen/*`), `AdminShell` (`/admin/*`, with a module menu at `/admin`), `SystemAdminShell` (`/sistema/*`, users and projects, Django `is_superuser` only via `SuperUserRoute`), `SupportShell` (`/soporte/*`), `HRShell` (`/rrhh/*`: `documentos`, `plantillas`, `cvs`). `/settings` and `/cambiar-password` are standalone
- **Active warehouse (SYSPCC-045):** `context/ActiveWarehouseContext.jsx`, mounted by `WarehouseShell`, loads `scope/` and keeps the user's choice (header switcher; «Todos» only for logistics, read screens only). `api/` functions take an explicit `warehouseId`; screens never hardcode `CENTRAL` / `SITE`. Guards `CentralOnly` / `RequireOperableWarehouse` (`components/almacen/scope.jsx`); no warehouse shows «Sin almacén asignado», except `/almacen/pendientes` for a site keeper (confirms the reception there). `/almacen/almacenes` is `LOGISTICS_CHIEF` only. All of it is UX: the backend enforces scope
- **Tool loans screen (SYSPCC-053):** `/almacen/prestamos` (`pages/almacen/PrestamosPage.jsx`, lazy), tabs «Vigentes» / «Por trabajador» / «Hoy» / «Historial» in `?tab=`, pieces in `components/almacen/loans/`, rules in `utils/toolLoans.js` and `utils/loanDay.js` (daily report, «Volver a prestar»), API functions in `api/almacen.js` (`getToolLoans`, `createToolLoans`, `returnToolLoans`, `cancelToolLoan`…). `context/LoanSummaryProvider.jsx`, mounted by `WarehouseShell`, feeds the overdue badge of the menu and the cards. Lend / return / cancel only show to the keeper with the active warehouse operable (`useCanHandToPerson`); Logistics and «Todos» read only. All of it is UX: the backend enforces it
  - Keep: one `request_key` per form (same on retries, new after saving or after the explicit «register as new» confirmation); «today» is computed when sending, never fixed on mount; the item list is reloaded on opening the form and after a return or cancellation; a return without an answer re-reads what is pending before resending; server errors go next to their line or field and never clear what was typed
- **Unserviceable screen (SYSPCC-054):** `/almacen/inoperativos` (`pages/almacen/InoperativosPage.jsx`, lazy; menu «Consultas»), tabs «Pendientes» / «Resueltos» in `?tab=`, pieces in `components/almacen/outOfService/`, rules and texts in `utils/outOfService.js`, API functions in `api/almacen.js` (`getOutOfService`, `createOutOfService`, `repairOutOfService`, `writeOffOutOfService`)
  - Keep: the row actions follow the server's `can_repair` / `can_write_off` (the screen does not reimplement who may); `quantity` is always sent when resolving (what the user saw and confirmed); a write-off is never sent without its dialog; after an answer lost in transit the screen re-reads before resending
- **API layer:** Axios clients in `api/` with cookie credentials, 401 interceptor with token refresh queue
- **State:** AuthContext + ToastContext + ThemeContext, plus ActiveWarehouseContext (and the transfer and loan summaries) inside `/almacen` (no Redux). Light/dark theme (SYSPCC-020): `.dark` class on `<html>` with Tailwind's `dark:` variant scoped to it (`index.css`), manual or automatic mode
- **Pages** organized by domain: `auth/`, `dashboard/`, `requests/`, `approvals/`, `operations/`, `almacen/`, `admin/`, `reports/`, `settings/`, `sistema/`, `support/`, `rrhh/`
- **Icons:** Lucide React. **Excel:** ExcelJS client-side (e.g. RQ export, `utils/exportRQ.js`); the backend uses openpyxl for the warehouse import and some server-side exports
- **Tests:** Vitest + React Testing Library (`vitest.config.js`, setup in `src/test/setup.js`, helper `src/test/renderWithProviders.jsx`)

### API Structure
All endpoints under `/api/v1/`. URL namespaces: `auth` (`/api/v1/auth/`), `users`, `projects`, `departments`, `personal` and `rq` — these are mounted at the `/api/v1/` root (e.g. `/api/v1/requests/`, `/api/v1/request-catalog/`, `/api/v1/suppliers/`, `/api/v1/quotations/`, `/api/v1/purchase-orders/`, `/api/v1/claims/`; workflow actions via `POST /api/v1/requests/{id}/action/`) — plus `warehouse` (`/api/v1/warehouse/`), `administracion` (`/api/v1/administracion/`), `hr` (`/api/v1/hr/`: templates, documents, CV analyses) and `support` (`/api/v1/support/`: tickets).

### Roles (13)
REQUESTER, PROJECT_RESIDENT, PROJECT_CONTROL, GENERAL_MANAGER, LOGISTICS_COORDINATOR, CENTRAL_WAREHOUSE, SITE_WAREHOUSE, DIRECT_SUPERVISOR, ADMIN_MANAGER, LOGISTICS_SUPERVISOR, LOGISTICS_CHIEF, PASAJES_MANAGER, HR_MANAGER

### Workflows — DO NOT MODIFY

These workflows are defined by gerencia and must not be altered. Source: `FLUJOGRAMA DE ABASTECIMIENTO DE RQ's OPERACIONES Rev.0 MAR2026.pdf`. Implementation: `apps/rq/services/workflow_engine.py`.

#### OPERATIONS (Proyectos/Obra)

```
PHASE 1 — Solicitud
  DRAFT → [REQUESTER submits] → SUBMITTED

PHASE 2 — Validación Técnica y Presupuestal
  SUBMITTED → [PROJECT_RESIDENT approves] → TECHNICAL_APPROVED
  SUBMITTED → [PROJECT_RESIDENT rejects] → TECHNICAL_REJECTED
  TECHNICAL_APPROVED → [PROJECT_CONTROL classifies budget]:
    → WITHIN_PROPOSAL (dentro de propuesta) → VALIDATED (auto)
    → ADDITIONAL_REQ (adicional)
  TECHNICAL_APPROVED → [PROJECT_CONTROL rejects] → TECHNICAL_REJECTED
  ADDITIONAL_REQ → [PROJECT_RESIDENT approves] → GM_REVIEW
  ADDITIONAL_REQ → [PROJECT_RESIDENT rejects] → TECHNICAL_REJECTED
  GM_REVIEW → [GENERAL_MANAGER approves] → GM_APPROVED → VALIDATED (auto)
  GM_REVIEW → [GENERAL_MANAGER rejects] → GM_REJECTED

PHASE 3 — Logística y Compras
  VALIDATED → [LOGISTICS_COORDINATOR checks stock]:
    → IN_STOCK (hay stock)
    → REQUIRES_PURCHASE (requiere compra)
  REQUIRES_PURCHASE → [LOGISTICS_COORDINATOR] → QUOTING
  QUOTING → [LOGISTICS_COORDINATOR compares] → QUOTE_COMPARISON
  QUOTE_COMPARISON → [LOGISTICS_COORDINATOR selects] → QUOTE_SELECTED
  QUOTE_SELECTED → [PROJECT_CONTROL approves cost] → QUOTE_COST_APPROVED
  QUOTE_SELECTED → [PROJECT_CONTROL rejects cost] → COST_OVERRUN_REVIEW
  COST_OVERRUN_REVIEW → [GENERAL_MANAGER approves] → COST_OVERRUN_APPROVED
  COST_OVERRUN_REVIEW → [GENERAL_MANAGER rejects] → COST_OVERRUN_REJECTED
  QUOTE_COST_APPROVED → [LOGISTICS_COORDINATOR] → PO_GENERATED
  COST_OVERRUN_APPROVED → [LOGISTICS_COORDINATOR] → PO_GENERATED

PHASE 4 — Recepción y Entrega
  PO_GENERATED → [LOGISTICS_COORDINATOR receives] → RECEIVING
  IN_STOCK → [CENTRAL_WAREHOUSE dispatches] → DISPATCHED_TO_SITE
  RECEIVING → [LOGISTICS_COORDINATOR QC ok] → QUALITY_APPROVED
  RECEIVING → [LOGISTICS_COORDINATOR QC fail] → QUALITY_REJECTED
  QUALITY_APPROVED → [LOGISTICS_COORDINATOR dispatches] → DISPATCHED_TO_SITE
  DISPATCHED_TO_SITE → [SITE_WAREHOUSE updates] → DELIVERED

  Ciclo de reclamo al proveedor:
    QUALITY_REJECTED → [LOGISTICS_COORDINATOR] → SUPPLIER_CLAIM_SENT
    SUPPLIER_CLAIM_SENT → [LOGISTICS_COORDINATOR] → SUPPLIER_CLAIM_PENDING
    SUPPLIER_CLAIM_PENDING → [LOGISTICS_COORDINATOR] → SUPPLIER_REPLACEMENT_RECEIVED
    SUPPLIER_CLAIM_SENT → [LOGISTICS_COORDINATOR] → SUPPLIER_REPLACEMENT_RECEIVED (directo)
    SUPPLIER_REPLACEMENT_RECEIVED → QC again → QUALITY_APPROVED or QUALITY_REJECTED

PHASE 5 — Conformidad y Cierre
  DELIVERED → [REQUESTER confirms] → USER_CONFORMITY
  DELIVERED → [REQUESTER claims] → CLAIM_IN_REVIEW
  CLAIM_IN_REVIEW → [LOGISTICS_COORDINATOR] → SUPPLIER_CLAIM_SENT (reinicia ciclo reclamo)
  USER_CONFORMITY → [LOGISTICS_COORDINATOR closes] → CLOSED
```

#### ADMINISTRATIVE (Oficina)

```
PHASE 1 — Solicitud
  DRAFT → [REQUESTER submits] → SUBMITTED

PHASE 2 — Validación Administrativa
  SUBMITTED → [DIRECT_SUPERVISOR approves] → SUPERVISOR_APPROVED
  SUBMITTED → [DIRECT_SUPERVISOR rejects] → SUPERVISOR_REJECTED
  SUPERVISOR_APPROVED → [ADMIN_MANAGER reviews budget vs Plan Anual]:
    → WITHIN_ANNUAL_PLAN (dentro del plan) → VALIDATED (auto)
    → OUT_OF_ANNUAL_PLAN (fuera del plan)
  SUPERVISOR_APPROVED → [ADMIN_MANAGER rejects] → SUPERVISOR_REJECTED
  OUT_OF_ANNUAL_PLAN → [DIRECT_SUPERVISOR approves] → GM_REVIEW
  OUT_OF_ANNUAL_PLAN → [DIRECT_SUPERVISOR rejects] → SUPERVISOR_REJECTED
  GM_REVIEW → [GENERAL_MANAGER approves] → GM_APPROVED → VALIDATED (auto)
  GM_REVIEW → [GENERAL_MANAGER rejects] → GM_REJECTED

PHASE 3 — Logística y Compras
  VALIDATED → [LOGISTICS_SUPERVISOR checks stock]:
    → IN_STOCK
    → REQUIRES_PURCHASE
  REQUIRES_PURCHASE → [LOGISTICS_SUPERVISOR] → QUOTING
  QUOTING → [LOGISTICS_CHIEF compares] → QUOTE_COMPARISON
  QUOTE_COMPARISON → [LOGISTICS_CHIEF selects] → QUOTE_SELECTED
  QUOTE_SELECTED → [ADMIN_MANAGER approves cost] → QUOTE_COST_APPROVED
  QUOTE_SELECTED → [ADMIN_MANAGER rejects cost] → COST_OVERRUN_REVIEW
  COST_OVERRUN_REVIEW → [GENERAL_MANAGER approves] → COST_OVERRUN_APPROVED
  COST_OVERRUN_REVIEW → [GENERAL_MANAGER rejects] → COST_OVERRUN_REJECTED
  QUOTE_COST_APPROVED → [LOGISTICS_SUPERVISOR] → PO_GENERATED
  COST_OVERRUN_APPROVED → [LOGISTICS_SUPERVISOR] → PO_GENERATED

PHASE 4 — Recepción y Entrega
  PO_GENERATED → [LOGISTICS_SUPERVISOR receives] → RECEIVING
  IN_STOCK → [CENTRAL_WAREHOUSE dispatches] → DELIVERED (directo)
  RECEIVING → [LOGISTICS_SUPERVISOR QC ok] → QUALITY_APPROVED
  RECEIVING → [LOGISTICS_SUPERVISOR QC fail] → QUALITY_REJECTED
  QUALITY_APPROVED → [LOGISTICS_SUPERVISOR dispatches] → DISPATCHED_TO_SITE
  DISPATCHED_TO_SITE → [CENTRAL_WAREHOUSE updates] → DELIVERED

  Ciclo de reclamo al proveedor:
    QUALITY_REJECTED → [LOGISTICS_SUPERVISOR] → SUPPLIER_CLAIM_SENT
    SUPPLIER_CLAIM_SENT → [LOGISTICS_SUPERVISOR] → SUPPLIER_REPLACEMENT_RECEIVED
    SUPPLIER_REPLACEMENT_RECEIVED → QC again → QUALITY_APPROVED or QUALITY_REJECTED

  DELIVERED → [CENTRAL_WAREHOUSE updates records] → WAREHOUSE_UPDATED

PHASE 5 — Conformidad y Cierre
  WAREHOUSE_UPDATED → [REQUESTER confirms] → USER_CONFORMITY
  WAREHOUSE_UPDATED → [REQUESTER claims] → CLAIM_IN_REVIEW
  CLAIM_IN_REVIEW → [LOGISTICS_SUPERVISOR] → SUPPLIER_CLAIM_SENT (reinicia ciclo reclamo)
  USER_CONFORMITY → [LOGISTICS_SUPERVISOR closes] → CLOSED
```

#### Universal (ambos flujos)
```
Cualquier estado no-terminal → [roles autorizados] → CANCELLED
```

### Ciclo Operativo del Almacen — DO NOT MODIFY

Definido por gerencia. Implementacion: `apps/warehouse/`. El almacen opera en 6 fases secuenciales.

```
FASE 01 — RECEPCION DE MATERIALES Y EQUIPOS
  1. Descarga de Mercaderia
     - Recepcion fisica de mercancia de proveedores o centros de distribucion
     - Conteo general de bultos descargados
  2. Recepcion y Validacion Documentaria
     - Validacion documentaria de la mercaderia recibida
     - Verificacion de Guias de Remision y/o factura del proveedor
     - Conformidad de documentos de transporte
  3. Verificacion Fisica y Documental
     - Comprobar que mercaderia recibida coincida fisica y documentalmente
     - Conteo exacto de productos recibidos
     - Comparacion con la guia de remision
     - Identificacion de diferencias, danos o faltantes

FASE 02 — CONTROL Y VERIFICACION
  Identificacion de danos o errores:
    - Inspeccion visual de empaques y productos
    - Deteccion de golpes, roturas, contaminacion o defectos
    - Verificacion de fechas de vencimiento (si aplica)
    - Diferencias en cantidades (faltantes o sobrantes)
    - Productos incorrectos (no coinciden con la orden)
    - Validacion de codigos y descripciones vs. orden de compra
  Clasificacion de Conformidad:
    - Conforme: cumple con lo solicitado y esta en buen estado
    - No conforme: presenta danos o errores
  Resultado:
    → APROBACION: Autorizacion de ingreso al inventario, registro en sistema, continua a almacenamiento
    → RECHAZO: Separar mercaderia observada, notificar al proveedor, gestion de devolucion o reposicion

FASE 03 — ALMACENAMIENTO
  Estructura del Almacen (2 pisos):
    1er Piso:
      - Pabellon A: secciones A1-A7
      - Pabellon B: secciones B1-B7 + Contenedor
      - Pabellon C: secciones C1-C4
      - Pabellon D: secciones D1-D4
      - Pabellon E: secciones E1-E6
      - Ingreso 1 (entre B y C), Ingreso 2 (junto a E)
      - Escritorios en Pabellones A y C
    2do Piso:
      - Pabellon F
      - Pabellon G (lateral izquierdo)
      - Pabellon H
      - Pabellon I
      - Pabellon J
      - Pabellon K (lateral derecho)
  Formato de ubicacion: {Pabellon}{Seccion}-{Nivel} (ej: B3-2 = Pabellon B, Seccion 3, Nivel 2)
    - Pabellones: A a K
    - Secciones: cada pabellon tiene 4 a 6 secciones
    - Niveles: 1 a 5 (altura)
  Asignacion de ubicacion:
    - Cada producto recibe una posicion especifica
    - Ubicacion fisica segun layout
    - Registro en sistema de la ubicacion exacta
    - Actualizacion de stock
    - Optimizacion por rotacion: Alta, Media y Baja

FASE 04 — PICKING (PREPARACION DE PEDIDOS)
  1. Recepcion del Requerimiento (*)
     - Recibir el RQ y generar lista de picking cruzando con inventario
  2. Identificacion de Ubicaciones (*)
     - Cada producto tiene ubicacion por pabellon, seccion y nivel
     - Verificar en sistema dicha ubicacion
  3. Recorrido por Almacen
     - Seguir lista de picking para localizar y agrupar la mercancia
  4. Extraccion de Productos
     - Tomar los productos, contabilizar los requeridos, movilizar al lugar de despacho
  5. Verificacion y Documentacion
     - Corroborar cantidades, separar de acuerdo al proyecto y ubicacion de descarga
     - Generar Guia de Remision y descuento de stock

FASE 05 — PACKING (EMBALAJE)
  1. Seleccion del empaque segun producto:
     - Bolsa: productos pequenos
     - Caja: productos medianos o fragiles
     - Saco/caja grande: pedidos grandes
  2. Proteccion del producto (trapo industrial, carton, papel)
  3. Adecuacion del paquete (pesados abajo, fragiles arriba, separar delicados)
  4. Cierre del paquete (sellado de seguridad: cinta adhesiva, cinta stretch film)
  5. Etiquetado manual: nombre del proyecto + ubicacion de descarga

FASE 06 — DESPACHO
  1. Carga del Vehiculo
     - Cargar productos al camion o unidad
     - Orden: por ruta (ultimo en entregar va primero), por tipo de producto (fragil, pesado)
     - Asegurar la carga (amarres, proteccion)
  2. Registro de Salida
     - Entregar guias al conductor
     - Registrar: hora de salida, responsable, datos del vehiculo
  3. Reporte de Salida
     - Reportar formalmente la salida para asegurar la recepcion
     - Mencionar lo registrado de la salida
```

(*) Pasos que interactuan directamente con el sistema SYSPCC.

## Key Patterns
- Views use DRF ViewSets with custom permission classes from `apps/core/permissions.py` (plus `apps/rq/permissions.py` and `apps/warehouse/permissions.py`); RQ visibility is scoped in one place, `apps/rq/permissions.get_accessible_requests_queryset`, and warehouse visibility in `apps/warehouse/services/access.py`
- Frontend uses `RoleRoute` (`requiredRoles`, `redirectTo`) for role-gated pages and `SuperUserRoute` for `/sistema`
- Rate limits: anon 30/min, auth 200/min, login 5/min, login per username 10/min, plus module scopes (`hr_*`, `warehouse_lookup`, `warehouse_import`, `warehouse_exit`, `warehouse_location`, `warehouse_transfer`, `warehouse_loan`) in `REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']`
- Vite proxies `/api` and `/media` to backend in dev
- Test fixtures in `backend/conftest.py`: `api_client`, `user`, `auth_client`, `superuser`, `project`, `department`, role-specific users (`requester`, `project_resident`, `project_control`, `general_manager`, `admin_manager`, `hr_manager`, `pasajes_manager`, `logistics_coordinator`, `site_warehouse`, `direct_supervisor`, …); app-level `conftest.py` in `apps/rq/tests/`, `apps/warehouse/tests/` and `apps/hr/tests/` (e.g. `ops_request`, `admin_request`); loan tests share `apps/warehouse/tests/tool_loan_world.py`
