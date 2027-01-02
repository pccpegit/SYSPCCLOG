"""
SYSPCC-051: the stock the RQ module shows (catalog of the requester, availability report, RQ
master) is the AVAILABLE stock of the Central: what is lent or unserviceable is not offered.
"""
from decimal import Decimal

import pytest

from apps.warehouse.models import InventoryStock

from .catalog_fixtures import (  # noqa: F401  (fixtures)
    client_for,
    logistics_chief,
    make_inventory,
    make_item,
    make_stock,
    ops_rq,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def tool(db):
    item = make_inventory('AVQ-001', 'Amoladora de prueba')
    make_stock(item, 10)
    return item


def hold(item, loaned=0, unserviceable=0):
    InventoryStock.objects.filter(inventory=item).update(
        loaned_quantity=Decimal(loaned), unserviceable_quantity=Decimal(unserviceable),
    )


HELD = [(0, 0, 10), (3, 2, 5), (10, 0, 0)]


@pytest.mark.parametrize('loaned, broken, available', HELD)
def test_request_catalog_offers_the_available(tool, requester, loaned, broken, available):
    hold(tool, loaned, broken)
    response = client_for(requester).get('/api/v1/request-catalog/?search=amoladora')
    assert response.status_code == 200, response.content
    body = response.json()
    rows = body['results'] if isinstance(body, dict) else body
    assert Decimal(rows[0]['available']) == available


@pytest.mark.parametrize('loaned, broken, available', HELD)
def test_availability_report_and_master(
    tool, ops_rq, logistics_chief, loaned, broken, available,
):
    make_item(ops_rq, 1, quantity=8, inventory_item=tool, confirmed=True)
    hold(tool, loaned, broken)
    client = client_for(logistics_chief)

    line = client.get(f'/api/v1/requests/{ops_rq.pk}/stock-availability/').json()['items'][0]
    assert Decimal(line['available_central']) == available
    assert Decimal(line['available_net']) == available
    assert Decimal(line['shortfall']) == max(8 - available, 0)

    from apps.rq.services.request_master import build_rows, detail_queryset

    rows = build_rows(list(detail_queryset().filter(request=ops_rq)))
    assert rows[0]['central_stock'] == available
