"""Serializers of the warehouse endpoints (SYSPCC-045)."""
from rest_framework import serializers

from apps.core.models import Project
from apps.warehouse.models import Warehouse


def warehouse_ref(warehouse) -> dict | None:
    """Short form embedded in stock rows, movements and vales."""
    if warehouse is None:
        return None
    return {'id': warehouse.pk, 'code': warehouse.code, 'name': warehouse.name, 'kind': warehouse.kind}


def project_ref(project) -> dict | None:
    if project is None:
        return None
    return {'id': project.pk, 'code': project.code, 'name': project.name}


class WarehouseSerializer(serializers.ModelSerializer):
    """``context['operable_ids']``: warehouses the reader may write to."""

    project = serializers.SerializerMethodField()
    can_operate = serializers.SerializerMethodField()

    class Meta:
        model = Warehouse
        fields = ['id', 'code', 'name', 'kind', 'project', 'is_active', 'can_operate']

    def get_project(self, obj):
        return project_ref(obj.project)

    def get_can_operate(self, obj) -> bool:
        return obj.pk in self.context['operable_ids']


class WarehouseDetailSerializer(WarehouseSerializer):
    """``context['items_with_stock']``: ``{warehouse_id: count}`` of the warehouses shown."""

    items_with_stock = serializers.SerializerMethodField()

    class Meta(WarehouseSerializer.Meta):
        fields = WarehouseSerializer.Meta.fields + [
            'items_with_stock', 'created_at', 'receives_request_deliveries',
        ]

    def get_items_with_stock(self, obj) -> int:
        return self.context['items_with_stock'][obj.pk]


class WarehouseCreateSerializer(serializers.Serializer):
    project = serializers.PrimaryKeyRelatedField(
        queryset=Project.objects.filter(is_active=True),
        error_messages={
            'required': 'Seleccione el proyecto.',
            'null': 'Seleccione el proyecto.',
            'does_not_exist': 'El proyecto seleccionado no existe o está inactivo.',
            'incorrect_type': 'El proyecto seleccionado no es válido.',
        },
    )
    name = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default='',
        error_messages={'max_length': 'El nombre admite como máximo 200 caracteres.'},
    )


class WarehouseUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(
        max_length=200, required=False,
        error_messages={
            'blank': 'Indique el nombre del almacén.',
            'max_length': 'El nombre admite como máximo 200 caracteres.',
        },
    )
    is_active = serializers.BooleanField(required=False)
    receives_request_deliveries = serializers.BooleanField(required=False)
