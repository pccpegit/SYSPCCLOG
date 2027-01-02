"""The adjustment of a write-off is read only in the admin (SYSPCC-054). All data is synthetic."""
import pytest

from apps.warehouse.models import InventoryMovement
from apps.warehouse.services import tool_loans

from .tool_loan_world import D, loan_world

pytestmark = pytest.mark.django_db

ADMIN = '/mgmt-panel/warehouse/inventorymovement/'


@pytest.fixture
def world():
    return loan_world()


@pytest.fixture
def write_off(world):
    record = tool_loans.mark_out_of_service(
        user=world.central_keeper, warehouse=world.central, inventory_id=world.grinder.pk,
        quantity=D(2), reason='DAMAGED', note='Rota',
    )
    result = tool_loans.write_off_out_of_service(user=world.chief, record_id=record.pk, note='x')
    return result.resolved.adjustment


@pytest.fixture
def admin(client, superuser):
    client.force_login(superuser)
    return client


def values(movement):
    return InventoryMovement.objects.filter(pk=movement.pk).values().get()


def test_the_adjustment_of_a_write_off_is_only_shown(admin, write_off):
    url = f'{ADMIN}{write_off.pk}/change/'
    response = admin.get(url)
    assert response.status_code == 200
    assert response.context['has_change_permission'] is False
    assert response.context['has_delete_permission'] is False
    assert list(response.context['adminform'].form.fields) == []
    content = response.content.decode()
    assert 'ajuste de una baja definitiva' in content
    assert 'name="_save"' not in content and f'{write_off.pk}/delete/' not in content

    before = values(write_off)
    forged = {'quantity': '99', 'notes': 'alterado', 'registered_by': '', '_save': '1'}
    assert admin.post(url, forged).status_code == 403
    assert admin.post(f'{ADMIN}{write_off.pk}/delete/', {'post': 'yes'}).status_code == 403
    admin.post(ADMIN, {
        'action': 'delete_selected', '_selected_action': [write_off.pk], 'post': 'yes',
    })
    assert values(write_off) == before


def test_any_other_movement_is_as_before(admin, write_off):
    other = InventoryMovement.objects.exclude(pk=write_off.pk).first()
    response = admin.get(f'{ADMIN}{other.pk}/change/')
    assert response.status_code == 200
    assert response.context['has_change_permission'] is True
    assert response.context['has_delete_permission'] is True
    assert {'quantity', 'notes', 'inventory', 'registered_by'} <= set(
        response.context['adminform'].form.fields)
    assert 'baja definitiva' not in response.content.decode()
