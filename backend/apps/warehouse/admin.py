"""
Django admin for warehouse app.
"""

from decimal import Decimal

from django import forms
from django.contrib import admin
from django.db import OperationalError, transaction
from apps.core.enums import WarehouseKindChoices, WarehouseOriginChoices
from apps.warehouse.models import (
    Warehouse,
    WarehouseTransfer,
    WarehouseTransferItem,
    Inventory,
    InventoryStock,
    InventoryMovement,
    WarehouseReceipt,
    WarehouseReceiptItem,
    WarehouseDispatch,
    WarehouseDispatchItem,
)
from apps.warehouse.services import serial_numbers
from apps.warehouse.services.availability import held_suffix
from apps.warehouse.services.scope import find_legacy_warehouse, resolve_legacy_warehouse


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = [
        'code', 'name', 'kind', 'project', 'department', 'is_active', 'receives_request_deliveries',
    ]
    list_filter = ['kind', 'is_active', 'receives_request_deliveries']
    search_fields = ['code', 'name']

    def get_readonly_fields(self, request, obj=None):
        # What the warehouse IS is typed once on creation: changing it would move its stock to
        # another project, or make the Central pool disappear for the requests.
        # Only the Logistics Chief changes the delivery switch, through the API (SYSPCC-048).
        if obj is None:
            return []
        fields = ['code', 'kind', 'project', 'department', 'receives_request_deliveries']
        if obj.kind == WarehouseKindChoices.CENTRAL:
            fields.append('is_active')
        return fields

    def get_exclude(self, request, obj=None):
        return ['receives_request_deliveries'] if obj is None else None

    def has_add_permission(self, request):
        # Warehouses are created by the migration and by ``resolve_legacy_warehouse``, which own
        # the code convention. A hand-typed ``OBRA-<code>`` would break that project's writes.
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# The legacy columns that say which warehouse a stock row belongs to.
_STOCK_KEY_FIELDS = ('warehouse_type', 'project', 'department')


def _canonical_key(data) -> tuple:
    """(warehouse_type, project, department) as the warehouse of those values would mirror it."""
    warehouse_type = data.get('warehouse_type')
    project = data.get('project') if warehouse_type == WarehouseOriginChoices.SITE else None
    department = data.get('department') if warehouse_type == WarehouseOriginChoices.OFFICE else None
    return warehouse_type, project, department


class InventoryStockForm(forms.ModelForm):
    """
    SYSPCC-043: the warehouse is derived from the legacy fields typed here, never chosen.

    A row that already has its warehouse keeps it (those fields and the item are locked: another
    item may already have stock there). Validating never
    creates a warehouse: that happens on save, so a rejected form leaves no trace.
    """

    class Meta:
        model = InventoryStock
        fields = ['inventory', 'warehouse_type', 'project', 'department', 'quantity', 'site_location']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.warehouse_id:
            for name in ('inventory', *_STOCK_KEY_FIELDS):
                if name in self.fields:
                    self.fields[name].disabled = True

    def clean(self):
        data = super().clean()
        self._check_held(data)
        if not data.get('warehouse_type') or self.instance.warehouse_id:
            return data
        _, data['project'], data['department'] = _canonical_key(data)
        inventory = data.get('inventory') or getattr(self.instance, 'inventory', None)
        # An item being added together with its stock has no rows yet (nor a primary key).
        if inventory is not None and inventory.pk:
            warehouse = find_legacy_warehouse(*_canonical_key(data))
            if warehouse is not None and InventoryStock.objects.filter(
                inventory=inventory, warehouse=warehouse,
            ).exclude(pk=self.instance.pk).exists():
                raise forms.ValidationError(f'Ya hay stock de este ítem en {warehouse}.')
        return data

    def _check_held(self, data):
        """
        SYSPCC-051: Django skips the ``held <= quantity`` constraint because these columns are
        not in the form, and the database would answer with a 500.
        """
        quantity = data.get('quantity')
        held = self.instance.loaned_quantity + self.instance.unserviceable_quantity
        if quantity is not None and quantity < held:
            self.add_error(
                'quantity', f'No puede bajar de {held.normalize():f}{held_suffix(self.instance)}.',
            )

    def save(self, commit=True):
        if self.instance.warehouse_id is None:
            self.instance.warehouse = resolve_legacy_warehouse(*_canonical_key(self.cleaned_data))
        return super().save(commit)


def _lock_item_and_stock(inventory_id):
    """
    The item ``FOR UPDATE`` (the serial rule) before its stock rows are written. An exit holds a
    stock row and asks for the item at commit, so waiting here for that row would close a cycle:
    the rows are taken with NOWAIT and the form asks to try again.
    """
    item = serial_numbers.lock_item(inventory_id)
    try:
        with transaction.atomic():
            list(
                InventoryStock.objects.select_for_update(nowait=True)
                .filter(inventory_id=inventory_id).order_by('pk').values_list('pk', flat=True)
            )
    except OperationalError:
        raise forms.ValidationError(
            'Hay un movimiento de este ítem en curso. Vuelva a guardar en unos segundos.'
        )
    return item


def _single_unit_error(code, total):
    return forms.ValidationError(
        f'{code} tiene número de serie (es un solo equipo): admite como máximo 1 unidad entre todos '
        f'los almacenes, contando traslados. Quedaría con {total.normalize():f}.'
    )


class InventoryStockAdminForm(InventoryStockForm):
    """
    The standalone stock page: one row changes, the others stay as stored. (In the item page the
    formset checks all the rows of the submission together.)
    """

    def clean(self):
        data = super().clean()
        inventory = data.get('inventory') or getattr(self.instance, 'inventory', None)
        quantity = data.get('quantity')
        if inventory is None or quantity is None or not inventory.serial_number:
            return data
        previous = (
            InventoryStock.objects.filter(pk=self.instance.pk, inventory=inventory)
            .values_list('quantity', flat=True).first()
        ) or Decimal('0')
        if quantity > previous:
            total = sum(serial_numbers.units_of([inventory.pk])[inventory.pk], quantity - previous)
            if serial_numbers.exceeds_single_unit(total):
                raise _single_unit_error(inventory.product_code, total)
        return data


class InventoryAdminForm(forms.ModelForm):
    """SYSPCC-051: the serial typed here follows the same rule as the API."""

    class Meta:
        model = Inventory
        fields = '__all__'

    def clean_serial_number(self):
        try:
            serial = serial_numbers.normalize_serial_number(self.cleaned_data.get('serial_number'))
        except ValueError as exc:
            raise forms.ValidationError(str(exc))
        # With the stock lines in the same submission, the formset checks what is being saved.
        if self.instance.pk and 'stocks-TOTAL_FORMS' not in self.data:
            item = _lock_item_and_stock(self.instance.pk)
            try:
                serial_numbers.ensure_serial_allowed(item, serial, show_figures=True)
            except serial_numbers.SerializedItemSingleUnit as exc:
                raise forms.ValidationError(str(exc.detail))
        return serial


class InventoryStockFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        seen = set()
        for form in self.forms:
            data = getattr(form, 'cleaned_data', None)
            if not data or data.get('DELETE') or not data.get('warehouse_type'):
                continue
            key = _canonical_key(data)
            if key in seen:
                raise forms.ValidationError('Hay dos líneas de stock para el mismo almacén.')
            seen.add(key)
        self._check_single_unit()

    def _check_single_unit(self):
        """SYSPCC-051, over the lines as they are about to be saved."""
        item = self.instance     # already carries the serial typed in the item form
        if not item.serial_number or any(form.errors for form in self.forms):
            return
        total, previous_serial = Decimal('0'), ''
        for form in self.forms:
            if not form.cleaned_data.get('DELETE'):
                total += form.cleaned_data.get('quantity') or Decimal('0')
        if item.pk:
            previous_serial = _lock_item_and_stock(item.pk).serial_number
            existences, away = serial_numbers.units_of([item.pk])[item.pk]
            total += away
            # Nothing new: same serial and no more units than before.
            if item.serial_number == previous_serial and total <= existences + away:
                return
        if serial_numbers.exceeds_single_unit(total):
            raise _single_unit_error(item.product_code, total)


class InventoryStockInline(admin.TabularInline):
    model = InventoryStock
    form = InventoryStockForm
    formset = InventoryStockFormSet
    extra = 0
    readonly_fields = ['loaned_quantity', 'unserviceable_quantity', 'last_updated']


@admin.register(Inventory)
class InventoryAdmin(admin.ModelAdmin):
    form = InventoryAdminForm
    inlines = [InventoryStockInline]
    list_display = ['product_code', 'description', 'unit', 'category', 'serial_number', 'min_stock']
    search_fields = ['product_code', 'description', 'serial_number']
    list_filter = ['category']


@admin.register(InventoryStock)
class InventoryStockAdmin(admin.ModelAdmin):
    form = InventoryStockAdminForm
    list_display = [
        'inventory', 'warehouse_type', 'project', 'department', 'quantity', 'loaned_quantity',
        'unserviceable_quantity', 'last_updated',
    ]
    list_filter = ['warehouse_type']
    search_fields = ['inventory__product_code', 'inventory__description', 'inventory__serial_number']
    # Lent and unserviceable units only change through their own operations (SYSPCC-051).
    readonly_fields = ['loaned_quantity', 'unserviceable_quantity', 'last_updated']


class ReceiptItemInline(admin.TabularInline):
    model = WarehouseReceiptItem
    extra = 0


@admin.register(WarehouseReceipt)
class WarehouseReceiptAdmin(admin.ModelAdmin):
    inlines = [ReceiptItemInline]
    list_display = ['receipt_number', 'request', 'received_by', 'conformity_passed', 'received_at']
    list_filter = ['conformity_passed']
    search_fields = ['request__rq_number', 'receipt_number']


class DispatchItemInline(admin.TabularInline):
    model = WarehouseDispatchItem
    extra = 0


@admin.register(WarehouseDispatch)
class WarehouseDispatchAdmin(admin.ModelAdmin):
    inlines = [DispatchItemInline]
    list_display = ['dispatch_number', 'request', 'origin', 'dispatched_by', 'dispatched_at', 'delivered_at']
    list_filter = ['origin']
    search_fields = ['request__rq_number', 'dispatch_number']
    # SYSPCC-029: the link to the annulled delivery is written by the reversal service only.
    readonly_fields = ['reverses', 'origin_warehouse']

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj and obj.origin_warehouse_id:
            fields.append('origin')   # the legacy mirror cannot drift from the warehouse
        return fields

    def save_model(self, request, obj, form, change):
        # Never reassigned once set; derived like migration 0016 (the project of the vale).
        if obj.origin_warehouse_id is None:
            project_id = obj.movement_group.project_id if obj.movement_group_id else None
            obj.origin_warehouse = resolve_legacy_warehouse(obj.origin, project_id)
        super().save_model(request, obj, form, change)


@admin.register(InventoryMovement)
class InventoryMovementAdmin(admin.ModelAdmin):
    list_display = [
        'movement_number', 'movement_type', 'inventory',
        'quantity', 'warehouse', 'registered_by', 'created_at',
    ]
    list_filter = ['movement_type', 'warehouse', 'created_at']
    search_fields = ['movement_number', 'inventory__product_code', 'inventory__description']
    readonly_fields = ['movement_number', 'created_at', 'warehouse_obj']
    date_hierarchy = 'created_at'

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj and obj.warehouse_obj_id:
            fields.append('warehouse')
            if obj.warehouse != WarehouseOriginChoices.CENTRAL:
                fields.append('project')   # for a site movement the project IS the warehouse
        return fields

    def save_model(self, request, obj, form, change):
        if obj.warehouse_obj_id is None:
            obj.warehouse_obj = resolve_legacy_warehouse(obj.warehouse, obj.project_id)
        super().save_model(request, obj, form, change)


# SYSPCC-047: transfers are read only here. Their state and stock only change through the API.
class _ReadOnly:
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class WarehouseTransferItemInline(_ReadOnly, admin.TabularInline):
    model = WarehouseTransferItem
    extra = 0


@admin.register(WarehouseTransfer)
class WarehouseTransferAdmin(_ReadOnly, admin.ModelAdmin):
    inlines = [WarehouseTransferItemInline]
    list_display = ['number', 'origin', 'destination', 'status', 'resolution', 'created_at']
    list_filter = ['status', 'origin', 'destination']
    list_select_related = ['origin', 'destination']

    @admin.display(description='N° de traslado', ordering='pk')
    def number(self, obj):
        return obj.transfer_number
