"""Re-point the historical site pool to the warehouse of a project (SYSPCC-045)."""
from django.core.management.base import BaseCommand, CommandError

from apps.warehouse.services.legacy_assignment import AssignmentError, assign_legacy_site_warehouse


class Command(BaseCommand):
    help = (
        'Pasa el stock y los movimientos del almacén de obra histórico (sin proyecto) al almacén '
        'de obra del proyecto indicado, sin crear movimientos. Conviene ejecutarlo sin actividad en esos '
        'almacenes (nadie registrando ingresos ni egresos); use primero --dry-run.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--project', required=True, help='Código del proyecto cuyo almacén de obra recibe el histórico.')
        parser.add_argument('--dry-run', action='store_true', help='Solo muestra lo que haría.')

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        try:
            result = assign_legacy_site_warehouse(options['project'], dry_run=dry_run)
        except AssignmentError as exc:
            raise CommandError(str(exc)) from exc

        if not any(result[key] for key in ('stock_rows', 'movement_groups', 'movements', 'dispatches')):
            self.stdout.write('No hay nada que asignar: el almacén histórico no tiene registros.')
            return
        summary = (
            f"destino={result['target']} filas de stock={result['stock_rows']} "
            f"(sumadas={result['stock_merged']}) cantidad={result['quantity']} "
            f"vales={result['movement_groups']} movimientos={result['movements']} "
            f"despachos={result['dispatches']} préstamos={result['tool_loans']} "
            f"inoperativos={result['out_of_service']}"
        )
        if dry_run:
            self.stdout.write(f'SIMULACIÓN, no se modificó nada: {summary}')
        else:
            self.stdout.write(self.style.SUCCESS(f'Asignado: {summary}'))
