"""
Unserviceable tools and equipment (SYSPCC-054). Every rule lives in ``services/tool_loans.py``.

    GET  out-of-service/                  filters: warehouse, status (open by default), reason,
                                          resolution, inventory, search
    GET  out-of-service/{id}/
    POST out-of-service/                  set aside from the shelf: who operates the warehouse
    POST out-of-service/{id}/repair/      who operates the warehouse
    POST out-of-service/{id}/write-off/   Logistics chief or supervisor, never who reported it

``IsWarehouseRole`` is the only view permission: the service decides the rest after finding the
record, so one out of scope answers 404 to everybody, whatever their role.
"""
import logging

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.enums import OutOfServiceReasonChoices, OutOfServiceResolutionChoices
from apps.warehouse.permissions import IsWarehouseRole
from apps.warehouse.query_guard import RejectNulQueryParamsMixin
from apps.warehouse.serializers_tool_loans import (
    OutOfServiceCreateSerializer,
    OutOfServiceResolveSerializer,
    out_of_service_data,
)
from apps.warehouse.services import access, tool_loans
from apps.warehouse.throttling import WarehouseLoanThrottle
from apps.warehouse.views import WarehousePagination, _no_store
from apps.warehouse.views_tool_loans import insufficient_stock_response

logger = logging.getLogger(__name__)

_SEARCH_MAX_LENGTH = 100
_WRITES = ('create', 'repair', 'write_off')
_ERRORS = {400: dict, 403: dict, 404: dict, 409: dict}


class OutOfServiceViewSet(RejectNulQueryParamsMixin, viewsets.GenericViewSet):
    pagination_class = WarehousePagination
    serializer_class = OutOfServiceCreateSerializer      # what OPTIONS describes
    lookup_value_regex = r'\d{1,18}'
    permission_classes = [IsAuthenticated, IsWarehouseRole]

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.action in _WRITES:
            throttles.append(WarehouseLoanThrottle())
        return throttles

    def _data(self, records) -> list:
        permissions = tool_loans.OutOfServicePermissions(self.request.user)
        return [out_of_service_data(record, permissions) for record in records]

    # -- reads -----------------------------------------------------------------

    @extend_schema(
        tags=['warehouse'], summary='Equipos inoperativos (dentro del alcance)',
        parameters=[
            OpenApiParameter('warehouse', str, required=False),
            OpenApiParameter(
                'status', str, required=False, enum=list(tool_loans.RECORD_FILTERS),
                description='Por defecto, open.',
            ),
            OpenApiParameter('reason', str, required=False, enum=OutOfServiceReasonChoices.values),
            OpenApiParameter(
                'resolution', str, required=False, enum=OutOfServiceResolutionChoices.values,
                description='Envíelo con status=resolved o all.',
            ),
            OpenApiParameter('inventory', int, required=False),
            OpenApiParameter(
                'search', str, required=False,
                description='Código, descripción, serie o nota del reporte.',
            ),
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('page_size', int, required=False),
        ],
        responses={200: dict, 400: dict, 403: dict, 404: dict},
    )
    def list(self, request):
        params = request.query_params.dict()
        params['search'] = (params.get('search') or '').strip()[:_SEARCH_MAX_LENGTH]
        warehouse = access.resolve_warehouse(
            request.user, params.get('warehouse'), required=False,
        )
        queryset = tool_loans.filter_out_of_service(
            tool_loans.visible_out_of_service(request.user, warehouse), params,
        )
        page = self.paginate_queryset(queryset)
        return _no_store(self.get_paginated_response(self._data(page)))

    @extend_schema(tags=['warehouse'], summary='Detalle de un inoperativo', responses={200: dict, 403: dict, 404: dict})
    def retrieve(self, request, pk=None):
        record = tool_loans.get_out_of_service(request.user, int(pk))
        return _no_store(Response(self._data([record])[0]))

    # -- writes ----------------------------------------------------------------

    @extend_schema(
        tags=['warehouse'], summary='Marcar inoperativo desde el estante',
        request=OutOfServiceCreateSerializer, responses={201: dict, **_ERRORS},
    )
    def create(self, request):
        serializer = OutOfServiceCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        warehouse = access.resolve_warehouse(request.user, d.get('warehouse'), write=True)
        try:
            record = tool_loans.mark_out_of_service(
                user=request.user, warehouse=warehouse, inventory_id=d['inventory_id'],
                quantity=d['quantity'], reason=d['reason'] or '', note=d['note'] or '',
                reported_on=d.get('reported_on'),
            )
        except tool_loans.InsufficientAvailableStock as exc:
            logger.info(
                'warehouse.out_of_service.insufficient_stock user_id=%s warehouse_id=%s',
                request.user.pk, warehouse.pk,
            )
            return insufficient_stock_response(exc)
        return _no_store(Response(self._data([record])[0], status=status.HTTP_201_CREATED))

    def _resolve(self, request, pk, operation):
        serializer = OutOfServiceResolveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        result = operation(
            user=request.user, record_id=int(pk), note=d['note'] or '', quantity=d['quantity'],
        )
        records = [result.resolved] + ([result.remaining] if result.remaining else [])
        resolved, *remaining = self._data(records)
        return _no_store(Response({
            'resolved': resolved, 'remaining': remaining[0] if remaining else None,
        }))

    @extend_schema(
        tags=['warehouse'], summary='Marcar como reparado (vuelve a disponible)',
        request=OutOfServiceResolveSerializer, responses={200: dict, **_ERRORS},
    )
    @action(detail=True, methods=['post'])
    def repair(self, request, pk=None):
        return self._resolve(request, pk, tool_loans.repair_out_of_service)

    @extend_schema(
        tags=['warehouse'], summary='Dar de baja (reduce las existencias)',
        request=OutOfServiceResolveSerializer, responses={200: dict, **_ERRORS},
    )
    @action(detail=True, methods=['post'], url_path='write-off')
    def write_off(self, request, pk=None):
        return self._resolve(request, pk, tool_loans.write_off_out_of_service)
