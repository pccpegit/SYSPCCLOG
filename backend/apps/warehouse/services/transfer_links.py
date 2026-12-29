"""
How a movement or vale that belongs to a transfer is classified (SYSPCC-047): «Traslado enviado»
or «Traslado recibido», never a consumption or a purchase. The only place with these labels.
Read only, imports models only (serializers, kardex, exports and PDFs use it).
"""
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Q, Sum

from apps.warehouse.models import InventoryMovement, Warehouse, WarehouseTransfer
from apps.warehouse.services.scope import document_rows_q

SENT = 'SENT'
RECEIVED = 'RECEIVED'
CANCELLED = 'CANCELLED'
RETURNED = 'RETURNED'

# (relation of the transfer, kind, label, side of the OTHER warehouse seen from the voucher)
_ROLES = (
    ('out_group', SENT, 'Traslado enviado', 'destination'),
    ('in_group', RECEIVED, 'Traslado recibido', 'origin'),
    ('cancel_group', CANCELLED, 'Traslado anulado', 'destination'),
    ('return_group', RETURNED, 'Devolución de traslado', 'destination'),
)
_DIRECTIONS = {SENT: 'Hacia', RECEIVED: 'Desde', CANCELLED: 'Iba a', RETURNED: 'No llegó a'}


@dataclass(frozen=True)
class TransferLink:
    transfer: WarehouseTransfer
    kind: str
    label: str
    counterpart: Warehouse      # the other warehouse of the transfer

    @property
    def direction(self) -> str:
        """The other warehouse as a person reads it: a returned material is not going there."""
        return f'{_DIRECTIONS[self.kind]}: {self.counterpart.name}'

    def describe(self) -> str:
        """``Traslado enviado TR-2026-000012 · Hacia: Almacén de Obra – X``."""
        text = f'{self.label} {self.transfer.transfer_number} · {self.direction}'
        if self.transfer.request_id:
            text += f' · RQ {self.transfer.request.rq_number}'
        return text


def links_for_groups(group_ids) -> dict:
    """``{group_id: TransferLink}`` of the vouchers that belong to a transfer, in one query."""
    ids = {pk for pk in group_ids if pk}
    if not ids:
        return {}
    query = Q(pk__in=[])
    for relation, *_rest in _ROLES:
        query |= Q(**{f'{relation}_id__in': ids})
    links = {}
    for transfer in WarehouseTransfer.objects.filter(query).select_related(
        'origin', 'destination', 'request',
    ):
        for relation, kind, label, side in _ROLES:
            group_id = getattr(transfer, f'{relation}_id')
            if group_id in ids:
                links[group_id] = TransferLink(transfer, kind, label, getattr(transfer, side))
    return links


def transfer_group_ids():
    """Subquery: the vouchers of every transfer (sent, received, cancelled and returned)."""
    relations = [f'{relation}_id' for relation, *_rest in _ROLES]
    first, *others = [
        WarehouseTransfer.objects.filter(**{f'{name}__isnull': False}).order_by().values_list(name, flat=True)
        for name in relations
    ]
    return first.union(*others)


def link_for_group(group_id):
    return links_for_groups([group_id]).get(group_id)


def transfer_quantities(inventory_ids, warehouses, *, date_from=None, date_to=None) -> dict:
    """
    ``{inventory_id: {'sent': Decimal, 'received': Decimal, 'returned': Decimal}}``: the part of
    the entries and exits of the movement summary that are transfers. ``warehouses`` is the read
    scope (``None``: everything); ``inventory_ids`` a list or a subquery.
    """
    base = InventoryMovement.objects.filter(inventory_id__in=inventory_ids)
    if warehouses is not None:
        base = base.filter(document_rows_q(warehouses))
    if date_from:
        base = base.filter(movement_date__gte=date_from)
    if date_to:
        base = base.filter(movement_date__lte=date_to)

    result: dict = {}
    for key, relations in (
        ('sent', ['transfer_out']),
        ('received', ['transfer_in']),
        ('returned', ['transfer_cancel', 'transfer_return']),
    ):
        for relation in relations:
            rows = (
                base.filter(**{f'group__{relation}__isnull': False})
                .order_by().values('inventory_id').annotate(total=Sum('quantity'))
            )
            for row in rows:
                totals = result.setdefault(
                    row['inventory_id'],
                    {'sent': Decimal('0'), 'received': Decimal('0'), 'returned': Decimal('0')},
                )
                totals[key] += row['total']
    return result
