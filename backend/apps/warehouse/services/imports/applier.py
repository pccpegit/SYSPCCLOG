"""
Applier of the import plan (SYSPCC-025): the ONLY place of the importer that writes.

It runs inside the caller's ``transaction.atomic()`` (the service wraps the whole
confirmation), so any error rolls back the catalog, the movements and the stock
together. The importer never enqueues vale PDFs / OneDrive uploads and never touches
the WorkflowEngine or any request (RQ).

Order: catalog -> initial loads -> ALL entries -> exits (in sheet order) -> checks.

Why bulk inserts instead of one ``register_entry_batch`` / ``register_exit_batch``
call per vale: a real-size workbook (≈250 items, ≈260 entries, ≈480 exits) costs
≈8 000 queries through those services, which against a remote PostgreSQL gets close
to the 120 s gunicorn timeout. Here the same rows are written with a few dozen
queries. The result is IDENTICAL to what the services write (group/movement numbering
format, header fields, stock arithmetic); ``tests/test_import_confirm.py`` compares the
two paths row by row. The stock rows are locked in ``inventory_id`` order, like the
services do, and the final quantity of each item is checked to be >= 0.
"""
from collections import defaultdict
from decimal import Decimal
from functools import cached_property

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.warehouse.models import Inventory, InventoryMovement, InventoryStock, MovementGroup
from apps.warehouse.services.scope import (
    central_pool_q, legacy_stock_key, lock_stock_rows, resolve_legacy_warehouse,
)
from apps.warehouse.services import movements as movements_svc
from apps.warehouse.services import serial_numbers
from apps.warehouse.services.access import can_view_all
from apps.warehouse.services.imports.planner import ACTION_CREATE, ACTION_SKIP, ACTION_UPDATE

GROUP_NOTE = 'Importado desde libro de Excel'
INITIAL_NOTE = 'Carga inicial desde libro de Excel'
NO_DESTINATION_NOTE = 'Importado desde libro de Excel: el egreso no indicaba usuario/destino; revisar'
CHUNK = 500
ZERO = Decimal('0')


def _chunks(values, size=CHUNK):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _lock_items(plan) -> None:
    """
    SYSPCC-051: the existing items this import updates, and those with serial it moves, locked in
    id order before any numbering or stock row (the order of ``services/serial_numbers.py``).
    """
    updated = [e.existing.pk for e in plan.catalog.values() if e.action == ACTION_UPDATE]
    codes = {ln.code for group in plan.entry_groups for ln in group.lines}
    codes.update(ln.code for ln in plan.initial_lines if not ln.already)
    added = [
        plan.catalog[code].existing.pk for code in codes
        if code in plan.catalog and plan.catalog[code].existing is not None
    ]
    list(
        Inventory.objects.select_for_update(no_key=True)
        .filter(Q(pk__in=updated) | (Q(pk__in=added) & ~Q(serial_number='')))
        .order_by('pk').values_list('pk', flat=True)
    )


def _refuse_fractional_equipment_exits(plan, ids) -> None:
    """
    SYSPCC-051: these exits do not go through ``register_exit_batch``. The planner already skips
    them; this only catches a serial set between planning and writing (-> ``plan_changed``).
    """
    fractional = {ids[ln.code] for group in plan.exit_groups for ln in group.lines if ln.quantity % 1}
    if fractional and Inventory.objects.filter(pk__in=fractional).exclude(serial_number='').exists():
        raise ValueError('Un equipo con número de serie solo puede salir entero.')


def _apply_catalog(plan, project_map) -> tuple[dict, int, int]:
    """Create the new items (bulk) and fill/update the existing ones. Returns ``(ids, created, updated)``."""
    ids: dict[str, int] = {}
    created = updated = 0
    new_items = []
    for code, entry in plan.catalog.items():
        if entry.action == ACTION_SKIP:
            continue
        if entry.action == ACTION_CREATE:
            new_items.append(Inventory(
                product_code=code, description=entry.description, unit=entry.unit,
                category=entry.category, item_type=entry.item_type, size=entry.size,
                order_number=entry.order_number, purchase_order_ref=entry.purchase_order_ref,
                packing_list=entry.packing_list, observation=entry.observation,
                floor=entry.floor, location=entry.location,
                project_id=project_map.get(entry.project_key) if entry.project_key else None,
            ))
        elif entry.action == ACTION_UPDATE:
            item = Inventory.objects.select_for_update(no_key=True).get(pk=entry.existing.pk)
            for name, value in entry.changes.items():
                if name == 'project_key':
                    project_id = project_map.get(value)
                    if project_id is not None:
                        item.project_id = project_id
                else:
                    setattr(item, name, value)
            item.save()
            ids[code] = item.pk
            updated += 1
        else:                                   # UNCHANGED / EXTERNAL: already in the database
            ids[code] = entry.existing.pk

    if new_items:
        Inventory.objects.bulk_create(new_items, batch_size=CHUNK)
        codes = [item.product_code for item in new_items]
        for chunk in _chunks(codes):
            ids.update({
                code: pk
                for pk, code in Inventory.objects.filter(product_code__in=chunk).values_list('pk', 'product_code')
            })
        created = len(new_items)
    return ids, created, updated


class _Numbering:
    """Sequential ``ENT-AAAA-G0001`` / ``SAL-AAAA-G0001`` group numbers, allocated in memory."""

    def __init__(self, movement_type: str):
        # One locked read of the latest number (same function the services use), then count up.
        first = movements_svc._generate_group_number(movement_type)
        self._prefix, seq = first.rsplit('-G', 1)
        self._next = int(seq)

    def take(self) -> str:
        number = f'{self._prefix}-G{self._next:04d}'
        self._next += 1
        return number


class _Writer:
    """Collects groups and movements in memory and writes them with bulk inserts."""

    def __init__(self, plan, import_obj, user, ids):
        self.plan, self.import_obj, self.user, self.ids = plan, import_obj, user, ids
        self.groups: list[MovementGroup] = []
        self.movements: list[tuple[str, InventoryMovement]] = []     # (group_number, movement)
        self.delta: dict[int, Decimal] = defaultdict(lambda: ZERO)
        self.entry_numbers = _Numbering('ENTRY')
        self.exit_numbers = _Numbering('EXIT')

    @cached_property
    def warehouse_obj(self):
        return resolve_legacy_warehouse(self.plan.warehouse)

    def _header(self, group) -> dict:
        return {
            'movement_date': group.date,
            'voucher_number': getattr(group, 'voucher', '') or '',
            'po_number': getattr(group, 'po', '') or '',
            'guide_number': getattr(group, 'guide', '') or '',
            'internal_transfer': getattr(group, 'transfer', '') or '',
        }

    def _add(self, *, movement_type, number, lines, header, group_kwargs, line_kwargs, sign):
        warehouse = self.plan.warehouse
        self.groups.append(MovementGroup(
            group_number=number, movement_type=movement_type, warehouse=warehouse, project_id=None,
            warehouse_obj=self.warehouse_obj,
            registered_by=self.user, **header, **group_kwargs,
        ))
        for index, ln in enumerate(lines, start=1):
            inventory_id = self.ids[ln.code]
            self.movements.append((number, InventoryMovement(
                movement_number=f'{number}-{index:02d}', movement_type=movement_type,
                inventory_id=inventory_id, quantity=ln.quantity, warehouse=warehouse, project_id=None,
                warehouse_obj=self.warehouse_obj,
                notes=ln.notes or '', tag=ln.tag or '', source_key=ln.source_key or None,
                import_batch_id=self.import_obj.pk, registered_by=self.user,
                **header, **line_kwargs,
            )))
            self.delta[inventory_id] += sign * ln.quantity

    def add_initial(self, lines):
        header = {
            'movement_date': self.plan.opening_date, 'voucher_number': '', 'po_number': '',
            'guide_number': '', 'internal_transfer': '',
        }
        self._add(
            movement_type='ENTRY', number=self.entry_numbers.take(), lines=lines, header=header,
            group_kwargs={'source_type': 'INITIAL_LOAD', 'supplier_name': '', 'invoice_number': '', 'notes': INITIAL_NOTE},
            line_kwargs={'source_type': 'INITIAL_LOAD', 'supplier_name': '', 'invoice_number': ''},
            sign=1,
        )

    def add_entry_group(self, group):
        source_type = 'TRANSFER_IN' if group.transfer else 'PURCHASE'
        self._add(
            movement_type='ENTRY', number=self.entry_numbers.take(), lines=group.lines,
            header=self._header(group),
            group_kwargs={'source_type': source_type, 'supplier_name': '', 'invoice_number': '', 'notes': GROUP_NOTE},
            line_kwargs={'source_type': source_type, 'supplier_name': '', 'invoice_number': ''},
            sign=1,
        )

    def add_exit_group(self, group, destination_map):
        if group.no_destination:
            # SYSPCC-032: "Sin destino" for review. ADJUSTMENT is the manual exit's way to say "this
            # is not a delivery to a person/project" (same value the Salida screen offers), so no
            # worker, project or transfer is invented. Findable by destination_detail.
            destination_type, personal_id, notes = 'ADJUSTMENT', None, NO_DESTINATION_NOTE
        else:
            destination_type = 'TRANSFER_OUT' if group.internal else 'EMPLOYEE'
            personal_id = None if group.internal else destination_map.get(group.dest_key, group.personal_id)
            notes = GROUP_NOTE
        header = {**self._header(group), 'destination_personal_id': personal_id}
        detail = {'destination_type': destination_type, 'destination_detail': group.destination}
        self._add(
            movement_type='EXIT', number=self.exit_numbers.take(), lines=group.lines, header=header,
            group_kwargs={**detail, 'notes': notes}, line_kwargs=detail, sign=-1,
        )

    # -- persistence -------------------------------------------------------------------

    def write(self):
        MovementGroup.objects.bulk_create(self.groups, batch_size=CHUNK)
        numbers = [g.group_number for g in self.groups]
        group_ids: dict[str, int] = {}
        for chunk in _chunks(numbers):
            group_ids.update({
                number: pk for pk, number in
                MovementGroup.objects.filter(group_number__in=chunk).values_list('pk', 'group_number')
            })
        for number, movement in self.movements:
            movement.group_id = group_ids[number]
        InventoryMovement.objects.bulk_create([m for _n, m in self.movements], batch_size=CHUNK)

    def apply_stock(self):
        """Lock the stock rows in ``inventory_id`` order and apply the net change of each item."""
        touched = sorted(self.delta)
        # SYSPCC-051: an item with serial cannot end up with more than its single unit.
        gaining = [inventory_id for inventory_id in touched if self.delta[inventory_id] > 0]
        serialised = serial_numbers.lock_for_new_units(gaining)
        if serialised:
            serial_numbers.ensure_room_for(
                {inventory_id: self.delta[inventory_id] for inventory_id in serialised},
                show_figures=can_view_all(self.user),
            )

        locked: dict[int, InventoryStock] = {}
        for chunk in _chunks(touched):
            locked.update(lock_stock_rows(self.warehouse_obj, chunk))

        now = timezone.now()
        to_create, to_update = [], []
        for inventory_id in touched:
            change = self.delta[inventory_id]
            row = locked.get(inventory_id)
            current = row.quantity if row is not None else ZERO
            new_quantity = current + change
            held = current - row.available_quantity if row is not None else ZERO     # SYSPCC-051
            if new_quantity < held:
                raise ValueError('El stock de al menos un ítem quedaría negativo.')
            if row is None:
                to_create.append(InventoryStock(
                    inventory_id=inventory_id, warehouse=self.warehouse_obj,
                    quantity=new_quantity, **legacy_stock_key(self.warehouse_obj),
                ))
            elif change != 0:
                row.quantity = new_quantity
                row.last_updated = now
                to_update.append(row)
        if to_create:
            InventoryStock.objects.bulk_create(to_create, batch_size=CHUNK)
        if to_update:
            InventoryStock.objects.bulk_update(to_update, ['quantity', 'last_updated'], batch_size=CHUNK)


def apply_plan(plan, import_obj, user, *, project_map=None, destination_map=None) -> dict:
    """
    Write the plan. ``project_map``: normalized project label -> project id (or None).
    ``destination_map``: destination key -> ``core.Personal`` id. Returns the result dict.
    Raises ``ValueError`` (stock would go negative) or ``IntegrityError`` (concurrent import).
    """
    project_map = project_map or {}
    destination_map = destination_map or {}

    with transaction.atomic():
        _lock_items(plan)
        ids, created, updated = _apply_catalog(plan, project_map)
        _refuse_fractional_equipment_exits(plan, ids)

        writer = _Writer(plan, import_obj, user, ids)
        initial = [ln for ln in plan.initial_lines if not ln.already]
        if initial:
            writer.add_initial(initial)
        for group in plan.entry_groups:                 # every entry before any exit
            writer.add_entry_group(group)
        for group in plan.exit_groups:
            writer.add_exit_group(group, destination_map)
        if writer.groups:
            writer.write()
            writer.apply_stock()

        stock_total, reconciled = _verify_stock(plan, ids)

    return {
        'catalog': {'created': created, 'updated': updated},
        'groups': {
            'initial': 1 if initial else 0,
            'entries': len(plan.entry_groups),
            'exits': len(plan.exit_groups),
        },
        'movements': {
            'initial': len(initial),
            'entries': sum(len(g.lines) for g in plan.entry_groups),
            'exits': sum(len(g.lines) for g in plan.exit_groups),
        },
        'skipped': {
            'rows_with_errors': plan.skipped_rows,
            'already_imported': (
                sum(1 for ln in plan.initial_lines if ln.already)
                + plan.stats.get('already_ENTRY', 0) + plan.stats.get('already_EXIT', 0)
            ),
        },
        'stock_total': float(stock_total),
        'reconciled': reconciled,
    }


def _verify_stock(plan, ids) -> tuple[Decimal, bool | None]:
    """Final check: no negative stock; compare with the workbook's STOCK ACTUAL."""
    by_item: dict[int, Decimal] = {}
    for chunk in _chunks(sorted(ids.values())):
        by_item.update(dict(
            InventoryStock.objects.filter(central_pool_q(), inventory_id__in=chunk)
            .values('inventory_id').annotate(total=Sum('quantity')).order_by()
            .values_list('inventory_id', 'total')
        ))
    if any(qty < 0 for qty in by_item.values()):
        raise ValueError('El stock de al menos un ítem quedaría negativo.')

    total = sum(by_item.values(), ZERO)
    compared = [
        (entry, by_item.get(ids[code], ZERO))
        for code, entry in plan.catalog.items()
        if code in ids and entry.sheet_stock is not None
    ]
    if not compared:
        return total, None
    return total, all(entry.sheet_stock == stock for entry, stock in compared)
