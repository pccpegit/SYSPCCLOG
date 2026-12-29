"""SYSPCC-043 — point to its warehouse every row that still has none. Idempotent.

    python manage.py sync_warehouse_fk

Pods of the previous release keep writing while a deployment runs: their stock, vales,
movements, dispatches and imports have no warehouse. The predeploy job runs this after
``migrate``; run it once more after the pods are swapped. It runs the backfill of migration
0016 (one transaction; on PostgreSQL it holds back writes to those five tables while it works).
"""
import importlib
import logging

from django.apps import apps as django_apps
from django.core.management.base import BaseCommand, CommandError

from apps.warehouse.models import (
    InventoryImport, InventoryMovement, InventoryStock, MovementGroup, WarehouseDispatch,
)

logger = logging.getLogger(__name__)

# The package name starts with a digit, so it cannot be imported with a statement.
backfill = importlib.import_module('apps.warehouse.migrations.0016_backfill_warehouses')

_WAREHOUSE_FIELDS = (
    (InventoryStock, 'warehouse'),
    (MovementGroup, 'warehouse_obj'),
    (InventoryMovement, 'warehouse_obj'),
    (WarehouseDispatch, 'origin_warehouse'),
    (InventoryImport, 'warehouse_obj'),
)


class Command(BaseCommand):
    help = 'Asigna almacén a las filas que aún no lo tienen (idempotente).'

    def handle(self, *args, **options):
        # Without pending rows there is nothing to do, and no reason to lock the tables.
        if not any(
            model.objects.filter(**{f'{field}__isnull': True}).exists()
            for model, field in _WAREHOUSE_FIELDS
        ):
            self.stdout.write('sync_warehouse_fk: nada que sincronizar.')
            return

        try:
            summary = backfill.backfill_warehouses(django_apps)
        except backfill.BackfillError as exc:
            logger.error('warehouse.sync_fk.failed reason=%s', exc)
            raise CommandError(str(exc)) from exc

        # In the message: the production formatter does not print ``extra`` fields.
        logger.info('warehouse.sync_fk.ok %s', ' '.join(f'{key}={value}' for key, value in summary.items()))
        self.stdout.write(self.style.SUCCESS(
            'sync_warehouse_fk: ' + ', '.join(f'{key}={value}' for key, value in summary.items())
        ))
