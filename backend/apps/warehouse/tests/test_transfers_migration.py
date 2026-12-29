"""SYSPCC-047: migration 0017 (additive) applies, reverts and applies again."""
import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [('warehouse', '0016_backfill_warehouses')]
TABLES = {'warehouse_transfers', 'warehouse_transfer_items'}


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def _tables() -> set:
    with connection.cursor() as cursor:
        return set(connection.introspection.table_names(cursor)) & TABLES


def test_apply_revert_apply():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        assert _tables() == TABLES
        for _ in range(2):
            _migrate(BEFORE)
            assert _tables() == set()
            _migrate(latest)
            assert _tables() == TABLES
    finally:
        _migrate(latest)
