"""
SYSPCC-048: migration 0018 (one additive column) applies, reverts and applies again, and the
database fills it for who does not know it (the previous release during a deployment).
"""
import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.warehouse.models import Warehouse

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [('warehouse', '0017_warehouse_transfers')]
COLUMN = 'receives_request_deliveries'


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def _columns() -> set:
    with connection.cursor() as cursor:
        return {
            column.name
            for column in connection.introspection.get_table_description(
                cursor, Warehouse._meta.db_table)
        }


def _insert_like_the_previous_release(code):
    """An INSERT that does not name the new column."""
    now = timezone.now()
    with connection.cursor() as cursor:
        cursor.execute(
            f'INSERT INTO {Warehouse._meta.db_table} '
            '(code, name, kind, is_active, created_at, updated_at) '
            'VALUES (%s, %s, %s, %s, %s, %s)',
            [code, 'Almacén de la versión anterior', 'OFFICE', True, now, now],
        )


def test_apply_revert_apply():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        assert COLUMN in _columns()
        for _ in range(2):
            _migrate(BEFORE)
            assert COLUMN not in _columns()
            _migrate(latest)
            assert COLUMN in _columns()
    finally:
        _migrate(latest)


def test_rows_from_before_and_inserts_without_the_column_are_off():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        _migrate(BEFORE)
        _insert_like_the_previous_release('Q7-BEFORE')
        _migrate(latest)
        _insert_like_the_previous_release('Q7-AFTER')

        rows = Warehouse.objects.filter(code__startswith='Q7-').order_by('code')
        assert [(row.code, row.receives_request_deliveries) for row in rows] == [
            ('Q7-AFTER', False), ('Q7-BEFORE', False)]
    finally:
        _migrate(latest)
        Warehouse.objects.filter(code__startswith='Q7-').delete()
