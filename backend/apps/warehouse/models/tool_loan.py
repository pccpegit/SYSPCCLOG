"""
Tool and equipment loans, and unserviceable units (SYSPCC-052).

A loan is custody, not consumption: what is lent or unserviceable stays inside
``InventoryStock.quantity`` and is counted apart in ``loaned_quantity`` /
``unserviceable_quantity``. Nothing here creates a movement; every change goes through
``apps/warehouse/services/tool_loans.py``.

The CHECK constraints are not deferrable: the columns of one state change must be written in
the same UPDATE.
"""
from decimal import Decimal

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.enums import (
    OutOfServiceReasonChoices,
    OutOfServiceResolutionChoices,
    ToolLoanKindChoices,
    ToolReturnConditionChoices,
)


def _as_read(quantity) -> str:
    """``2`` instead of ``2.000``, like every message of the module."""
    from apps.warehouse.services.movements import format_quantity    # services import the models

    return format_quantity(quantity)


def _quantity(verbose_name, **kwargs):
    return models.DecimalField(verbose_name, max_digits=12, decimal_places=3, **kwargs)


class ToolLoan(models.Model):
    """
    One row per item handed to a worker. Three states, enforced by ``chk_toolloan_state``:
    open (``closed_at`` null), returned (closed, everything back) and cancelled (closed,
    nothing back). ``closed_at`` null is the only test for "still open".
    """

    warehouse = models.ForeignKey(
        'warehouse.Warehouse', on_delete=models.PROTECT, related_name='tool_loans',
        db_index=False, verbose_name=_('almacén'),                 # composite index
    )
    inventory = models.ForeignKey(
        'warehouse.Inventory', on_delete=models.PROTECT, related_name='tool_loans',
        db_index=False, verbose_name=_('ítem de inventario'),      # composite index
    )
    quantity = _quantity(_('cantidad'))
    # Returned OK + damaged + lost.
    closed_quantity = _quantity(_('cantidad devuelta (incluye dañada o perdida)'), default=0)

    # The link is optional; the name and position are a snapshot that outlives it.
    personal = models.ForeignKey(
        'core.Personal', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='tool_loans', verbose_name=_('ficha de personal'),
    )
    worker_name = models.CharField(_('trabajador'), max_length=255)
    worker_position = models.CharField(_('cargo'), max_length=200, blank=True)
    # "p:<id>" or the normalised name: groups the loans of one worker.
    worker_key = models.CharField(_('clave del trabajador'), max_length=255)

    kind = models.CharField(
        _('tipo de préstamo'), max_length=10, choices=ToolLoanKindChoices.choices,
        default=ToolLoanKindChoices.REGULAR,
    )
    loan_date = models.DateField(_('fecha de préstamo'))
    due_date = models.DateField(_('fecha de devolución prevista'), null=True, blank=True)
    note = models.CharField(_('nota'), max_length=300, blank=True)

    closed_at = models.DateTimeField(_('cerrado el'), null=True, blank=True)
    cancelled_at = models.DateTimeField(_('anulado el'), null=True, blank=True)
    cancelled_by = models.ForeignKey(
        'core.User', on_delete=models.PROTECT, null=True, blank=True,
        related_name='cancelled_tool_loans', verbose_name=_('anulado por'),
    )
    cancel_reason = models.CharField(_('motivo de anulación'), max_length=300, blank=True)

    # Idempotency: one key per submitted form (no default, the caller must send it).
    request_key = models.UUIDField(_('clave de envío'))
    registered_by = models.ForeignKey(
        'core.User', on_delete=models.PROTECT, related_name='registered_tool_loans',
        verbose_name=_('registrado por'),
    )
    created_at = models.DateTimeField(_('creado el'), auto_now_add=True)

    class Meta:
        db_table = 'warehouse_tool_loans'
        verbose_name = _('préstamo')
        verbose_name_plural = _('préstamos')
        ordering = ['-loan_date', '-pk']
        indexes = [
            models.Index(
                fields=['warehouse', 'closed_at', 'due_date'], name='toolloan_wh_closed_due_idx',
            ),
            models.Index(fields=['warehouse', 'worker_key'], name='toolloan_wh_worker_idx'),
            models.Index(fields=['inventory', 'closed_at'], name='toolloan_inv_closed_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['request_key', 'inventory'], name='uniq_toolloan_request_item',
                violation_error_message=_('Este préstamo ya fue registrado.'),
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name='chk_toolloan_quantity_positive',
                violation_error_message=_('La cantidad prestada debe ser mayor que cero.'),
            ),
            models.CheckConstraint(
                condition=models.Q(
                    closed_quantity__gte=0, closed_quantity__lte=models.F('quantity'),
                ),
                name='chk_toolloan_closed_range',
                violation_error_message=_('Lo devuelto debe estar entre cero y lo prestado.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        closed_at__isnull=True, cancelled_at__isnull=True,
                        closed_quantity__lt=models.F('quantity'),
                    )
                    | models.Q(
                        closed_at__isnull=False, cancelled_at__isnull=True,
                        closed_quantity=models.F('quantity'),
                    )
                    | models.Q(
                        closed_at__isnull=False, cancelled_at__isnull=False, closed_quantity=0,
                    )
                ),
                name='chk_toolloan_state',
                violation_error_message=_(
                    'El cierre del préstamo no corresponde a lo devuelto o a su anulación.'
                ),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        cancelled_at__isnull=True, cancelled_by__isnull=True, cancel_reason='',
                    )
                    | (models.Q(cancelled_at__isnull=False, cancelled_by__isnull=False)
                       & ~models.Q(cancel_reason=''))
                ),
                name='chk_toolloan_cancel_data',
                violation_error_message=_('La anulación requiere responsable, fecha y motivo.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(due_date__isnull=True)
                    | models.Q(due_date__gte=models.F('loan_date'))
                ),
                name='chk_toolloan_due_date',
                violation_error_message=_(
                    'La devolución prevista no puede ser anterior al préstamo.'
                ),
            ),
            models.CheckConstraint(
                condition=~models.Q(worker_name=''), name='chk_toolloan_worker_name',
                violation_error_message=_('Indique el trabajador.'),
            ),
            models.CheckConstraint(
                condition=~models.Q(worker_key=''), name='chk_toolloan_worker_key',
                violation_error_message=_('Falta la clave del trabajador.'),
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=ToolLoanKindChoices.values),
                name='chk_toolloan_kind_valid',
                violation_error_message=_('Tipo de préstamo no válido.'),
            ),
        ]

    @property
    def is_open(self) -> bool:
        return self.closed_at is None

    @property
    def pending_quantity(self) -> Decimal:
        """Still in the worker's hands (zero once returned or cancelled)."""
        return self.quantity - self.closed_quantity if self.is_open else Decimal('0')

    def __str__(self) -> str:
        return f'{self.worker_name}: {self.inventory.product_code} × {_as_read(self.quantity)}'


class ToolReturn(models.Model):
    """One return event; a loan may be returned in parts."""

    loan = models.ForeignKey(
        ToolLoan, on_delete=models.PROTECT, related_name='returns', verbose_name=_('préstamo'),
    )
    quantity = _quantity(_('cantidad'))
    condition = models.CharField(
        _('condición'), max_length=10, choices=ToolReturnConditionChoices.choices,
        default=ToolReturnConditionChoices.OK,
    )
    returned_on = models.DateField(_('fecha de devolución'))
    note = models.CharField(_('nota'), max_length=300, blank=True)
    received_by = models.ForeignKey(
        'core.User', on_delete=models.PROTECT, related_name='received_tool_returns',
        verbose_name=_('recibido por'),
    )
    created_at = models.DateTimeField(_('creado el'), auto_now_add=True)

    class Meta:
        db_table = 'warehouse_tool_returns'
        verbose_name = _('devolución de préstamo')
        verbose_name_plural = _('devoluciones de préstamos')
        ordering = ['pk']
        indexes = [
            # "Returned today": few rows per day, the warehouse is filtered through the loan.
            models.Index(fields=['returned_on'], name='toolreturn_returned_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name='chk_toolreturn_quantity_positive',
                violation_error_message=_('La cantidad devuelta debe ser mayor que cero.'),
            ),
            models.CheckConstraint(
                condition=models.Q(condition__in=ToolReturnConditionChoices.values),
                name='chk_toolreturn_condition_valid',
                violation_error_message=_('Condición de devolución no válida.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(condition=ToolReturnConditionChoices.OK) | ~models.Q(note='')
                ),
                name='chk_toolreturn_note_required',
                violation_error_message=_('Explique en la nota qué se dañó o se perdió.'),
            ),
        ]

    def __str__(self) -> str:
        return f'Devolución {self.pk}: {_as_read(self.quantity)} ({self.get_condition_display()})'


class ToolOutOfService(models.Model):
    """
    Damaged or lost units, counted in ``InventoryStock.unserviceable_quantity`` while pending.
    Repairing or writing off a part splits the record in two.
    """

    warehouse = models.ForeignKey(
        'warehouse.Warehouse', on_delete=models.PROTECT, related_name='out_of_service',
        db_index=False, verbose_name=_('almacén'),                 # composite index
    )
    inventory = models.ForeignKey(
        'warehouse.Inventory', on_delete=models.PROTECT, related_name='out_of_service',
        verbose_name=_('ítem de inventario'),
    )
    quantity = _quantity(_('cantidad'))
    reason = models.CharField(
        _('motivo'), max_length=10, choices=OutOfServiceReasonChoices.choices,
    )
    note = models.CharField(_('nota'), max_length=300)
    reported_on = models.DateField(_('fecha del reporte'))
    reported_by = models.ForeignKey(
        'core.User', on_delete=models.PROTECT, related_name='reported_out_of_service',
        verbose_name=_('reportado por'),
    )
    # Not unique: the two halves of a split record keep the same origin.
    source_return = models.ForeignKey(
        ToolReturn, on_delete=models.PROTECT, null=True, blank=True,
        related_name='out_of_service', verbose_name=_('devolución de origen'),
    )

    resolution = models.CharField(
        _('resolución'), max_length=20, choices=OutOfServiceResolutionChoices.choices,
        blank=True,
    )
    resolved_on = models.DateField(_('fecha de resolución'), null=True, blank=True)
    resolved_by = models.ForeignKey(
        'core.User', on_delete=models.PROTECT, null=True, blank=True,
        related_name='resolved_out_of_service', verbose_name=_('resuelto por'),
    )
    resolution_note = models.CharField(_('nota de la resolución'), max_length=300, blank=True)
    # The negative adjustment of a write-off.
    adjustment = models.ForeignKey(
        'warehouse.InventoryMovement', on_delete=models.PROTECT, null=True, blank=True,
        related_name='out_of_service_write_offs', verbose_name=_('ajuste de baja'),
    )
    created_at = models.DateTimeField(_('creado el'), auto_now_add=True)

    class Meta:
        db_table = 'warehouse_out_of_service'
        verbose_name = _('registro de inoperativo')
        verbose_name_plural = _('registros de inoperativos')
        ordering = ['-reported_on', '-pk']
        indexes = [
            models.Index(
                fields=['warehouse', 'resolution', '-reported_on'], name='toolout_wh_resolution_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name='chk_toolout_quantity_positive',
                violation_error_message=_('La cantidad inoperativa debe ser mayor que cero.'),
            ),
            models.CheckConstraint(
                condition=~models.Q(note=''), name='chk_toolout_note_required',
                violation_error_message=_('La nota es obligatoria.'),
            ),
            models.CheckConstraint(
                condition=models.Q(reason__in=OutOfServiceReasonChoices.values),
                name='chk_toolout_reason_valid',
                violation_error_message=_('Motivo no válido.'),
            ),
            models.CheckConstraint(
                condition=models.Q(resolution__in=['', *OutOfServiceResolutionChoices.values]),
                name='chk_toolout_resolution_valid',
                violation_error_message=_('Resolución no válida.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        resolution='', resolved_by__isnull=True, resolved_on__isnull=True,
                        resolution_note='',
                    )
                    | (~models.Q(resolution='')
                       & models.Q(resolved_by__isnull=False, resolved_on__isnull=False))
                ),
                name='chk_toolout_resolution_data',
                violation_error_message=_('La resolución requiere responsable y fecha.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(adjustment__isnull=True)
                    | models.Q(resolution=OutOfServiceResolutionChoices.WRITTEN_OFF)
                ),
                name='chk_toolout_adjustment',
                violation_error_message=_('El ajuste solo corresponde a una baja.'),
            ),
        ]

    def __str__(self) -> str:
        return (
            f'{self.inventory.product_code} × {_as_read(self.quantity)} ({self.get_reason_display()})'
        )
