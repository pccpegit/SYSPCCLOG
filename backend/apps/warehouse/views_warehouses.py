"""
Warehouses and the user's scope (SYSPCC-045).

    GET   scope/                              warehouses of the user (bootstrap of the frontend)
    GET   warehouses/  warehouses/{id}/       within the user's scope
    GET   warehouses/available-projects/      LOGISTICS_CHIEF
    POST  warehouses/                         LOGISTICS_CHIEF
    PATCH warehouses/{id}/                    LOGISTICS_CHIEF
    GET   warehouses/destinations/            every warehouse role (SYSPCC-047)
"""
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.enums import WarehouseKindChoices
from apps.warehouse.permissions import CanManageWarehouses, IsWarehouseRole
from apps.warehouse.query_guard import RejectNulQueryParamsMixin
from apps.warehouse.serializers_warehouses import (
    WarehouseCreateSerializer,
    WarehouseDetailSerializer,
    WarehouseSerializer,
    WarehouseUpdateSerializer,
    project_ref,
    warehouse_ref,
)
from apps.warehouse.services import access
from apps.warehouse.services import warehouses as warehouses_svc
from apps.warehouse.views import WarehousePagination


def _operable_ids(user) -> set:
    return set(access.operable_warehouses(user).values_list('pk', flat=True))


class ScopeView(APIView):
    """Unpaginated on purpose: the short list the warehouse selector is built from."""

    permission_classes = [IsAuthenticated, IsWarehouseRole]

    @extend_schema(tags=['warehouse'], summary='Almacenes del usuario', responses={200: dict})
    def get(self, request):
        scope = access.user_scope(request.user)
        warehouses, operable = scope['warehouses'], scope['operable_ids']
        default = next(
            (w for w in warehouses if w.kind == WarehouseKindChoices.CENTRAL),
            next((w for w in warehouses if w.pk in operable), None),
        )
        response = Response({
            'warehouses': WarehouseSerializer(warehouses, many=True, context={'operable_ids': operable}).data,
            'default_warehouse_id': default.pk if default else None,
            'can_view_all': scope['can_view_all'],
            'can_manage_warehouses': scope['can_manage_warehouses'],
            'can_manage_catalog': scope['can_manage_catalog'],
        })
        response['Cache-Control'] = 'no-store'
        return response


class WarehouseViewSet(RejectNulQueryParamsMixin, viewsets.GenericViewSet):
    pagination_class = WarehousePagination
    serializer_class = WarehouseDetailSerializer
    lookup_value_regex = r'\d+'
    http_method_names = ['get', 'post', 'patch', 'head', 'options']

    def get_permissions(self):
        if self.action in ('create', 'partial_update', 'available_projects'):
            return [IsAuthenticated(), IsWarehouseRole(), CanManageWarehouses()]
        return [IsAuthenticated(), IsWarehouseRole()]

    def get_queryset(self):
        return access.accessible_warehouses(self.request.user)

    def get_object(self):
        text = self.kwargs['pk']
        pk = int(text) if len(text) <= access.MAX_REFERENCE_LENGTH else None
        warehouse = None
        if pk is not None and pk <= 2 ** 63 - 1:
            warehouse = self.get_queryset().filter(pk=pk).first()
        if warehouse is None:       # out of scope and inexistent answer the same
            raise access.WarehouseNotFound()
        return warehouse

    def _data(self, instance, *, many=False):
        warehouses = list(instance) if many else [instance]
        context = {
            'operable_ids': _operable_ids(self.request.user),
            'items_with_stock': warehouses_svc.items_with_stock(warehouses),
        }
        return WarehouseDetailSerializer(
            warehouses if many else instance, many=many, context=context,
        ).data

    @extend_schema(tags=['warehouse'], summary='Almacenes (dentro del alcance)', responses={200: WarehouseDetailSerializer(many=True)})
    def list(self, request):
        page = self.paginate_queryset(self.get_queryset())
        return self.get_paginated_response(self._data(page, many=True))

    @extend_schema(tags=['warehouse'], summary='Detalle de un almacén', responses={200: WarehouseDetailSerializer})
    def retrieve(self, request, pk=None):
        return Response(self._data(self.get_object()))

    @extend_schema(tags=['warehouse'], summary='Crear el almacén de un proyecto', request=WarehouseCreateSerializer, responses={201: WarehouseDetailSerializer})
    def create(self, request):
        serializer = WarehouseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        warehouse = warehouses_svc.create_project_warehouse(
            project=serializer.validated_data['project'],
            name=serializer.validated_data['name'],
            user=request.user,
        )
        return Response(self._data(warehouse), status=status.HTTP_201_CREATED)

    @extend_schema(tags=['warehouse'], summary='Renombrar, activar o desactivar', request=WarehouseUpdateSerializer, responses={200: WarehouseDetailSerializer})
    def partial_update(self, request, pk=None):
        warehouse = self.get_object()
        # partial: in a multipart / form body DRF would read an absent boolean as False.
        serializer = WarehouseUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        warehouse = warehouses_svc.update_warehouse(warehouse, user=request.user, **serializer.validated_data)
        return Response(self._data(warehouse))

    @extend_schema(tags=['warehouse'], summary='Almacenes a los que se puede trasladar material', responses={200: dict})
    @action(detail=False, methods=['get'])
    def destinations(self, request):
        """Unpaginated on purpose: the short list of the destination selector. No stock data."""
        return Response([warehouse_ref(w) for w in warehouses_svc.transfer_destinations()])

    @extend_schema(tags=['warehouse'], summary='Proyectos activos sin almacén', responses={200: dict})
    @action(detail=False, methods=['get'], url_path='available-projects')
    def available_projects(self, request):
        return Response([project_ref(p) for p in warehouses_svc.available_projects()])
