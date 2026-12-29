"""
SYSPCC-048 · QA: who turns the switch on, who sees the new data, and separation of duties.
The expected tables are written here, independent of the code.
"""
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.core.enums import RoleChoices as R
from apps.core.models import UserRole
from apps.warehouse.models import Warehouse, WarehouseTransfer

from . import qa7_support as q

pytestmark = pytest.mark.django_db

API = q.API

# Who sees ANY request / the requests of the project of their role. The rest: only their own.
SEES_ALL = {
    R.GENERAL_MANAGER, R.LOGISTICS_COORDINATOR, R.LOGISTICS_SUPERVISOR, R.LOGISTICS_CHIEF,
    R.CENTRAL_WAREHOUSE,
}
SEES_PROJECT = {R.PROJECT_RESIDENT, R.PROJECT_CONTROL, R.SITE_WAREHOUSE}
LOGISTICS = {R.LOGISTICS_COORDINATOR, R.LOGISTICS_SUPERVISOR, R.LOGISTICS_CHIEF}
WAREHOUSE_MODULE = LOGISTICS | {R.CENTRAL_WAREHOUSE, R.SITE_WAREHOUSE}


@pytest.fixture
def sent():
    """Switch on, one request of the project with its delivery on the way."""
    w = q.build_world()
    q.set_switch(w.store)
    w.rq = q.make_rq(w)
    response = q.deliver(w, w.rq, (w.rq.lines[0], 5))
    assert response.status_code == 201, response.content
    w.transfer = WarehouseTransfer.objects.get()
    return w


def patch_switch(client, warehouse, value=True):
    return client.patch(
        f'{API}warehouses/{warehouse.pk}/', {'receives_request_deliveries': value}, format='json')


# ── the switch ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('role', [r for r in R.values if r != R.LOGISTICS_CHIEF])
def test_no_other_role_turns_it_on(role):
    w = q.build_world(stock=0)
    user = q.make_user('q7_other', role, project=w.project)

    assert patch_switch(q.client_for(user), w.store).status_code == 403
    assert Warehouse.objects.get(pk=w.store.pk).receives_request_deliveries is False


def test_anonymous_is_401_and_a_bare_superuser_has_no_bypass():
    w = q.build_world(stock=0)
    root = get_user_model().objects.create_superuser(
        username='q7_root', email='q7_root@test.com', password='TestPass2026!')

    assert patch_switch(APIClient(), w.store).status_code == 401
    assert patch_switch(q.client_for(root), w.store).status_code == 403
    assert Warehouse.objects.get(pk=w.store.pk).receives_request_deliveries is False


@pytest.mark.parametrize('value', ['maybe', None, [1]])
def test_an_invalid_value_is_a_400(value):
    w = q.build_world(stock=0)
    assert patch_switch(q.client_for(w.chief), w.store, value).status_code == 400
    assert Warehouse.objects.get(pk=w.store.pk).receives_request_deliveries is False


def test_a_refused_switch_changes_nothing_else_of_the_same_request():
    w = q.build_world(stock=0)
    name = w.central.name

    response = q.client_for(w.chief).patch(
        f'{API}warehouses/{w.central.pk}/',
        {'name': 'Otro', 'receives_request_deliveries': True}, format='json')

    assert response.status_code == 400
    assert Warehouse.objects.get(pk=w.central.pk).name == name


def test_turning_it_on_twice_is_harmless():
    w = q.build_world(stock=0)
    client = q.client_for(w.chief)
    for _ in range(2):
        response = patch_switch(client, w.store)
        assert response.status_code == 200
        assert response.json()['receives_request_deliveries'] is True


# ── who sees site_transfers / delivery_destination / project stock ───────────

@pytest.mark.parametrize('owner', ['own', 'foreign'])
@pytest.mark.parametrize('scope', ['same_project', 'other_project'])
@pytest.mark.parametrize('role', R.values)
def test_request_visibility_covers_the_new_fields(sent, role, scope, owner):
    project = sent.project if scope == 'same_project' else sent.other_project
    user = q.make_user('q7_viewer', role, project=project)
    if owner == 'own':
        sent.rq.requested_by = user
        sent.rq.save(update_fields=['requested_by'])
    sees = owner == 'own' or role in SEES_ALL or (
        role in SEES_PROJECT and scope == 'same_project')
    client = q.client_for(user)

    response = client.get(f'{q.RQ_API}{sent.rq.pk}/')

    assert response.status_code == (200 if sees else 404), response.content
    if sees:
        body = response.json()
        assert [row['id'] for row in body['site_transfers']] == [sent.transfer.pk]
        assert body['delivery_destination']['mode'] == 'TRANSFER'
    else:
        assert sent.transfer.transfer_number not in response.content.decode()
        assert sent.store.name not in response.content.decode()

    availability = client.get(f'{q.RQ_API}{sent.rq.pk}/stock-availability/')
    assert availability.status_code == (200 if role in LOGISTICS else 403)


# ── transfers/?request= and the writable fields ──────────────────────────────

@pytest.mark.parametrize('role', R.values)
def test_the_request_filter_never_leaks(sent, role):
    """The keeper of ANOTHER project finds nothing, in the list, the export and by id."""
    user = q.make_user('q7_probe', role, project=sent.other_project)
    client = q.client_for(user)

    listed = client.get(f'{API}transfers/', {'request': sent.rq.pk})

    if role not in WAREHOUSE_MODULE:
        assert listed.status_code == 403
        return
    reaches = role in LOGISTICS or role == R.CENTRAL_WAREHOUSE
    assert listed.status_code == 200
    assert listed.json()['count'] == (1 if reaches else 0)
    detail = client.get(f'{API}transfers/{sent.transfer.pk}/')
    assert detail.status_code == (200 if reaches else 404)
    exported = client.get(f'{API}transfers/export/', {'request': sent.rq.pk})
    nothing = client.get(f'{API}transfers/export/', {'request': sent.rq.pk + 999})
    assert exported.status_code == nothing.status_code == 200
    if not reaches:
        assert len(exported.content) == len(nothing.content)
        forbidden = client.get(
            f'{API}transfers/', {'request': sent.rq.pk, 'warehouse': sent.store.pk})
        assert forbidden.status_code == 403


@pytest.mark.parametrize('extra', ['request', 'request_id'])
def test_request_cannot_be_written_on_a_new_transfer(sent, extra):
    response = q.client_for(sent.chief).post(f'{API}transfers/', {
        'origin': sent.central.pk, 'destination': sent.store.pk,
        'items': [{'inventory': sent.cable.pk, 'quantity': '1'}], extra: sent.rq.pk,
    }, format='json')

    assert response.status_code == 201, response.content
    assert response.json()['request'] is None
    assert WarehouseTransfer.objects.filter(request=sent.rq).count() == 1


def test_an_outsider_cannot_deliver_nor_dispatch_a_request_of_a_project(sent):
    assert q.deliver(sent, sent.rq, (sent.rq.lines[0], 1), user=sent.site_keeper).status_code == 403
    response = q.act(
        sent, sent.rq, sent.site_keeper, R.SITE_WAREHOUSE, 'DISPATCHED',
        expected_destination_mode='TRANSFER')
    assert response.status_code == 403
    assert WarehouseTransfer.objects.count() == 1


# ── separation of duties when settling a linked transfer ─────────────────────

@pytest.mark.parametrize('how', ['manual', 'automatic'])
def test_who_delivered_never_settles_even_with_a_logistics_role(how):
    w = q.build_world()
    q.set_switch(w.store)
    UserRole.objects.create(user=w.keeper, role=R.LOGISTICS_SUPERVISOR)
    rq = q.make_rq(w)
    if how == 'manual':
        assert q.deliver(w, rq, (rq.lines[0], 10)).status_code == 201
    else:
        q.engine(rq, w.keeper, R.CENTRAL_WAREHOUSE, 'DISPATCHED')
    transfer = WarehouseTransfer.objects.get()
    assert transfer.created_by_id == w.keeper.pk
    assert q.receive(w, transfer.pk, {w.helmet: 8}).status_code == 200

    own = q.client_for(w.keeper).get(f'{API}transfers/{transfer.pk}/').json()
    refused = q.resolve(w, transfer.pk, 'RETURN_TO_ORIGIN', user=w.keeper)

    assert own['can_resolve'] is False
    assert refused.status_code == 403
    assert refused.json()['code'] == 'RESOLUTION_REQUIRES_OTHER_PERSON'
    assert q.stock(w.central, w.helmet) == 90
    other = q.client_for(w.chief).get(f'{API}transfers/{transfer.pk}/').json()
    assert other['can_resolve'] is True
    assert q.resolve(w, transfer.pk, 'RETURN_TO_ORIGIN').status_code == 200


def test_who_received_never_settles(sent):
    UserRole.objects.create(user=sent.site_keeper, role=R.LOGISTICS_CHIEF)
    assert q.receive(sent, sent.transfer.pk, {sent.helmet: 4}).status_code == 200

    refused = q.resolve(sent, sent.transfer.pk, 'WRITE_OFF', user=sent.site_keeper)

    assert refused.status_code == 403
    assert refused.json()['code'] == 'RESOLUTION_REQUIRES_OTHER_PERSON'


@pytest.mark.parametrize('role', [R.LOGISTICS_COORDINATOR, R.CENTRAL_WAREHOUSE, R.SITE_WAREHOUSE])
def test_only_logistics_heads_settle_a_linked_transfer(sent, role):
    assert q.receive(sent, sent.transfer.pk, {sent.helmet: 4}).status_code == 200
    user = q.make_user('q7_settler', role, project=sent.project)
    assert q.resolve(sent, sent.transfer.pk, 'WRITE_OFF', user=user).status_code == 403
