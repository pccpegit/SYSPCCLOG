"""
Loans of tools and equipment (SYSPCC-052). Every rule lives in ``services/tool_loans.py``.

    GET  tool-loans/                 filters: warehouse, status, kind, personal, worker_key,
                                     inventory, date, date_from, date_to, search;
                                     with_returns=true adds the returns of each loan
    GET  tool-loans/workers/         search: name, or a whole DNI / badge number
    GET  tool-loans/summary/         warehouse keepers (their warehouses) and Logistics (all)
    GET  tool-loans/{id}/
    POST tool-loans/                 only the keeper of that warehouse
    POST tool-loans/return/
    POST tool-loans/{id}/cancel/
"""
import logging

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.warehouse.permissions import CanHandTools, IsWarehouseRole
from apps.warehouse.query_guard import RejectNulQueryParamsMixin
from apps.warehouse.serializers_tool_loans import (
    LoanCancelSerializer,
    LoanCreateSerializer,
    LoanReturnSerializer,
    loan_data,
    loan_detail_data,
    out_of_service_data,
    return_data,
    worker_row_data,
)
from apps.warehouse.services import access, tool_loans
from apps.warehouse.throttling import WarehouseLoanThrottle
from apps.warehouse.views import WarehousePagination, _no_store

logger = logging.getLogger(__name__)

_SEARCH_MAX_LENGTH = 100
_WRITES = ('create', 'return_loans', 'cancel')


def insufficient_stock_response(exc):
    """``INSUFFICIENT_AVAILABLE_STOCK`` keeps the project envelope and adds ``items``."""
    return Response({
        'error': True, 'status_code': exc.status_code, 'detail': str(exc.detail),
        'code': exc.default_code, 'items': exc.items,
    }, status=exc.status_code)


def _query(*names):
    return [OpenApiParameter(name, str, required=False) for name in names]


class ToolLoanViewSet(RejectNulQueryParamsMixin, viewsets.GenericViewSet):
    pagination_class = WarehousePagination
    serializer_class = LoanCreateSerializer      # what OPTIONS describes
    lookup_value_regex = r'\d{1,18}'

    def get_permissions(self):
        if self.action in _WRITES:
            return [IsAuthenticated(), IsWarehouseRole(), CanHandTools()]
        return [IsAuthenticated(), IsWarehouseRole()]

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.action in _WRITES:
            throttles.append(WarehouseLoanThrottle())
        return throttles

    # -- helpers ---------------------------------------------------------------

    def _selected_warehouse(self):
        """``?warehouse=`` checked against the scope; ``None`` = everything the user reads."""
        return access.resolve_warehouse(
            self.request.user, self.request.query_params.get('warehouse'), required=False,
        )

    def _search(self) -> str:
        return (self.request.query_params.get('search') or '').strip()[:_SEARCH_MAX_LENGTH]

    # -- reads -----------------------------------------------------------------

    @extend_schema(
        tags=['warehouse'], summary='Préstamos (dentro del alcance)',
        parameters=[
            *_query(
                'warehouse', 'kind', 'personal', 'worker_key', 'inventory', 'date', 'search',
                'page', 'page_size',
            ),
            OpenApiParameter('status', str, required=False, enum=list(tool_loans.STATUS_FILTERS)),
            OpenApiParameter(
                'date_from', OpenApiTypes.DATE, required=False,
                description='Préstamos con fecha de préstamo desde este día (AAAA-MM-DD, inclusive).',
            ),
            OpenApiParameter(
                'date_to', OpenApiTypes.DATE, required=False,
                description='Préstamos con fecha de préstamo hasta este día (AAAA-MM-DD, inclusive).',
            ),
            OpenApiParameter(
                'with_returns', OpenApiTypes.BOOL, required=False,
                description='true: cada préstamo incluye returns[], como en el detalle.',
            ),
        ],
        responses={200: dict, 400: dict, 403: dict, 404: dict},
    )
    def list(self, request):
        params = request.query_params.dict()
        params['search'] = self._search()
        queryset = tool_loans.filter_loans(
            tool_loans.visible_loans(request.user, self._selected_warehouse()), params,
        )
        serialize = loan_data
        if tool_loans.wants_returns(params):
            queryset, serialize = tool_loans.prefetch_returns(queryset), loan_detail_data
        page = self.paginate_queryset(queryset)
        return _no_store(self.get_paginated_response([serialize(loan) for loan in page]))

    @extend_schema(tags=['warehouse'], summary='Detalle de un préstamo con sus devoluciones', responses={200: dict, 404: dict})
    def retrieve(self, request, pk=None):
        return _no_store(Response(loan_detail_data(tool_loans.get_loan(request.user, int(pk)))))

    @extend_schema(
        tags=['warehouse'], summary='Trabajadores con préstamos vigentes',
        parameters=[
            *_query('warehouse', 'page', 'page_size'),
            OpenApiParameter(
                'search', str, required=False,
                description='Parte del nombre, o el DNI o número de fotocheck completo.',
            ),
        ],
        responses={200: dict},
    )
    @action(detail=False, methods=['get'])
    def workers(self, request):
        queryset = tool_loans.workers_queryset(
            request.user, self._selected_warehouse(), search=self._search(),
        )
        page = self.paginate_queryset(queryset)
        return _no_store(self.get_paginated_response(
            [worker_row_data(row) for row in tool_loans.worker_rows(page)],
        ))

    @extend_schema(
        tags=['warehouse'], summary='Contadores de préstamos',
        parameters=_query('warehouse'), responses={200: dict},
    )
    @action(detail=False, methods=['get'])
    def summary(self, request):
        return _no_store(Response(tool_loans.summary(request.user, self._selected_warehouse())))

    # -- writes ----------------------------------------------------------------

    @extend_schema(tags=['warehouse'], summary='Prestar ítems a un trabajador', request=LoanCreateSerializer, responses={200: dict, 201: dict, 400: dict, 403: dict, 409: dict})
    def create(self, request):
        serializer = LoanCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        raw = d.get('warehouse')
        # A retry must get its answer although the warehouse was deactivated since: the service
        # checks that it is active after looking for the ``request_key``.
        warehouse = access.resolve_warehouse(request.user, raw, write=not str(raw or '').strip())
        try:
            batch = tool_loans.create_loans(
                user=request.user, warehouse=warehouse, items=d['items'],
                request_key=d['request_key'], personal_id=d.get('personal'),
                worker_name=d['worker_name'], worker_position=d['worker_position'],
                kind=d['kind'], loan_date=d.get('loan_date'), due_date=d.get('due_date'),
            )
        except tool_loans.InsufficientAvailableStock as exc:
            logger.info(
                'warehouse.tool_loan.insufficient_stock user_id=%s warehouse_id=%s',
                request.user.pk, warehouse.pk,
            )
            return insufficient_stock_response(exc)
        return _no_store(Response(
            {'request_key': str(batch.request_key), 'loans': [loan_data(l) for l in batch.loans]},
            status=status.HTTP_201_CREATED if batch.created else status.HTTP_200_OK,
        ))

    @extend_schema(tags=['warehouse'], summary='Devolver en lote', request=LoanReturnSerializer, responses={200: dict, 400: dict, 403: dict, 404: dict, 409: dict})
    @action(detail=False, methods=['post'], url_path='return')
    def return_loans(self, request):
        serializer = LoanReturnSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        warehouse = access.resolve_warehouse(request.user, d.get('warehouse'), write=True)
        batch = tool_loans.return_loans(
            user=request.user, warehouse=warehouse, items=d['items'],
            returned_on=d.get('returned_on'),
        )
        permissions = tool_loans.OutOfServicePermissions(request.user)
        return _no_store(Response({
            'returns': [return_data(event) for event in batch.returns],
            'loans': [loan_data(loan) for loan in batch.loans],
            'out_of_service': [
                out_of_service_data(record, permissions) for record in batch.out_of_service
            ],
        }))

    @extend_schema(tags=['warehouse'], summary='Anular un préstamo registrado por error', request=LoanCancelSerializer, responses={200: dict, 400: dict, 403: dict, 404: dict, 409: dict})
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        serializer = LoanCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        loan = tool_loans.cancel_loan(
            user=request.user, loan_id=int(pk), reason=serializer.validated_data['reason'] or '',
        )
        return _no_store(Response(loan_detail_data(tool_loans.get_loan(request.user, loan.pk))))
