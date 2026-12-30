"""Helpers of the SYSPCC-048 QA suites (``test_qa7_*``). All names are invented."""
import datetime
from decimal import Decimal
from types import SimpleNamespace

from django.db.models import Sum

from apps.core.enums import RoleChoices, RQStatusChoices
from apps.core.models import Project
from apps.rq.services.workflow_engine import WorkflowEngine
from apps.rq.tests.catalog_fixtures import make_item, make_request, make_user
from apps.warehouse.models import InventoryStock, WarehouseTransfer
from apps.warehouse.services import movements
from apps.warehouse.services.scope import (
    get_central_warehouse,
    resolve_legacy_warehouse,
    stock_rows_q,
)

from .conftest import client_for
from .test_request_site_deliveries import make_inventory

API = '/api/v1/warehouse/'
RQ_API = '/api/v1/requests/'


def build_world(*, stock=100) -> SimpleNamespace:
    """A project with its warehouse, another one, the Central with stock and one user per role."""
    project = Project.objects.create(code='Q7-A', name='Obra Alfa')
    other_project = Project.objects.create(code='Q7-B', name='Obra Beta')
    w = SimpleNamespace(
        project=project,
        other_project=other_project,
        central=get_central_warehouse(),
        store=resolve_legacy_warehouse('SITE', project),
        other_store=resolve_legacy_warehouse('SITE', other_project),
        helmet=make_inventory('Q7-001', 'Casco de prueba', 'UND'),
        cable=make_inventory('Q7-002', 'Cable de prueba', 'M'),
        requester=make_user('q7_requester', RoleChoices.REQUESTER, project=project),
        resident=make_user('q7_resident', RoleChoices.PROJECT_RESIDENT, project=project),
        control=make_user('q7_control', RoleChoices.PROJECT_CONTROL, project=project),
        gm=make_user('q7_gm', RoleChoices.GENERAL_MANAGER),
        chief=make_user('q7_chief', RoleChoices.LOGISTICS_CHIEF),
        supervisor=make_user('q7_sup', RoleChoices.LOGISTICS_SUPERVISOR),
        coordinator=make_user('q7_coord', RoleChoices.LOGISTICS_COORDINATOR),
        keeper=make_user('q7_central', RoleChoices.CENTRAL_WAREHOUSE),
        site_keeper=make_user('q7_site', RoleChoices.SITE_WAREHOUSE, project=project),
        other_site_keeper=make_user(
            'q7_site_b', RoleChoices.SITE_WAREHOUSE, project=other_project),
    )
    if stock:
        for item in (w.helmet, w.cable):
            load(w, w.central, item, stock)
    return w


def load(w, warehouse, item, quantity):
    movements.register_entry_batch(
        [{'inventory_id': item.pk, 'quantity': Decimal(str(quantity))}],
        warehouse, None, 'PURCHASE', '', '', '', w.chief,
    )


def stock(warehouse, item) -> Decimal:
    rows = InventoryStock.objects.filter(stock_rows_q([warehouse]), inventory=item)
    return rows.aggregate(total=Sum('quantity'))['total'] or Decimal('0')


def in_transit(item) -> Decimal:
    return sum(
        (
            line.quantity_sent
            for transfer in WarehouseTransfer.objects.filter(status='IN_TRANSIT')
            for line in transfer.items.filter(inventory=item)
        ),
        Decimal('0'),
    )


def set_switch(store, value=True):
    store.receives_request_deliveries = value
    store.save(update_fields=['receives_request_deliveries'])


def set_status(rq, status):
    rq.status = status
    rq.save(update_fields=['status'])


def make_rq(w, number='RQ-2026-0701', *, status=RQStatusChoices.IN_STOCK, lines=((10, 'helmet'),),
            project=None, requester=None):
    """An OPERATIONS request with confirmed catalog lines: ``lines`` is ``(quantity, item)``."""
    rq = make_request(
        number=number, requester=requester or w.requester, project=project or w.project,
        status=status,
    )
    rq.requesting_area = 'OP'
    rq.front_area = 'Frente 1'
    rq.service = 'Montaje'
    rq.save(update_fields=['requesting_area', 'front_area', 'service'])
    rq.lines = [
        make_item(
            rq, index, quantity=quantity, unit=getattr(w, name).unit,
            inventory_item=getattr(w, name), confirmed=True, item_source='EPP',
        )
        for index, (quantity, name) in enumerate(lines, start=1)
    ]
    return rq


def deliver(w, rq, *lines, user=None, **extra):
    """``lines`` is ``(request_item, quantity)``."""
    body = {
        'lines': [{'request_item_id': i.pk, 'quantity': str(q)} for i, q in lines], **extra,
    }
    return client_for(user or w.keeper).post(
        f'{API}pending-requests/{rq.pk}/deliver/', body, format='json')


def picking(w, rq, user=None):
    response = client_for(user or w.keeper).get(f'{API}pending-requests/{rq.pk}/picking/')
    assert response.status_code == 200, response.content
    return response.json()


def reverse(w, rq, dispatch_id, user=None):
    return client_for(user or w.keeper).post(
        f'{API}pending-requests/{rq.pk}/deliveries/{dispatch_id}/reverse/',
        {'reason': 'Entrega mal registrada'}, format='json',
    )


def receive(w, transfer_id, quantities: dict, *, user=None, note='Conteo en obra'):
    body = {
        'items': [{'inventory': item.pk, 'quantity_received': str(q)}
                  for item, q in quantities.items()],
        'note': note,
    }
    return client_for(user or w.site_keeper).post(
        f'{API}transfers/{transfer_id}/receive/', body, format='json')


def resolve(w, transfer_id, action, *, user=None):
    return client_for(user or w.chief).post(
        f'{API}transfers/{transfer_id}/resolve-difference/',
        {'action': action, 'note': 'Acta de obra'}, format='json',
    )


def engine(rq, user, role, action, **extra_data):
    WorkflowEngine(rq, user, role).execute(action, extra_data=extra_data)
    rq.refresh_from_db()
    return rq.status


def act(w, rq, user, role, action, **extra):
    """The real workflow endpoint."""
    return client_for(user).post(
        f'{RQ_API}{rq.pk}/action/', {'action': action, 'acting_role': role, **extra},
        format='json',
    )


def yesterday():
    return datetime.date.today() - datetime.timedelta(days=1)
