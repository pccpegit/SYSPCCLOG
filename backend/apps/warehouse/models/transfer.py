"""
Transfers between warehouses (SYSPCC-047).

The origin registers an exit (with its guide ``GR-``) and the destination confirms the reception.
In between the material is "in transit": it is in no warehouse. Nothing is ever deleted: a
cancellation or a settled difference creates counter-entries.
"""
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import TransferResolutionChoices, TransferStatusChoices


def _user_fk(related_name, verbose_name):
    return models.ForeignKey(
        'core.User', on_delete=models.PROTECT, null=True, blank=True,
        related_name=related_name, verbose_name=verbose_name,
    )


def _group_fk(related_name, verbose_name, **kwargs):
    return models.OneToOneField(
        'warehouse.MovementGroup', on_delete=models.PROTECT, related_name=related_name,
        verbose_name=verbose_name, **kwargs,
    )


class WarehouseTransfer(models.Model):
    origin = models.ForeignKey(
        'warehouse.Warehouse', on_delete=models.PROTECT, related_name='transfers_out',
        db_index=False, verbose_name=_('almacén de origen'),      # composite index
    )
    destination = models.ForeignKey(
        'warehouse.Warehouse', on_delete=models.PROTECT, related_name='transfers_in',
        db_index=False, verbose_name=_('almacén de destino'),     # composite index
    )
    status = models.CharField(
        _('estado'), max_length=30, choices=TransferStatusChoices.choices,
        default=TransferStatusChoices.IN_TRANSIT,
    )

    # Vouchers: the exit (carries the guide), the reception and the two counter-entries.
    out_group = _group_fk('transfer_out', _('vale de salida'))
    in_group = _group_fk('transfer_in', _('vale de recepción'), null=True, blank=True)
    cancel_group = _group_fk('transfer_cancel', _('vale de anulación'), null=True, blank=True)
    return_group = _group_fk('transfer_return', _('vale de devolución'), null=True, blank=True)

    notes = models.TextField(_('observaciones'), blank=True)
    created_by = models.ForeignKey(
        'core.User', on_delete=models.PROTECT, related_name='created_transfers',
        verbose_name=_('enviado por'),
    )
    created_at = models.DateTimeField(_('creado el'), auto_now_add=True)

    received_by = _user_fk('received_transfers', _('recibido por'))
    received_at = models.DateTimeField(_('recibido el'), null=True, blank=True)
    reception_date = models.DateField(_('fecha de recepción'), null=True, blank=True)
    difference_note = models.TextField(_('nota de la diferencia'), blank=True)

    cancelled_by = _user_fk('cancelled_transfers', _('anulado por'))
    cancelled_at = models.DateTimeField(_('anulado el'), null=True, blank=True)
    cancel_reason = models.TextField(_('motivo de anulación'), blank=True)

    resolution = models.CharField(
        _('conciliación'), max_length=20, choices=TransferResolutionChoices.choices, blank=True,
    )
    resolution_note = models.TextField(_('nota de la conciliación'), blank=True)
    resolved_by = _user_fk('resolved_transfers', _('conciliado por'))
    resolved_at = models.DateTimeField(_('conciliado el'), null=True, blank=True)

    # Reserved: a later stage links a transfer to the request it serves.
    request = models.ForeignKey(
        'rq.Request', on_delete=models.PROTECT, null=True, blank=True,
        related_name='warehouse_transfers', verbose_name=_('requerimiento'),
    )

    class Meta:
        db_table = 'warehouse_transfers'
        verbose_name = _('traslado entre almacenes')
        verbose_name_plural = _('traslados entre almacenes')
        ordering = ['-created_at', '-pk']
        indexes = [
            models.Index(fields=['origin', 'status'], name='transfer_origin_status_idx'),
            models.Index(fields=['destination', 'status'], name='transfer_dest_status_idx'),
            models.Index(fields=['status', '-created_at'], name='transfer_status_created_idx'),
            models.Index(fields=['-created_at', '-id'], name='transfer_created_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(origin=models.F('destination')),
                name='chk_transfer_distinct_warehouses',
                violation_error_message=_('El origen y el destino deben ser almacenes distintos.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(resolution='')
                    | models.Q(status=TransferStatusChoices.RECEIVED_WITH_DIFFERENCE)
                ),
                name='chk_transfer_resolution_status',
                violation_error_message=_('Solo se concilia un traslado recibido con diferencia.'),
            ),
            # The state and its data must agree, whatever writes the row.
            models.CheckConstraint(
                condition=models.Q(status__in=TransferStatusChoices.values),
                name='chk_transfer_status_valid',
                violation_error_message=_('Estado de traslado no válido.'),
            ),
            models.CheckConstraint(
                condition=models.Q(resolution__in=['', *TransferResolutionChoices.values]),
                name='chk_transfer_resolution_valid',
                violation_error_message=_('Tipo de conciliación no válido.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status__in=['RECEIVED', 'RECEIVED_WITH_DIFFERENCE'],
                        received_by__isnull=False, received_at__isnull=False,
                        reception_date__isnull=False,
                    )
                    | models.Q(
                        status__in=['IN_TRANSIT', 'CANCELLED'], received_by__isnull=True,
                        received_at__isnull=True, reception_date__isnull=True, in_group__isnull=True,
                    )
                ),
                name='chk_transfer_reception_data',
                violation_error_message=_('Los datos de recepción no corresponden al estado del traslado.'),
            ),
            models.CheckConstraint(
                condition=~models.Q(status='RECEIVED') | models.Q(in_group__isnull=False),
                name='chk_transfer_received_voucher',
                violation_error_message=_('Un traslado recibido debe tener su vale de recepción.'),
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(status='RECEIVED_WITH_DIFFERENCE') & ~models.Q(difference_note=''))
                    | (~models.Q(status='RECEIVED_WITH_DIFFERENCE') & models.Q(difference_note=''))
                ),
                name='chk_transfer_difference_note',
                violation_error_message=_('La nota de diferencia es obligatoria solo si hubo diferencia.'),
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(
                        status='CANCELLED', cancel_group__isnull=False, cancelled_by__isnull=False,
                        cancelled_at__isnull=False,
                    ) & ~models.Q(cancel_reason=''))
                    | (~models.Q(status='CANCELLED') & models.Q(
                        cancel_group__isnull=True, cancelled_by__isnull=True,
                        cancelled_at__isnull=True, cancel_reason='',
                    ))
                ),
                name='chk_transfer_cancel_data',
                violation_error_message=_('Los datos de anulación no corresponden al estado del traslado.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        resolution='', resolution_note='', resolved_by__isnull=True,
                        resolved_at__isnull=True,
                    )
                    | (~models.Q(resolution='') & ~models.Q(resolution_note='')
                       & models.Q(resolved_by__isnull=False, resolved_at__isnull=False))
                ),
                name='chk_transfer_resolution_data',
                violation_error_message=_('La conciliación requiere responsable, fecha y nota.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(resolution='RETURN_TO_ORIGIN', return_group__isnull=False)
                    | (~models.Q(resolution='RETURN_TO_ORIGIN') & models.Q(return_group__isnull=True))
                ),
                name='chk_transfer_return_voucher',
                violation_error_message=_('El vale de devolución solo corresponde a «Devolver al origen».'),
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(in_group=models.F('out_group'))
                    & ~models.Q(cancel_group=models.F('out_group'))
                    & ~models.Q(return_group=models.F('out_group'))
                    & ~models.Q(return_group=models.F('in_group'))
                ),
                name='chk_transfer_distinct_vouchers',
                violation_error_message=_('Cada vale del traslado debe ser distinto.'),
            ),
        ]

    @property
    def transfer_number(self) -> str:
        """``TR-AAAA-NNNNNN``: derived from the id (year of creation, Lima); no counter."""
        return f'TR-{timezone.localtime(self.created_at).year}-{self.pk:06d}'

    def __str__(self) -> str:
        return self.transfer_number


class WarehouseTransferItem(models.Model):
    transfer = models.ForeignKey(
        WarehouseTransfer, on_delete=models.CASCADE, related_name='items', db_index=False,
        verbose_name=_('traslado'),                                # unique constraint
    )
    inventory = models.ForeignKey(
        'warehouse.Inventory', on_delete=models.PROTECT, related_name='transfer_items',
        verbose_name=_('ítem de inventario'),
    )
    quantity_sent = models.DecimalField(_('cantidad enviada'), max_digits=12, decimal_places=3)
    quantity_received = models.DecimalField(
        _('cantidad recibida'), max_digits=12, decimal_places=3, null=True, blank=True,
    )
    line_note = models.CharField(_('nota de la línea'), max_length=500, blank=True)

    class Meta:
        db_table = 'warehouse_transfer_items'
        verbose_name = _('línea de traslado')
        verbose_name_plural = _('líneas de traslado')
        ordering = ['pk']
        constraints = [
            models.UniqueConstraint(
                fields=['transfer', 'inventory'], name='uniq_transferitem_item',
                violation_error_message=_('Cada ítem va en una sola línea del traslado.'),
            ),
            models.CheckConstraint(
                condition=models.Q(quantity_sent__gt=0), name='chk_transferitem_sent_positive',
                violation_error_message=_('La cantidad enviada debe ser mayor que cero.'),
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(quantity_received__isnull=True)
                    | models.Q(
                        quantity_received__gte=0, quantity_received__lte=models.F('quantity_sent'),
                    )
                ),
                name='chk_transferitem_received_range',
                violation_error_message=_('La cantidad recibida debe estar entre cero y la enviada.'),
            ),
        ]

    def __str__(self) -> str:
        return f'{self.transfer_id}: {self.inventory_id} x {self.quantity_sent}'
