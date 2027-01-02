"""
Warehouse serializers for standalone inventory management.
"""
import re
from datetime import date
from decimal import Decimal

from django.db.models.functions import Trim, Upper
from django.utils import timezone
from rest_framework import serializers

from apps.core.models import Personal, Project, User
from apps.warehouse.models import Inventory, InventoryStock, InventoryMovement, MovementGroup
from apps.warehouse.services import catalog as catalog_svc
from apps.warehouse.services import locations as locations_svc
from apps.warehouse.services import serial_numbers as serial_numbers_svc
from apps.warehouse.services.epp import requires_integer_quantity
from apps.warehouse.services.personal_matching import NO_DESTINATION_LABEL, destination_key
from apps.warehouse.services.scope import find_legacy_warehouse
from apps.warehouse.services import transfer_links as transfer_links_svc
from apps.warehouse.services import site_locations as site_locations_svc
from apps.warehouse.serializers_warehouses import warehouse_ref
from apps.core.enums import MovementSourceChoices, MovementDestinationChoices


MAX_BIGINT = 2 ** 63 - 1
MIN_OPERATIONAL_DATE = date(2000, 1, 1)     # same window the importer accepts (2000-2099)
MAX_BATCH_ITEMS = 200                        # lines in one vale; a paper vale holds a few dozen
MAX_NOTES_LENGTH = 2000                      # header observations of a vale / movement


class ExistingIdField(serializers.IntegerField):
    """
    Integer id that must exist in ``model``.

    ``project`` / ``requested_by`` / ``authorized_by`` used to be bare integers: an id that
    does not exist fell silently to the central pool (``_get_or_create_stock`` ignores it) and
    left the movement pointing at nothing; on PostgreSQL the commit then failed and the API
    answered a misleading 409. The id is validated here, the services still receive an int.
    """

    default_error_messages = {'does_not_exist': 'El registro seleccionado no existe.'}

    def __init__(self, model, *, not_found_message=None, **kwargs):
        self.model = model
        kwargs.setdefault('min_value', 1)
        kwargs.setdefault('max_value', MAX_BIGINT)
        super().__init__(**kwargs)
        if not_found_message:
            self.error_messages['does_not_exist'] = not_found_message

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not self.model.objects.filter(pk=value).exists():
            self.fail('does_not_exist')
        return value


def project_id_field(**kwargs):
    return ExistingIdField(
        Project, required=False, allow_null=True,
        not_found_message='El proyecto seleccionado no existe.', **kwargs,
    )


def user_id_field(**kwargs):
    return ExistingIdField(
        User, required=False, allow_null=True,
        not_found_message='El usuario seleccionado no existe.', **kwargs,
    )


class WarehouseRefField(serializers.CharField):
    """
    ``warehouse`` of a write: numeric id (or the legacy codes CENTRAL / SITE for one more release).
    Only the shape is checked here; ``access.resolve_warehouse`` decides which one it is.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault('required', False)
        kwargs.setdefault('allow_null', True)
        kwargs.setdefault('allow_blank', True)
        super().__init__(**kwargs)


class SiteLocationField(serializers.CharField):
    """Free-text location in a warehouse other than the Central: trimmed, one line."""

    def __init__(self, **kwargs):
        super().__init__(
            max_length=site_locations_svc.SITE_LOCATION_MAX_LENGTH, allow_blank=True,
            error_messages={'max_length': 'La ubicación admite como máximo {max_length} caracteres.'},
            **kwargs,
        )

    def to_internal_value(self, data):
        try:
            return site_locations_svc.normalize_site_location(super().to_internal_value(data))
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))


class SerialNumberField(serializers.CharField):
    """Serial of one piece of equipment: trimmed, one line; ``""`` removes it."""

    def __init__(self, **kwargs):
        super().__init__(
            max_length=serial_numbers_svc.SERIAL_NUMBER_MAX_LENGTH, allow_blank=True,
            error_messages={'max_length': 'El número de serie admite como máximo {max_length} caracteres.'},
            **kwargs,
        )

    def to_internal_value(self, data):
        try:
            return serial_numbers_svc.normalize_serial_number(super().to_internal_value(data))
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))


class SetLocationSerializer(serializers.Serializer):
    """POST body of ``inventory/{id}/set-location/``; ``location = ""`` clears it."""

    warehouse = WarehouseRefField()
    location = SiteLocationField()


class WarehouseOutputMixin(serializers.Serializer):
    """``warehouse`` as an object, plus the previous string in ``warehouse_code``."""

    warehouse = serializers.SerializerMethodField()
    warehouse_code = serializers.CharField(source='warehouse', read_only=True)

    def get_warehouse(self, obj):
        if obj.warehouse_obj_id:
            return warehouse_ref(obj.warehouse_obj)
        cache = self.context.setdefault('legacy_warehouses', {})     # rows not synced yet
        key = (obj.warehouse, obj.project_id)
        if key not in cache:
            cache[key] = warehouse_ref(find_legacy_warehouse(*key))
        return cache[key]


def validate_not_future(value):
    """Operational dates are real dates: not in the future (America/Lima) and not before 2000."""
    if value and value > timezone.localdate():
        raise serializers.ValidationError('La fecha no puede ser futura.')
    if value and value < MIN_OPERATIONAL_DATE:
        raise serializers.ValidationError(
            f'La fecha no puede ser anterior al {MIN_OPERATIONAL_DATE.strftime("%d/%m/%Y")}.'
        )
    return value


GUIDE_LOOKALIKE = re.compile(r'^GR-\d{4}-\d+$', re.IGNORECASE)


def validate_not_a_guide(value):
    """
    The physical vale is free text, but it must not imitate an internal guide (GR-AAAA-NNNNNN): the
    screens show the physical vale next to the guide, so it could pass for a real one.
    """
    if value and GUIDE_LOOKALIKE.match(value.strip()):
        raise serializers.ValidationError(
            'El N° de vale no puede tener el formato de una guía interna (GR-AAAA-NNNNNN): '
            'el sistema asigna esa numeración automáticamente.'
        )
    return value


def validate_integer_quantity(inventory, quantity):
    """EA / UND / PAR / JGO are counted in whole pieces, and so is an item with serial."""
    if quantity == quantity.to_integral_value():
        return
    if requires_integer_quantity(inventory.unit):
        raise serializers.ValidationError(
            {'quantity': f'La cantidad de {inventory.unit} debe ser un número entero.'}
        )
    if inventory.serial_number:
        raise serializers.ValidationError(
            {'quantity': 'Un ítem con número de serie es un solo equipo: la cantidad debe ser un número entero.'}
        )


class DocumentFieldsMixin(serializers.Serializer):
    """Optional document fields shared by every movement-registering payload (SYSPCC-025)."""

    movement_date = serializers.DateField(
        required=False, allow_null=True, validators=[validate_not_future]
    )
    voucher_number = serializers.CharField(
        max_length=30, required=False, allow_blank=True, default=''
    )
    po_number = serializers.CharField(
        max_length=50, required=False, allow_blank=True, default=''
    )
    guide_number = serializers.CharField(
        max_length=50, required=False, allow_blank=True, default=''
    )
    internal_transfer = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default=''
    )

    def validate_voucher_number(self, value):
        return validate_not_a_guide(value.strip())


class ExitDocumentFieldsMixin(DocumentFieldsMixin):
    # SYSPCC-041: the guide of an exit is generated by the server; a client that still sends
    # ``guide_number`` is ignored (DRF drops unknown fields) and the API schema does not announce it.
    guide_number = None
    destination_personal = serializers.PrimaryKeyRelatedField(
        queryset=Personal.objects.all(), required=False, allow_null=True
    )
    allow_duplicate_voucher = serializers.BooleanField(required=False, default=False)


def document_kwargs(validated: dict) -> dict:
    """Keyword arguments for the movement services from a validated payload."""
    personal = validated.get('destination_personal')
    return {
        'movement_date': validated.get('movement_date'),
        'voucher_number': validated.get('voucher_number', ''),
        'po_number': validated.get('po_number', ''),
        'guide_number': validated.get('guide_number', ''),
        'internal_transfer': validated.get('internal_transfer', ''),
        **({'destination_personal_id': personal.pk} if personal else {}),
    }


def _decimal_sum(values) -> str:
    return f"{sum(values, Decimal('0')):.3f}"


class InventoryStockSerializer(serializers.ModelSerializer):
    warehouse = serializers.SerializerMethodField()
    warehouse_type_display = serializers.CharField(
        source='get_warehouse_type_display', read_only=True
    )
    project_code = serializers.CharField(
        source='project.code', read_only=True, default=None
    )
    # SYSPCC-051: ``quantity`` minus what is lent and unserviceable.
    available_quantity = serializers.DecimalField(max_digits=12, decimal_places=3, read_only=True)

    class Meta:
        model = InventoryStock
        fields = [
            'id', 'warehouse_type', 'warehouse_type_display',
            'project_id', 'project_code', 'department_id',
            'quantity', 'last_updated', 'warehouse', 'site_location',
            'loaned_quantity', 'unserviceable_quantity', 'available_quantity',
        ]
        read_only_fields = ['loaned_quantity', 'unserviceable_quantity']

    def get_warehouse(self, obj):
        if obj.warehouse_id:
            return warehouse_ref(obj.warehouse)
        cache = self.context.setdefault('legacy_stock_warehouses', {})
        key = (obj.warehouse_type, obj.project_id, obj.department_id)
        if key not in cache:
            cache[key] = warehouse_ref(find_legacy_warehouse(*key))
        return cache[key]


class InventoryListSerializer(serializers.ModelSerializer):
    stocks = InventoryStockSerializer(many=True, read_only=True)
    item_type_display = serializers.CharField(
        source='get_item_type_display', read_only=True
    )
    total_stock = serializers.SerializerMethodField()
    # Quantity in the requested scope (decimal string); ``stocks`` only carries that scope.
    scope_stock = serializers.SerializerMethodField()
    # SYSPCC-051, same scope and style as ``scope_stock``: how much of it is lent, unserviceable
    # and free to leave.
    loaned_stock = serializers.SerializerMethodField()
    unserviceable_stock = serializers.SerializerMethodField()
    available_stock = serializers.SerializerMethodField()
    # Where the item is in the requested scope (SYSPCC-046): see ``services/site_locations.py``.
    scope_location = serializers.SerializerMethodField()
    location_status = serializers.CharField(read_only=True)
    location_display = serializers.CharField(read_only=True)
    project_id = serializers.IntegerField(read_only=True)
    project_code = serializers.CharField(source='project.code', read_only=True, default='')
    project_name = serializers.CharField(source='project.name', read_only=True, default='')

    class Meta:
        model = Inventory
        fields = [
            'id', 'product_code', 'description', 'unit', 'category',
            'item_type', 'item_type_display', 'brand', 'model_name', 'serial_number',
            'location', 'min_stock', 'total_stock', 'scope_stock', 'scope_location', 'stocks', 'created_at',
            # SYSPCC-051
            'loaned_stock', 'unserviceable_stock', 'available_stock',
            # SYSPCC-025
            'order_number', 'purchase_order_ref', 'packing_list', 'size',
            'floor', 'location_status', 'location_display', 'observation',
            'project_id', 'project_code', 'project_name',
        ]

    def get_total_stock(self, obj):
        return float(sum(s.quantity for s in obj.stocks.all()))

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self.context.get('show_locations', True):     # positions in the Central
            data.update(location='', floor=None, location_status=locations_svc.NONE, location_display='')
        return data

    def get_scope_location(self, obj) -> str:
        source = self.context.get('location_source', site_locations_svc.SOURCE_CENTRAL)
        return site_locations_svc.shown_location(
            source, obj,
            site_text=(
                site_locations_svc.first_site_location(obj.stocks.all())
                if source == site_locations_svc.SOURCE_SITE else ''
            ),
            show_central=self.context.get('show_locations', True),
        )

    def get_scope_stock(self, obj) -> str:
        return _decimal_sum(s.quantity for s in obj.stocks.all())

    def get_loaned_stock(self, obj) -> str:
        return _decimal_sum(s.loaned_quantity for s in obj.stocks.all())

    def get_unserviceable_stock(self, obj) -> str:
        return _decimal_sum(s.unserviceable_quantity for s in obj.stocks.all())

    def get_available_stock(self, obj) -> str:
        return _decimal_sum(s.available_quantity for s in obj.stocks.all())


class InventoryCreateUpdateSerializer(serializers.ModelSerializer):
    project = serializers.PrimaryKeyRelatedField(
        queryset=Project.objects.all(), required=False, allow_null=True
    )
    # SYSPCC-051: the single-unit rule is checked on save, under the item lock (the view).
    serial_number = SerialNumberField(required=False)

    class Meta:
        model = Inventory
        fields = [
            'product_code', 'description', 'unit', 'category',
            'item_type', 'brand', 'model_name', 'serial_number', 'location', 'min_stock',
            # SYSPCC-025
            'order_number', 'purchase_order_ref', 'packing_list', 'size',
            'floor', 'observation', 'project',
        ]
        # Uniqueness is checked on the NORMALIZED code in ``validate_product_code`` (the
        # model constraint only compares raw text).
        extra_kwargs = {'product_code': {'validators': []}}

    def validate_product_code(self, value):
        """
        Codes are stored stripped and upper-case, and are unique on that normalized value:
        ``' epp000001 '`` is the same item as ``EPP000001`` (the importer looks items up by
        ``Upper(Trim(code))``, so two spellings would let it pick one at random).
        """
        code = catalog_svc.normalize_product_code(value)
        if not code:
            raise serializers.ValidationError('Indique el código del ítem.')
        clash = Inventory.objects.annotate(normalized_code=Upper(Trim('product_code'))).filter(
            normalized_code=code,
        )
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError('Ya existe un ítem con ese código.')
        return code

    def validate_location(self, value):
        """
        Only the official format is accepted, and only when the value CHANGES:
        legacy free-text locations keep being readable and do not block a PUT/PATCH
        of other fields.
        """
        value = locations_svc.normalize_location(value)
        if not value:
            return ''
        if self.instance is not None and value == locations_svc.normalize_location(self.instance.location):
            return value
        try:
            locations_svc.validate_location(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))
        return value

    def validate(self, attrs):
        instance = self.instance
        location = attrs.get('location', instance.location if instance else '')
        floor = attrs.get('floor', instance.floor if instance else None)
        parsed = locations_svc.parse_location(location)
        if parsed:
            if attrs.get('floor') and attrs['floor'] != parsed.floor:
                raise serializers.ValidationError({
                    'floor': f'El pabellón {parsed.pavilion} está en el piso {parsed.floor}.'
                })
            if 'floor' not in attrs and 'location' in attrs:
                attrs['floor'] = parsed.floor  # location changed: floor follows it
            elif floor is None:
                attrs['floor'] = parsed.floor
            elif 'floor' in attrs and not attrs['floor']:
                attrs['floor'] = parsed.floor
        if instance is None and not attrs.get('size'):
            attrs['size'] = catalog_svc.derive_size(attrs.get('description', ''))
        return attrs


class TransferOutputMixin(serializers.Serializer):
    """
    Classification of the movements and vales of a transfer (SYSPCC-047): ``transfer`` is null
    for everything else, and ``movement_type_display`` names the transfer instead of the type.
    """

    movement_type_display = serializers.SerializerMethodField()
    transfer = serializers.SerializerMethodField()

    def _transfer_link(self, obj):
        group_id = obj.pk if isinstance(obj, MovementGroup) else obj.group_id
        cache = self.context.setdefault('transfer_links', {})
        if group_id not in cache:
            cache[group_id] = transfer_links_svc.link_for_group(group_id) if group_id else None
        return cache[group_id]

    def get_movement_type_display(self, obj) -> str:
        link = self._transfer_link(obj)
        return link.label if link else obj.get_movement_type_display()

    def get_transfer(self, obj) -> dict | None:
        link = self._transfer_link(obj)
        if link is None:
            return None
        return {
            'id': link.transfer.pk,
            'transfer_number': link.transfer.transfer_number,
            'kind': link.kind,
            'label': link.label,
            'warehouse': warehouse_ref(link.counterpart),
        }


class _MovementLinesSerializer(serializers.ListSerializer):
    """Loads the transfer links of all the lines in one query."""

    def to_representation(self, data):
        rows = list(data.all() if hasattr(data, 'all') else data)
        cache = self.context.setdefault('transfer_links', {})
        missing = {row.group_id for row in rows if row.group_id not in cache}
        if missing:
            links = transfer_links_svc.links_for_groups(missing)
            cache.update({group_id: links.get(group_id) for group_id in missing})
        return super().to_representation(rows)


class MovementListSerializer(WarehouseOutputMixin, TransferOutputMixin, serializers.ModelSerializer):
    inventory_code = serializers.CharField(
        source='inventory.product_code', read_only=True
    )
    inventory_description = serializers.CharField(
        source='inventory.description', read_only=True
    )
    inventory_unit = serializers.CharField(
        source='inventory.unit', read_only=True
    )
    warehouse_display = serializers.CharField(
        source='get_warehouse_display', read_only=True
    )
    registered_by_name = serializers.CharField(
        source='registered_by.get_full_name', read_only=True
    )
    requested_by_name = serializers.SerializerMethodField()
    authorized_by_name = serializers.SerializerMethodField()
    destination_personal_name = serializers.CharField(
        source='destination_personal.apellidos_nombres', read_only=True, default=None
    )
    destination_key = serializers.SerializerMethodField()
    # SYSPCC-041: GR-AAAA-NNNNNN of the vale this line belongs to (null: entries and history).
    internal_guide_number = serializers.SerializerMethodField()

    class Meta:
        model = InventoryMovement
        list_serializer_class = _MovementLinesSerializer
        fields = [
            'id', 'movement_number', 'movement_type', 'movement_type_display',
            'inventory', 'inventory_code', 'inventory_description', 'inventory_unit',
            'quantity', 'warehouse', 'warehouse_code', 'warehouse_display', 'project',
            'source_type', 'supplier_name', 'invoice_number',
            'destination_type', 'destination_detail',
            'requested_by', 'requested_by_name',
            'authorized_by', 'authorized_by_name',
            'registered_by', 'registered_by_name',
            'notes', 'created_at',
            # SYSPCC-025
            'movement_date', 'voucher_number', 'tag', 'po_number', 'guide_number',
            'internal_transfer', 'destination_personal', 'destination_personal_name',
            'destination_key', 'import_batch', 'internal_guide_number',
            # SYSPCC-047
            'transfer',
        ]

    def get_internal_guide_number(self, obj):
        return obj.group.internal_guide_number if obj.group_id else None

    def get_destination_key(self, obj):
        """Normalized key to link an unlinked destination to a worker (link-personal)."""
        if obj.destination_personal_id or not obj.destination_detail:
            return ''
        if obj.destination_type == MovementDestinationChoices.WAREHOUSE:
            return ''
        if obj.destination_detail.strip().upper() == NO_DESTINATION_LABEL:
            return ''                   # "Sin destino" (SYSPCC-032) is not a person to link
        return destination_key(obj.destination_detail)

    def get_requested_by_name(self, obj):
        return obj.requested_by.get_full_name() if obj.requested_by else None

    def get_authorized_by_name(self, obj):
        return obj.authorized_by.get_full_name() if obj.authorized_by else None


class EntryCreateSerializer(DocumentFieldsMixin, serializers.Serializer):
    tag = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    # Warehouses other than the Central only (SYSPCC-046).
    location = SiteLocationField(required=False, default='')
    inventory = serializers.PrimaryKeyRelatedField(queryset=Inventory.objects.all())
    quantity = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal('0.001'))
    warehouse = WarehouseRefField()
    project = project_id_field()
    source_type = serializers.ChoiceField(
        choices=['PURCHASE', 'RETURN', 'TRANSFER_IN', 'INITIAL_LOAD', 'ADJUSTMENT']
    )
    supplier_name = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=''
    )
    invoice_number = serializers.CharField(
        max_length=50, required=False, allow_blank=True, default=''
    )
    notes = serializers.CharField(max_length=MAX_NOTES_LENGTH, required=False, allow_blank=True, default='')

    def validate(self, attrs):
        validate_integer_quantity(attrs['inventory'], attrs['quantity'])
        return attrs


class ExitCreateSerializer(ExitDocumentFieldsMixin, serializers.Serializer):
    inventory = serializers.PrimaryKeyRelatedField(queryset=Inventory.objects.all())
    quantity = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal('0.001'))
    warehouse = WarehouseRefField()
    project = project_id_field()
    destination_type = serializers.ChoiceField(
        # WAREHOUSE is accepted only to answer USE_TRANSFER_ENDPOINT (SYSPCC-047).
        choices=['PROJECT', 'DEPARTMENT', 'EMPLOYEE', 'TRANSFER_OUT', 'ADJUSTMENT', 'WAREHOUSE']
    )
    destination_detail = serializers.CharField(max_length=200)
    requested_by = user_id_field()
    authorized_by = user_id_field()
    notes = serializers.CharField(max_length=MAX_NOTES_LENGTH, required=False, allow_blank=True, default='')

    def validate(self, attrs):
        validate_integer_quantity(attrs['inventory'], attrs['quantity'])
        return attrs


# ---------------------------------------------------------------------------
# Batch (multi-item) serializers
# ---------------------------------------------------------------------------

class BatchEntryItemSerializer(serializers.Serializer):
    """A single line inside a batch entry request."""
    # Warehouses other than the Central only (SYSPCC-046).
    location = SiteLocationField(required=False, default='')
    inventory = serializers.PrimaryKeyRelatedField(queryset=Inventory.objects.all())
    quantity = serializers.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal('0.001')
    )
    tag = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')

    def validate(self, attrs):
        validate_integer_quantity(attrs['inventory'], attrs['quantity'])
        return attrs


class BatchEntryCreateSerializer(DocumentFieldsMixin, serializers.Serializer):
    """
    POST body for a multi-item inventory entry.
    At least one item is required.
    """
    items = BatchEntryItemSerializer(many=True, min_length=1, max_length=MAX_BATCH_ITEMS)
    warehouse = WarehouseRefField()
    project = project_id_field()
    source_type = serializers.ChoiceField(choices=MovementSourceChoices.choices)
    supplier_name = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=''
    )
    invoice_number = serializers.CharField(
        max_length=50, required=False, allow_blank=True, default=''
    )
    notes = serializers.CharField(max_length=MAX_NOTES_LENGTH, required=False, allow_blank=True, default='')


class BatchExitItemSerializer(serializers.Serializer):
    """A single line inside a batch exit request."""
    inventory = serializers.PrimaryKeyRelatedField(queryset=Inventory.objects.all())
    quantity = serializers.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal('0.001')
    )
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')

    def validate(self, attrs):
        validate_integer_quantity(attrs['inventory'], attrs['quantity'])
        return attrs


class BatchExitCreateSerializer(ExitDocumentFieldsMixin, serializers.Serializer):
    """
    POST body for a multi-item inventory exit.
    At least one item is required.
    """
    items = BatchExitItemSerializer(many=True, min_length=1, max_length=MAX_BATCH_ITEMS)
    warehouse = WarehouseRefField()
    project = project_id_field()
    destination_type = serializers.ChoiceField(choices=MovementDestinationChoices.choices)
    destination_detail = serializers.CharField(max_length=200)
    requested_by = user_id_field()
    authorized_by = user_id_field()
    notes = serializers.CharField(max_length=MAX_NOTES_LENGTH, required=False, allow_blank=True, default='')


# ---------------------------------------------------------------------------
# MovementGroup serializer (read)
# ---------------------------------------------------------------------------

class MovementGroupSerializer(WarehouseOutputMixin, TransferOutputMixin, serializers.ModelSerializer):
    """Read serializer for a MovementGroup, including all its movement lines."""

    warehouse_display = serializers.CharField(
        source='get_warehouse_display', read_only=True
    )
    project_name = serializers.CharField(source='project.name', read_only=True, default=None)
    registered_by_name = serializers.CharField(
        source='registered_by.get_full_name', read_only=True
    )
    movements = MovementListSerializer(many=True, read_only=True)
    item_count = serializers.SerializerMethodField()
    destination_personal_name = serializers.CharField(
        source='destination_personal.apellidos_nombres', read_only=True, default=None
    )

    class Meta:
        model = MovementGroup
        fields = [
            'id', 'group_number', 'movement_type', 'movement_type_display',
            'warehouse', 'warehouse_code', 'warehouse_display',
            'project', 'project_name',
            'source_type', 'supplier_name', 'invoice_number',
            'destination_type', 'destination_detail',
            'notes', 'document_url',
            'registered_by', 'registered_by_name',
            'created_at', 'item_count', 'movements',
            # SYSPCC-025
            'movement_date', 'voucher_number', 'po_number', 'guide_number',
            'internal_transfer', 'destination_personal', 'destination_personal_name',
            # SYSPCC-041 (read only: generated by the server)
            'internal_guide_number',
            # SYSPCC-047
            'transfer',
        ]
        read_only_fields = ['internal_guide_number']

    def get_item_count(self, obj):
        return obj.movements.count()


# ---------------------------------------------------------------------------
# SYSPCC-025 — EPP delivery, location assignment, personal linking
# ---------------------------------------------------------------------------

class EppRecipientSerializer(serializers.Serializer):
    """Exactly one of: ``personal`` (id), ``name`` (free text), ``internal`` (floor/area)."""

    personal = serializers.PrimaryKeyRelatedField(
        queryset=Personal.objects.all(), required=False, allow_null=True
    )
    name = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    internal = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')

    def validate(self, attrs):
        given = [
            bool(attrs.get('personal')),
            bool(attrs.get('name', '').strip()),
            bool(attrs.get('internal', '').strip()),
        ]
        if sum(given) != 1:
            raise serializers.ValidationError(
                'Seleccione o escriba el trabajador que recibe (un solo destinatario).'
            )
        return attrs


class EppDeliveryItemSerializer(serializers.Serializer):
    inventory = serializers.PrimaryKeyRelatedField(queryset=Inventory.objects.all())
    quantity = serializers.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal('0.001')
    )
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')

    def validate(self, attrs):
        validate_integer_quantity(attrs['inventory'], attrs['quantity'])
        return attrs


class EppDeliverySerializer(serializers.Serializer):
    """
    POST body for ``movements/epp-delivery/``. The date is mandatory; the physical vale number is
    optional since SYSPCC-041 (the system assigns the guide GR-AAAA-NNNNNN). If a client still sends
    it, it is stored and the duplicate check applies.
    """

    warehouse = WarehouseRefField()
    project = project_id_field()
    voucher_number = serializers.CharField(max_length=30, required=False, allow_blank=True, default='')
    movement_date = serializers.DateField(validators=[validate_not_future])
    recipient = EppRecipientSerializer()
    internal_transfer = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default=''
    )
    notes = serializers.CharField(max_length=MAX_NOTES_LENGTH, required=False, allow_blank=True, default='')
    items = EppDeliveryItemSerializer(many=True, min_length=1, max_length=MAX_BATCH_ITEMS)
    allow_duplicate_voucher = serializers.BooleanField(required=False, default=False)

    def validate_voucher_number(self, value):
        return validate_not_a_guide(value.strip())


class LocationAssignmentSerializer(serializers.Serializer):
    inventory = serializers.IntegerField(min_value=1, max_value=MAX_BIGINT)
    location = serializers.CharField(max_length=100)


class AssignLocationsSerializer(serializers.Serializer):
    MAX_ASSIGNMENTS = 300

    assignments = LocationAssignmentSerializer(many=True, min_length=1, max_length=MAX_ASSIGNMENTS)


class LinkPersonalSerializer(serializers.Serializer):
    destination_key = serializers.CharField(max_length=300)
    personal = serializers.PrimaryKeyRelatedField(queryset=Personal.objects.all())

    def validate_destination_key(self, value):
        key = destination_key(value)
        if not key:
            raise serializers.ValidationError('Clave de destino inválida.')
        return key
