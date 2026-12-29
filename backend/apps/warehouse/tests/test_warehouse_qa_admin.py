"""
SYSPCC-043 (QA): the Django admin paths that write stock, movements and dispatches.
"""
import datetime
from decimal import Decimal

import pytest

from apps.core.enums import AcquisitionTypeChoices
from apps.rq.models import Request
from apps.warehouse.models import Inventory, InventoryStock, MovementGroup, InventoryMovement, WarehouseDispatch
from apps.warehouse.services.scope import resolve_legacy_warehouse

pytestmark = pytest.mark.django_db

ADMIN = '/mgmt-panel/warehouse/'


@pytest.fixture
def admin_client_(client, superuser):
    client.force_login(superuser)
    return client


def _inline(prefix='stocks', total=0, **row):
    data = {
        f'{prefix}-TOTAL_FORMS': str(total), f'{prefix}-INITIAL_FORMS': '0',
        f'{prefix}-MIN_NUM_FORMS': '0', f'{prefix}-MAX_NUM_FORMS': '1000',
    }
    data.update({f'{prefix}-0-{key}': value for key, value in row.items()})
    return data


class TestInventoryStockInline:
    def test_creating_an_item_with_its_stock_row(self, admin_client_):
        """Admin > add item, filling one stock line of the inline: parent is not saved yet."""
        add = admin_client_.get(ADMIN + 'inventory/add/')
        form = add.context['adminform'].form
        data = {name: (form[name].value() if form[name].value() is not None else '') for name in form.fields}
        data.update(product_code='ADM-001', description='Item desde admin', unit='EA', category='EPP')
        data.update(_inline(total=1, warehouse_type='CENTRAL', quantity='3', project='', department='',
                            site_location=''))

        response = admin_client_.post(ADMIN + 'inventory/add/', data)

        assert response.status_code == 302, response.context['errors']
        row = InventoryStock.objects.get(inventory__product_code='ADM-001')
        assert (row.quantity, row.warehouse.code) == (Decimal('3'), 'CENTRAL')

    def test_stock_admin_add_view_derives_the_warehouse(self, admin_client_, make_item, project):
        item = make_item()

        response = admin_client_.post(ADMIN + 'inventorystock/add/', {
            'inventory': item.pk, 'warehouse_type': 'SITE', 'project': project.pk, 'department': '',
            'quantity': '4', 'site_location': 'Contenedor 1',
        })

        assert response.status_code == 302, response.context['errors']
        row = InventoryStock.objects.get(inventory=item)
        assert (row.warehouse.code, row.project_id) == (f'OBRA-{project.code}', project.pk)


@pytest.fixture
def site_dispatch(project, user):
    rq = Request.objects.create(
        rq_number='RQ-2026-9101', flow='OPERATIONS', project=project, requested_by=user, status='VALIDATED',
        acquisition_type=AcquisitionTypeChoices.COMPRA_LOCAL, fecha_necesidad=datetime.date.today(),
    )
    site_store = resolve_legacy_warehouse('SITE', project)
    group = MovementGroup.objects.create(
        group_number='VS-QA-1', movement_type='EXIT', warehouse='SITE', warehouse_obj=site_store,
        project=project, registered_by=user,
    )
    return WarehouseDispatch.objects.create(
        request=rq, dispatched_by=user, origin='SITE', origin_warehouse=site_store, movement_group=group,
    ), site_store


class TestDispatchAndMovementAdmin:
    def test_resaving_a_dispatch_keeps_its_origin_warehouse(self, site_dispatch, superuser, rf):
        """Editing the notes of a SITE dispatch must not move it to the historical SITE pool."""
        from django.contrib import admin

        dispatch, site_store = site_dispatch
        model_admin = admin.site._registry[WarehouseDispatch]
        dispatch.notes = 'corregido'
        request = rf.post('/')
        request.user = superuser

        model_admin.save_model(request, dispatch, form=None, change=True)

        dispatch.refresh_from_db()
        assert dispatch.origin_warehouse_id == site_store.pk

    def test_a_movement_saved_in_the_admin_gets_its_warehouse(self, make_item, project, superuser, rf):
        from django.contrib import admin

        movement = InventoryMovement(
            movement_number='ADM-MOV-1', movement_type='ENTRY', inventory=make_item(), quantity=1,
            warehouse='SITE', project=project, registered_by=superuser,
        )
        request = rf.post('/')
        request.user = superuser

        admin.site._registry[InventoryMovement].save_model(request, movement, form=None, change=False)

        movement.refresh_from_db()
        assert movement.warehouse_obj.code == f'OBRA-{project.code}'
