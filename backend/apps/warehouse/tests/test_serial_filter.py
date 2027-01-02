"""SYSPCC-051: ``inventory/?serial_number=``, exact match for the repeated-serial warning."""
import pytest

from apps.warehouse.models import Inventory

from .conftest import client_for
from .transfer_world import BASE, build_world, load

pytestmark = pytest.mark.django_db

ITEMS = f'{BASE}inventory/'


@pytest.fixture
def world():
    return build_world()


@pytest.fixture
def equipment(world):
    def make(code, serial, description='TALADRO DE PRUEBA'):
        return Inventory.objects.create(
            product_code=code, description=description, unit='UND', serial_number=serial,
        )

    return [make('EQ-1', 'Ab-100'), make('EQ-2', 'AB-100', 'SIERRA'), make('EQ-3', 'AB-1000')]


def codes(user, **params):
    response = client_for(user).get(ITEMS, params)
    assert response.status_code == 200, response.data
    return [row['product_code'] for row in response.data['results']]


def test_exact_match_ignoring_case_and_surrounding_spaces(world, equipment):
    response = client_for(world.chief).get(ITEMS, {'serial_number': '  aB-100 '})
    assert response.data['count'] == 2
    first = response.data['results'][0]
    assert (first['product_code'], first['description'], first['serial_number']) == (
        'EQ-1', 'TALADRO DE PRUEBA', 'Ab-100',
    )
    assert first['id'] == equipment[0].pk


@pytest.mark.parametrize('partial', ['AB-10', '100', 'B-100', 'AB-100%', 'AB_100'])
def test_does_not_match_by_contains_nor_wildcards(world, equipment, partial):
    assert codes(world.chief, serial_number=partial) == []


@pytest.mark.parametrize('empty', ['', '   '])
def test_empty_does_not_filter(world, equipment, empty):
    assert codes(world.chief, serial_number=empty) == codes(world.chief)


def test_combines_with_search(world, equipment):
    assert codes(world.chief, serial_number='ab-100', search='sierra') == ['EQ-2']
    assert codes(world.chief, serial_number='ab-100', search='nada') == []


def test_a_site_keeper_finds_items_of_the_whole_catalog(world, equipment):
    load(world, world.central, equipment[0], 1)        # held by a warehouse they cannot see
    load(world, world.b, equipment[1], 1)
    assert codes(world.keeper_a, serial_number='AB-100') == ['EQ-1', 'EQ-2']
    # Also with their own warehouse selected: ``warehouse`` scopes the stock, not the catalog.
    assert codes(world.keeper_a, serial_number='AB-100', warehouse=world.a.pk) == ['EQ-1', 'EQ-2']
    rows = client_for(world.keeper_a).get(ITEMS, {'serial_number': 'AB-100'}).data['results']
    assert all(row['stocks'] == [] for row in rows)


@pytest.mark.parametrize('bad', ['x' * 101, 'AB‮1', 'A​B', 'AB\x00'])
def test_invalid_value_is_a_readable_400(world, equipment, bad):
    response = client_for(world.chief).get(ITEMS, {'serial_number': bad})
    assert response.status_code == 400, response.data
    assert list(response.data['detail']) == ['serial_number']
