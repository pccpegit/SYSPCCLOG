"""
Load site workers (DNI, fotocheck, name, position) from an Excel list (SYSPCC-052).

    python manage.py load_site_personnel --file lista.xlsx --project PROY-01 --dry-run
    python manage.py load_site_personnel --file lista.xlsx --project PROY-01

The output identifies rows by their Excel number: never names, DNI or fotocheck numbers.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.core.models import Project
from apps.core.services import site_personnel as service


class Command(BaseCommand):
    help = (
        'Carga el personal de obra (DNI, fotocheck, apellidos y nombres, cargo) desde un Excel. '
        'Crea los DNI nuevos y completa datos vacíos de los existentes; no reemplaza nombres ni datos de RR. HH. '
        'Todo o nada; use primero --dry-run.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--file', required=True, help='Ruta del libro .xlsx.')
        parser.add_argument('--sheet', help='Nombre de la hoja (por defecto, la primera).')
        parser.add_argument('--project', help='Código del proyecto que se asigna a quien no tenga uno.')
        parser.add_argument('--dry-run', action='store_true', help='Solo informa; no escribe nada.')
        parser.add_argument('--overwrite-badge', action='store_true',
                            help='Reemplaza el fotocheck registrado por el del libro cuando difieren.')
        parser.add_argument('--pad-dni', action='store_true',
                            help='Completa con un cero inicial los DNI guardados como número con 7 dígitos.')
        parser.add_argument('--skip-invalid', action='store_true',
                            help='Aplica las filas correctas y omite las rechazadas (por defecto no se aplica nada).')

    def handle(self, *args, **options):
        project = self._project(options['project'])
        try:
            rows = service.read_rows(Path(options['file']), sheet=options['sheet'], pad_dni=options['pad_dni'])
            result = service.load_site_personnel(
                rows, project=project, overwrite_badge=options['overwrite_badge'],
                dry_run=options['dry_run'], skip_invalid=options['skip_invalid'],
            )
        except service.PersonnelLoadError as exc:
            raise CommandError(str(exc)) from None
        except DatabaseError as exc:
            # The database message can quote a DNI: only its type is shown.
            raise CommandError(
                f'La base de datos rechazó la carga ({type(exc).__name__}); no se guardó nada. '
                'Vuelva a ejecutar el comando.'
            ) from None
        self._report(result, options)

    @staticmethod
    def _project(code):
        if code is None:
            return None
        project = Project.objects.filter(code__iexact=code.strip(), is_active=True).first()
        if project is None:
            raise CommandError('No existe un proyecto activo con el código indicado en --project.')
        return project

    def _report(self, result, options):
        write = self.stdout.write
        for outcome in result.outcomes:
            for error in outcome.errors:
                write(f'Fila {outcome.number}: rechazada. {error}')
            if outcome.action == service.TERMINATED:
                write(f'Fila {outcome.number}: trabajador cesado; no se modifica ni se reactiva.')
            if outcome.differences:
                write(f'Fila {outcome.number}: difiere de lo registrado (se conserva): {", ".join(outcome.differences)}.')

        changes = result.count(service.CREATE) + result.count(service.COMPLETE)
        rejected = result.count(service.REJECTED)
        labels = ('Creados', 'completados') if result.applied else ('Por crear', 'por completar')
        write(
            f'Filas leídas: {len(result.outcomes)}. '
            f'{labels[0]}: {result.count(service.CREATE)}; '
            f'{labels[1]}: {result.count(service.COMPLETE)}; '
            f'sin cambios: {result.count(service.UNCHANGED)}; '
            f'cesados: {result.count(service.TERMINATED)}; '
            f'rechazadas: {rejected}; '
            f'con diferencias: {result.with_differences}.'
        )
        if options['dry_run']:
            write('SIMULACIÓN (--dry-run): no se modificó nada.')
            if rejected and not options['skip_invalid']:
                write('Con filas rechazadas la carga no se aplicará: corríjalas o use --skip-invalid.')
        elif not result.applied:
            raise CommandError(
                f'Hay {rejected} fila(s) rechazada(s): no se guardó nada. Corríjalas o use --skip-invalid.'
            )
        elif not changes:
            write('No había cambios que aplicar.')
        else:
            write(self.style.SUCCESS('Carga aplicada.'))
