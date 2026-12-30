"""
Transfers between warehouses (SYSPCC-047).

    GET  transfers/                              filters: warehouse, direction, status,
    GET  transfers/summary/                      pending_resolution, date_from, date_to,
    GET  transfers/export/                       (same filters as the list, Excel)
    GET  transfers/{id}/                         search, ordering
    GET  transfers/{id}/guide-pdf/               origin, destination or Logistics
    POST transfers/                              who operates the origin
    POST transfers/{id}/receive/                 who operates the destination
    POST transfers/{id}/cancel/                  who operates the origin, or LOGISTICS_CHIEF
    POST transfers/{id}/resolve-difference/      LOGISTICS_CHIEF / LOGISTICS_SUPERVISOR
"""
import logging
import re

from django.db.models import CharField, Count, Exists, OuterRef, Q, Sum, Value
from django.db.models.functions import Cast, Concat, ExtractYear, LPad
from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.enums import TransferStatusChoices
from apps.warehouse.models import WarehouseTransferItem
from apps.warehouse.permissions import CanResolveTransferDifference, IsWarehouseRole
from apps.warehouse.query_guard import RejectNulQueryParamsMixin
from apps.warehouse.serializers_transfers import (
    TransferCancelSerializer,
    TransferCreateSerializer,
    TransferReceiveSerializer,
    TransferResolveSerializer,
    transfer_data,
    transfer_detail_data,
)
from apps.warehouse.services import access
from apps.warehouse import views as warehouse_views
from apps.warehouse.services import transfers as transfers_svc
from apps.warehouse.services.exports import XLSX_CONTENT_TYPE
from apps.warehouse.services.transfer_export import build_transfers_workbook
from apps.warehouse.services.guides import GuideNumberBusyError
from apps.warehouse.services.pdf_generator import generate_transfer_guide_pdf, get_group_filename
from apps.warehouse.throttling import WarehouseTransferThrottle
from apps.warehouse.views import (
    WarehousePagination,
    _exit_conflict_response,
    _no_store,
    _parse_date_range,
)

logger = logging.getLogger(__name__)

DIRECTIONS = ('incoming', 'outgoing', 'all')
ORDERING = {
    'created_at': 'created_at',
    'movement_date': 'out_group__movement_date',
    'transfer_number': 'pk',
    'status': 'status',
}
_SEARCH_MAX_LENGTH = 100
_RELATED = (
    'origin', 'destination', 'out_group', 'created_by', 'received_by', 'cancelled_by', 'resolved_by',
    'request',
)
_NOT_FOUND = {
    'error': True, 'status_code': 404, 'detail': 'El traslado no existe.', 'code': 'not_found',
}


def _search_q(text: str) -> Q:
    lines = WarehouseTransferItem.objects.filter(
        Q(inventory__product_code__icontains=text) | Q(inventory__description__icontains=text),
        transfer_id=OuterRef('pk'),
    )
    return (
        Q(number__icontains=text)
        | Q(out_group__internal_guide_number__icontains=text)
        | Q(Exists(lines))
    )


def _numbered(queryset):
    """Annotates ``TR-AAAA-NNNNNN`` (same as ``WarehouseTransfer.transfer_number``) to search it."""
    return queryset.annotate(number=Concat(
        Value('TR-'),
        Cast(ExtractYear('created_at'), CharField()),
        Value('-'),
        LPad(Cast('pk', CharField()), 6, Value('0')),
        output_field=CharField(),
    ))


class WarehouseTransferViewSet(RejectNulQueryParamsMixin, viewsets.GenericViewSet):
    pagination_class = WarehousePagination
    serializer_class = TransferCreateSerializer      # what OPTIONS describes
    lookup_value_regex = r'\d{1,18}'

    def get_permissions(self):
        if self.action == 'resolve_difference':
            return [IsAuthenticated(), IsWarehouseRole(), CanResolveTransferDifference()]
        return [IsAuthenticated(), IsWarehouseRole()]

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.action in ('create', 'receive', 'cancel', 'resolve_difference'):
            throttles.append(WarehouseTransferThrottle())
        return throttles

    def get_queryset(self):
        # Every read and action starts here: out of scope is a 404.
        return transfers_svc.visible_transfers(self.request.user).select_related(*_RELATED)

    # -- helpers ---------------------------------------------------------------

    def _reader(self) -> dict:
        user = self.request.user
        return {
            'user_id': user.pk,
            'operable_ids': set(access.operable_warehouses(user).values_list('pk', flat=True)),
            'roles': transfers_svc.roles_of(user),
        }

    def _detail(self, transfer, *, code=status.HTTP_200_OK) -> Response:
        transfer = self.get_queryset().get(pk=transfer.pk)
        reaches_origin = access.accessible_warehouses(self.request.user).filter(
            pk=transfer.origin_id,
        ).exists()
        return _no_store(Response(transfer_detail_data(
            transfer,
            capabilities=transfers_svc.capabilities(transfer, **self._reader()),
            reaches_origin=reaches_origin,
        ), status=code))

    def _find(self, pk):
        return self.get_queryset().filter(pk=int(pk)).first()

    def _selected_warehouse(self):
        return access.resolve_warehouse(
            self.request.user, self.request.query_params.get('warehouse'), required=False,
        )

    def _directed(self, queryset, direction: str, warehouse):
        """``incoming`` / ``outgoing`` relative to ``warehouse``, or to the whole scope."""
        if warehouse is not None:
            ids = [warehouse.pk]
        else:
            warehouses = access.read_scope(self.request.user)
            ids = None if warehouses is None else [w.pk for w in warehouses]
        if ids is None:
            return queryset
        incoming, outgoing = Q(destination_id__in=ids), Q(origin_id__in=ids)
        return queryset.filter(
            {'incoming': incoming, 'outgoing': outgoing, 'all': incoming | outgoing}[direction]
        )

    def _filtered(self, params):
        direction = params.get('direction') or 'all'
        if direction not in DIRECTIONS:
            raise ValidationError({'direction': 'Use incoming, outgoing o all.'})
        queryset = self._directed(self.get_queryset(), direction, self._selected_warehouse())

        state = params.get('status')
        if state:
            if state not in TransferStatusChoices.values:
                raise ValidationError({'status': 'Estado de traslado no válido.'})
            queryset = queryset.filter(status=state)
        if params.get('pending_resolution') == 'true':
            queryset = queryset.filter(
                status=TransferStatusChoices.RECEIVED_WITH_DIFFERENCE, resolution='',
            )
        request_id = params.get('request')
        if request_id:
            if not (request_id.isascii() and request_id.isdigit() and len(request_id) <= 18):
                raise ValidationError({'request': 'Requerimiento no válido.'})
            queryset = queryset.filter(request_id=int(request_id))
        date_from, date_to = _parse_date_range(params)
        if date_from:
            queryset = queryset.filter(out_group__movement_date__gte=date_from)
        if date_to:
            queryset = queryset.filter(out_group__movement_date__lte=date_to)
        search = (params.get('search') or '').strip()[:_SEARCH_MAX_LENGTH]
        if search:
            queryset = _numbered(queryset).filter(_search_q(search))

        ordering = (params.get('ordering') or '-created_at').strip()
        descending = ordering.startswith('-')
        field = ORDERING.get(ordering[1:] if descending else ordering)
        if field is None:
            field, descending = 'created_at', True
        sign = '-' if descending else ''
        return queryset.order_by(f'{sign}{field}', f'{sign}pk')

    # -- reads -----------------------------------------------------------------

    @extend_schema(
        tags=['warehouse'], summary='Traslados entre almacenes (dentro del alcance)',
        parameters=[OpenApiParameter(n, str, required=False) for n in (
            'warehouse', 'direction', 'status', 'pending_resolution', 'date_from', 'date_to',
            'search', 'ordering', 'page', 'page_size', 'request')],
        responses={200: dict},
    )
    def list(self, request):
        page = self.paginate_queryset(self._filtered(request.query_params))
        totals = {
            row['transfer_id']: row
            for row in (
                WarehouseTransferItem.objects.filter(transfer__in=page)
                .order_by().values('transfer_id')
                .annotate(count=Count('pk'), sent=Sum('quantity_sent'))
            )
        }
        reader = self._reader()
        return _no_store(self.get_paginated_response([
            transfer_data(
                transfer,
                capabilities=transfers_svc.capabilities(transfer, **reader),
                items_count=totals[transfer.pk]['count'],
                total_sent=totals[transfer.pk]['sent'],
            )
            for transfer in page
        ]))

    @extend_schema(
        tags=['warehouse'], summary='Contadores de traslados para las insignias',
        parameters=[OpenApiParameter('warehouse', str, required=False)], responses={200: dict},
    )
    @action(detail=False, methods=['get'])
    def summary(self, request):
        warehouse = self._selected_warehouse()
        queryset = self.get_queryset()
        in_transit = queryset.filter(status=TransferStatusChoices.IN_TRANSIT)
        return _no_store(Response({
            'incoming_in_transit': self._directed(in_transit, 'incoming', warehouse).count(),
            'outgoing_in_transit': self._directed(in_transit, 'outgoing', warehouse).count(),
            'pending_resolution': self._directed(queryset, 'all', warehouse).filter(
                status=TransferStatusChoices.RECEIVED_WITH_DIFFERENCE, resolution='',
            ).count(),
        }))

    @extend_schema(tags=['warehouse'], summary='Exportar los traslados a Excel (una fila por línea)', responses={200: bytes})
    @action(detail=False, methods=['get'])
    def export(self, request):
        workbook, rows = build_transfers_workbook(self._filtered(request.query_params))
        response = HttpResponse(content_type=XLSX_CONTENT_TYPE)
        response['Content-Disposition'] = 'attachment; filename="traslados.xlsx"'
        workbook.save(response)
        logger.info('warehouse.export user_id=%s export=transfers rows=%s', request.user.pk, rows)
        return _no_store(response)

    @extend_schema(tags=['warehouse'], summary='Detalle de un traslado', responses={200: dict, 404: dict})
    def retrieve(self, request, pk=None):
        transfer = self._find(pk)
        if transfer is None:
            return Response(_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return self._detail(transfer)

    @extend_schema(tags=['warehouse'], summary='Guía de traslado en PDF', responses={200: bytes, 404: dict})
    @action(detail=True, methods=['get'], url_path='guide-pdf')
    def guide_pdf(self, request, pk=None):
        """
        Scoped by the transfer, not by the voucher: the destination gets the guide of what it is
        going to receive and nothing else of the origin.
        """
        transfer = self._find(pk)
        if transfer is None:
            return Response(_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        response = HttpResponse(generate_transfer_guide_pdf(transfer), content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="{get_group_filename(transfer.out_group)}"'
        return _no_store(response)

    # -- writes ----------------------------------------------------------------

    @extend_schema(tags=['warehouse'], summary='Enviar material a otro almacén', request=TransferCreateSerializer, responses={201: dict, 400: dict, 403: dict, 409: dict})
    def create(self, request):
        serializer = TransferCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        origin = access.resolve_warehouse(request.user, d.get('origin'), write=True)
        try:
            transfer = transfers_svc.create_transfer(
                user=request.user,
                origin=origin,
                destination=d['destination'],
                items=d['items'],
                notes=d['notes'] or '',
                movement_date=d.get('movement_date'),
            )
        except transfers_svc.InsufficientStock as exc:
            logger.info('warehouse.transfer.insufficient_stock user_id=%s origin_id=%s', request.user.pk, origin.pk)
            return Response({
                'error': True, 'status_code': exc.status_code, 'detail': str(exc.detail),
                'code': exc.default_code, 'items': exc.items,
            }, status=exc.status_code)
        except GuideNumberBusyError as exc:
            return _exit_conflict_response(exc)
        warehouse_views._enqueue_group_pdf_upload(transfer.out_group)
        return self._detail(transfer, code=status.HTTP_201_CREATED)

    def _act(self, request, pk, serializer_class, operation, group_field=None):
        """Common shape of the actions: scope (404), payload, service, voucher PDF, detail."""
        found = self._find(pk)
        if found is None:
            return Response(_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = serializer_class(data=request.data, context={'transfer': found})
        serializer.is_valid(raise_exception=True)
        transfer = operation(user=request.user, transfer_id=int(pk), **serializer.validated_data)
        group = getattr(transfer, group_field(transfer)) if group_field else None
        if group is not None:
            warehouse_views._enqueue_group_pdf_upload(group)
        return self._detail(transfer)

    @extend_schema(tags=['warehouse'], summary='Confirmar la recepción de un traslado', request=TransferReceiveSerializer, responses={200: dict, 400: dict, 403: dict, 404: dict, 409: dict})
    @action(detail=True, methods=['post'])
    def receive(self, request, pk=None):
        return self._act(
            request, pk, TransferReceiveSerializer, transfers_svc.receive_transfer,
            lambda transfer: 'in_group',
        )

    @extend_schema(tags=['warehouse'], summary='Anular un traslado en tránsito', request=TransferCancelSerializer, responses={200: dict, 400: dict, 403: dict, 404: dict, 409: dict})
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        return self._act(
            request, pk, TransferCancelSerializer, transfers_svc.cancel_transfer,
            lambda transfer: 'cancel_group',
        )

    @extend_schema(tags=['warehouse'], summary='Conciliar la diferencia de un traslado', request=TransferResolveSerializer, responses={200: dict, 400: dict, 403: dict, 404: dict, 409: dict})
    @action(detail=True, methods=['post'], url_path='resolve-difference')
    def resolve_difference(self, request, pk=None):
        return self._act(
            request, pk, TransferResolveSerializer, transfers_svc.resolve_difference,
            lambda transfer: 'return_group',
        )
