"""
SYSPCC-047 · QA: role x transfer x action, with the HTTP status and ``code`` computed from the
contract (``qa6_support.REACH`` is the oracle, not the implementation). ``can_*`` must say exactly
what the server then allows.
"""
from unittest import mock

import pytest

from .qa6_support import (
    BASE, LOGISTICS, MODULE_ACTORS, REACH, URL, act, client_for, create, load, qa_world, reception,
    sheet_dicts,
)

pytestmark = pytest.mark.django_db

ROUTES = {
    'central_to_a': ('central', 'a'),
    'a_to_central': ('a', 'central'),
    'a_to_b': ('a', 'b'),
    'legacy_to_a': ('legacy', 'a'),
}
OUTSIDERS = ('requester', 'root')


@pytest.fixture(autouse=True)
def _no_pdf_task():
    with mock.patch('apps.warehouse.views._enqueue_group_pdf_upload'):
        yield


@pytest.fixture
def world(db):
    w = qa_world()
    for store in (w.central, w.a, w.b, w.legacy):
        load(w, store, w.helmet, 20)
    return w


def send(world, route, user=None):
    origin, destination = ROUTES[route]
    response = create(
        world, user or world.chief, getattr(world, origin), getattr(world, destination), (world.helmet, 4),
    )
    return response


def a_transfer(world, route) -> int:
    response = send(world, route)
    assert response.status_code == 201, response.json()
    return response.json()['id']


def sees(actor, route):
    return bool(REACH[actor] & set(ROUTES[route]))


def refused(response, status, code=None):
    body = response.json()
    assert response.status_code == status, (status, response.status_code, body)
    assert body['error'] is True and body['status_code'] == status
    if code:
        assert body['code'] == code, body


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('actor', MODULE_ACTORS)
class TestMatrix:
    def test_read_detail_guide_list_and_export(self, world, actor, route):
        pk = a_transfer(world, route)
        client = client_for(getattr(world, actor))
        origin, destination = ROUTES[route]
        visible = sees(actor, route)

        for path in (f'{URL}{pk}/', f'{URL}{pk}/guide-pdf/'):
            response = client.get(path)
            if visible:
                assert response.status_code == 200, (path, response.content[:200])
            else:
                refused(response, 404, 'not_found')

        expected = {
            'all': visible,
            'incoming': actor in LOGISTICS or destination in REACH[actor],
            'outgoing': actor in LOGISTICS or origin in REACH[actor],
        }
        for direction, listed in expected.items():
            rows = client.get(f'{URL}?direction={direction}').json()['results']
            assert [r['id'] for r in rows] == ([pk] if listed else []), direction
        exported = sheet_dicts(client.get(f'{URL}export/'))
        assert len(exported) == (1 if visible else 0)

        # ?warehouse= is only for a warehouse of the scope, and the direction is relative to it.
        for name in ('central', 'a', 'b', 'legacy'):
            response = client.get(f'{URL}?warehouse={getattr(world, name).pk}')
            summary = client.get(f'{URL}summary/?warehouse={getattr(world, name).pk}')
            if name in REACH[actor]:
                assert [r['id'] for r in response.json()['results']] == (
                    [pk] if name in ROUTES[route] else []
                ), name
                assert summary.json()['incoming_in_transit'] == int(name == destination)
                assert summary.json()['outgoing_in_transit'] == int(name == origin)
            else:
                refused(response, 403, 'WAREHOUSE_FORBIDDEN')
                refused(summary, 403, 'WAREHOUSE_FORBIDDEN')

    def test_destinations(self, world, actor, route):
        data = client_for(getattr(world, actor)).get(f'{BASE}warehouses/destinations/')
        assert data.status_code == 200
        assert [w['id'] for w in data.json()] == [world.central.pk, world.a.pk, world.b.pk]
        assert all(set(w) == {'id', 'code', 'name', 'kind'} for w in data.json())

    def test_create(self, world, actor, route):
        origin, _destination = ROUTES[route]
        response = send(world, route, user=getattr(world, actor))
        if origin in REACH[actor]:
            assert response.status_code == 201, response.json()
        else:
            refused(response, 403, 'WAREHOUSE_FORBIDDEN')

    def test_receive_matches_can_receive(self, world, actor, route):
        pk = a_transfer(world, route)
        user = getattr(world, actor)
        allowed = ROUTES[route][1] in REACH[actor]
        flags = client_for(user).get(f'{URL}{pk}/')
        if sees(actor, route):
            assert flags.json()['can_receive'] is allowed
        response = act(user, pk, 'receive', reception((world.helmet, 4)))
        if not sees(actor, route):
            refused(response, 404, 'not_found')
        elif allowed:
            assert response.status_code == 200, response.json()
        else:
            refused(response, 403, 'WAREHOUSE_FORBIDDEN')

    def test_cancel_matches_can_cancel(self, world, actor, route):
        pk = a_transfer(world, route)
        user = getattr(world, actor)
        allowed = ROUTES[route][0] in REACH[actor] or actor == 'chief'
        if sees(actor, route):
            assert client_for(user).get(f'{URL}{pk}/').json()['can_cancel'] is allowed
        response = act(user, pk, 'cancel', {'reason': 'x'})
        if not sees(actor, route):
            refused(response, 404, 'not_found')
        elif allowed:
            assert response.status_code == 200, response.json()
        else:
            refused(response, 403, 'WAREHOUSE_FORBIDDEN')

    def test_resolve_matches_can_resolve(self, world, actor, route):
        pk = a_transfer(world, route)
        destination = getattr(world, ROUTES[route][1])
        receiver = {world.a.pk: world.keeper_a, world.b.pk: world.keeper_b}.get(destination.pk, world.central_keeper)
        assert act(receiver, pk, 'receive', reception((world.helmet, 1), note='x')).status_code == 200
        user = getattr(world, actor)
        allowed = actor in ('chief', 'supervisor') and actor != 'chief'     # the chief sent it
        listed = client_for(user).get(f'{URL}?pending_resolution=true').json()['results']
        if sees(actor, route):
            assert [r['can_resolve'] for r in listed] == [allowed]
        response = act(user, pk, 'resolve-difference', {'action': 'WRITE_OFF', 'note': 'x'})
        if actor not in ('chief', 'supervisor'):
            refused(response, 403, 'WAREHOUSE_FORBIDDEN')
        elif actor == 'chief':
            refused(response, 403, 'RESOLUTION_REQUIRES_OTHER_PERSON')
        else:
            assert response.status_code == 200, response.json()


@pytest.mark.parametrize('actor', OUTSIDERS + ('anonymous',))
def test_outsiders_and_anonymous_change_nothing(world, actor):
    pk = a_transfer(world, 'central_to_a')
    client = client_for(None if actor == 'anonymous' else getattr(world, actor))
    status = 401 if actor == 'anonymous' else 403
    for path in ('', 'summary/', 'export/', f'{pk}/', f'{pk}/guide-pdf/'):
        assert client.get(f'{URL}{path}').status_code == status, path
    assert client.get(f'{BASE}warehouses/destinations/').status_code == status
    body = {
        'origin': world.central.pk, 'destination': world.a.pk,
        'items': [{'inventory': world.helmet.pk, 'quantity': '1'}],
    }
    assert client.post(URL, body, format='json').status_code == status
    for action, data in (
        ('receive', reception((world.helmet, 4))), ('cancel', {'reason': 'x'}),
        ('resolve-difference', {'action': 'WRITE_OFF', 'note': 'x'}),
    ):
        assert client.post(f'{URL}{pk}/{action}/', data, format='json').status_code == status, action
    assert client_for(world.chief).get(f'{URL}{pk}/').json()['status'] == 'IN_TRANSIT'


@pytest.mark.parametrize('pk', ['999999', '0', '999999999999999999', '9999999999999999999999', 'abc', '-1', '1e3'])
def test_unknown_ids_are_404(world, pk):
    a_transfer(world, 'central_to_a')
    client = client_for(world.chief)
    for method, path in (
        (client.get, ''), (client.get, 'guide-pdf/'), (client.post, 'receive/'),
        (client.post, 'cancel/'), (client.post, 'resolve-difference/'),
    ):
        assert method(f'{URL}{pk}/{path}').status_code == 404, (pk, path)


def test_an_id_out_of_scope_looks_exactly_like_one_that_does_not_exist(world):
    pk = a_transfer(world, 'central_to_a')
    client = client_for(world.keeper_b)
    real, ghost = client.get(f'{URL}{pk}/'), client.get(f'{URL}{pk + 1000}/')
    assert real.status_code == ghost.status_code == 404
    assert real.json() == ghost.json()


def test_the_vouchers_of_each_side_stay_on_its_side(world):
    pk = a_transfer(world, 'central_to_a')
    data = act(world.keeper_a, pk, 'receive', reception((world.helmet, 4))).json()
    out_group, in_group = data['out_group_id'], data['in_group_id']

    for user, own, foreign in (
        (world.central_keeper, out_group, in_group), (world.keeper_a, in_group, out_group),
    ):
        client = client_for(user)
        for suffix in ('voucher/', 'pdf/'):
            assert client.get(f'{BASE}movements/groups/{own}/{suffix}').status_code == 200
            assert client.get(f'{BASE}movements/groups/{foreign}/{suffix}').status_code == 404
    listed = client_for(world.keeper_a).get(f'{BASE}movements/?transfers=true&warehouse={world.central.pk}')
    refused(listed, 403, 'WAREHOUSE_FORBIDDEN')
