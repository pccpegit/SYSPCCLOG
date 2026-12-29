"""
Warehouse — SYSPCC-043: the single source of "which warehouse".
"""

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.enums import WarehouseKindChoices


class Warehouse(models.Model):
    """
    A physical (or historical) warehouse. Stock, movements, dispatches and imports point here.

    ``code`` is stable: ``CENTRAL`` must never change (the import idempotency keys use that
    string), a project warehouse is ``OBRA-<project.code>``, and ``SITE`` / ``OFFICE`` /
    ``OFFICE-<department.code>`` hold the stock that existed before warehouses were entities.
    """

    code = models.CharField(_('código'), max_length=40, unique=True)
    name = models.CharField(_('nombre'), max_length=200)
    kind = models.CharField(_('clase'), max_length=10, choices=WarehouseKindChoices.choices)
    project = models.ForeignKey(
        'core.Project',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='warehouses',
        verbose_name=_('proyecto'),
        help_text=_('Obligatorio solo en los almacenes de proyecto.'),
    )
    department = models.ForeignKey(
        'core.Department',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='warehouses',
        verbose_name=_('departamento'),
        help_text=_('Solo para almacenes de oficina.'),
    )
    is_active = models.BooleanField(_('activo'), default=True)
    # SYSPCC-048. Only a PROJECT warehouse uses it. ``db_default``: the previous release keeps
    # inserting warehouses without knowing the column while a deployment runs.
    receives_request_deliveries = models.BooleanField(
        _('recibe los despachos de requerimientos'), default=False, db_default=False,
        help_text=_(
            'Si está activo, lo que el Almacén Central entrega para un requerimiento de '
            'Operaciones de esta obra viaja como traslado a este almacén.'
        ),
    )
    created_by = models.ForeignKey(
        'core.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_warehouses',
        verbose_name=_('creado por'),
    )
    created_at = models.DateTimeField(_('creado el'), auto_now_add=True)
    updated_at = models.DateTimeField(_('actualizado el'), auto_now=True)

    class Meta:
        db_table = 'warehouses'
        verbose_name = _('almacén')
        verbose_name_plural = _('almacenes')
        ordering = ['code']
        constraints = [
            models.UniqueConstraint(
                fields=['kind'],
                condition=models.Q(kind=WarehouseKindChoices.CENTRAL),
                name='uniq_warehouse_single_central',
                violation_error_message=_('Ya existe un Almacén Central.'),
            ),
            # One warehouse per project today; dropping this constraint allows several.
            models.UniqueConstraint(
                fields=['project'],
                condition=models.Q(kind=WarehouseKindChoices.PROJECT),
                name='uniq_warehouse_per_project',
                violation_error_message=_('Este proyecto ya tiene un almacén.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind=WarehouseKindChoices.PROJECT, project__isnull=False)
                    | (~models.Q(kind=WarehouseKindChoices.PROJECT) & models.Q(project__isnull=True))
                ),
                name='chk_warehouse_project_kind',
                violation_error_message=_('Indique el proyecto solo en los almacenes de proyecto.'),
            ),
            models.CheckConstraint(
                condition=models.Q(department__isnull=True) | models.Q(kind=WarehouseKindChoices.OFFICE),
                name='chk_warehouse_department_kind',
                violation_error_message=_('El departamento solo corresponde a los almacenes de oficina.'),
            ),
            # ``CENTRAL`` is the Central and the Central is ``CENTRAL``: the pool is found by
            # kind and the import keys by code, so they must never drift apart.
            models.CheckConstraint(
                condition=(
                    models.Q(code='CENTRAL', kind=WarehouseKindChoices.CENTRAL)
                    | (~models.Q(code='CENTRAL') & ~models.Q(kind=WarehouseKindChoices.CENTRAL))
                ),
                name='chk_warehouse_central_code',
                violation_error_message=_('El código CENTRAL es exclusivo del Almacén Central.'),
            ),
        ]

    def __str__(self) -> str:
        return f'{self.code} - {self.name}'
