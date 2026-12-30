"""
Supplier, Quotation, and PurchaseOrder viewsets.
"""

import logging

from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter
from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.exceptions import APIException

from apps.rq.models import Supplier, Quotation, QuotationItem, PurchaseOrder, PurchaseOrderItem
from apps.rq.serializers.supplier import SupplierSerializer
from apps.rq.serializers.quotation import QuotationSerializer, QuotationItemSerializer
from apps.rq.serializers.purchase_order import PurchaseOrderSerializer, PurchaseOrderItemSerializer
from apps.core.permissions import IsAdminOrReadOnly, IsLogisticsStaff
from apps.rq.permissions import get_accessible_requests_queryset
from apps.rq.services.number_generator import PONumberGenerator

logger = logging.getLogger(__name__)

# Safe (read-only) HTTP methods
SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')


class NumberingConflict(APIException):
    """
    SYSPCC-007: raised when a document-numbering race (RQ/PO/movement number)
    produces an IntegrityError despite the select_for_update() lock — e.g. the
    very first number for a given prefix/year, where there is no existing row
    to lock. Maps to 409 so the client can retry instead of seeing a 500.
    """
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Conflicto al generar el número de documento, intente nuevamente.'
    default_code = 'numbering_conflict'


@extend_schema_view(
    list=extend_schema(tags=['suppliers'], summary='List suppliers'),
    retrieve=extend_schema(tags=['suppliers'], summary='Get supplier detail'),
    create=extend_schema(tags=['suppliers'], summary='Create supplier'),
    update=extend_schema(tags=['suppliers'], summary='Update supplier'),
    destroy=extend_schema(tags=['suppliers'], summary='Delete supplier'),
)
class SupplierViewSet(viewsets.ModelViewSet):
    """
    FIX-08 / SYSPCC-050: creating a supplier requires logistics staff or a Django
    admin; updating and deleting require a Django admin. All authenticated users
    may read supplier data.

    SYSPCC-011 FIX 1 (evaluated, intentionally NOT scoped): Supplier is global
    vendor master data (RUC/business name/contact) with no FK back to Request,
    Quotation or PurchaseOrder — it's shared catalog data used across every RQ,
    not something a single RQ "belongs" to. Unlike Quotation/PurchaseOrder there
    is no per-RQ ownership to filter by, so read access intentionally stays
    company-wide for any authenticated user (any role may need to look up a
    vendor while drafting a request or comparing quotes).
    """

    queryset = Supplier.objects.all()
    serializer_class = SupplierSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['is_active', 'category', 'city']
    search_fields = ['ruc', 'business_name', 'trade_name', 'category']
    ordering_fields = ['business_name', 'created_at']
    ordering = ['business_name']

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated()]
        # SYSPCC-050: logistics registers a new vendor while quoting («+ Nuevo»
        # on the quotation form). Editing or deleting the shared vendor master
        # stays with Django admins.
        if self.action == 'create':
            return [IsAuthenticated(), (IsLogisticsStaff | IsAdminOrReadOnly)()]
        return [IsAuthenticated(), IsAdminOrReadOnly()]

    def perform_create(self, serializer):
        supplier = serializer.save()
        # Supplier has no author column: the log is the trail of who registered it.
        logger.info('supplier.created', extra={'supplier_id': supplier.pk, 'user_id': self.request.user.pk})


@extend_schema_view(
    list=extend_schema(tags=['quotations'], summary='List quotations'),
    retrieve=extend_schema(tags=['quotations'], summary='Get quotation detail'),
    create=extend_schema(tags=['quotations'], summary='Create quotation'),
    update=extend_schema(tags=['quotations'], summary='Update quotation'),
    destroy=extend_schema(tags=['quotations'], summary='Delete quotation'),
)
class QuotationViewSet(viewsets.ModelViewSet):
    """
    FIX-08 + FIX-16: Write operations and the select action require logistics staff.
    SYSPCC-011 FIX 1: reads are scoped by the Request the quotation belongs to,
    via the same get_accessible_requests_queryset used by RequestViewSet — a
    plain REQUESTER can no longer browse quotations for RQs outside their own.
    """

    serializer_class = QuotationSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['request', 'supplier', 'is_selected', 'currency']
    search_fields = ['quotation_number', 'supplier__business_name']

    def get_queryset(self):
        accessible_requests = get_accessible_requests_queryset(self.request.user)
        return (
            Quotation.objects.select_related('request', 'supplier', 'selected_by')
            .prefetch_related('items__request_item')
            .filter(request__in=accessible_requests)
        )

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated()]
        # Writes and the select action require logistics staff
        return [IsAuthenticated(), IsLogisticsStaff()]

    @extend_schema(tags=['quotations'], summary='Mark quotation as selected')
    @action(
        detail=True,
        methods=['post'],
        url_path='select',
        # FIX-16: Enforce logistics staff role on the select action
        permission_classes=[IsAuthenticated, IsLogisticsStaff],
    )
    def select(self, request, pk=None):
        """Mark this quotation as selected. Clears selection on other quotations for the same RQ."""
        quotation = self.get_object()

        # SYSPCC-007: lock every quotation for this RQ before touching is_selected so a
        # concurrent select() for the same RQ can't interleave with the clear-then-set
        # below and leave more than one quotation marked selected (or none).
        with transaction.atomic():
            sibling_quotations = list(
                Quotation.objects.select_for_update()
                .filter(request_id=quotation.request_id)
                .order_by('pk')
            )
            quotation = next(q for q in sibling_quotations if q.pk == quotation.pk)

            # Clear previously selected quotations for this request
            Quotation.objects.filter(request_id=quotation.request_id, is_selected=True).update(
                is_selected=False, selected_by=None, selected_at=None
            )

            quotation.is_selected = True
            quotation.selected_by = request.user
            quotation.selected_at = timezone.now()
            quotation.save(update_fields=['is_selected', 'selected_by', 'selected_at'])

        return Response(QuotationSerializer(quotation).data)


@extend_schema_view(
    list=extend_schema(tags=['purchase-orders'], summary='List purchase orders'),
    retrieve=extend_schema(tags=['purchase-orders'], summary='Get PO detail'),
    create=extend_schema(tags=['purchase-orders'], summary='Create purchase order'),
    update=extend_schema(tags=['purchase-orders'], summary='Update purchase order'),
)
class PurchaseOrderViewSet(viewsets.ModelViewSet):
    """
    FIX-08: Write operations require logistics staff.
    SYSPCC-011 FIX 1: reads are scoped by the Request the PO belongs to, same
    as QuotationViewSet — a plain REQUESTER can no longer browse POs for RQs
    outside their own.
    """

    serializer_class = PurchaseOrderSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['request', 'supplier', 'status', 'currency']
    search_fields = ['po_number', 'supplier__business_name']
    ordering_fields = ['created_at', 'status']
    ordering = ['-created_at']

    def get_queryset(self):
        accessible_requests = get_accessible_requests_queryset(self.request.user)
        return (
            PurchaseOrder.objects.select_related('request', 'quotation', 'supplier', 'generated_by')
            .prefetch_related('items')
            .filter(request__in=accessible_requests)
        )

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsLogisticsStaff()]

    def perform_create(self, serializer):
        # SYSPCC-007: generate the PO number and persist the row in a single
        # transaction so a rollback (e.g. serializer.save() failing validation
        # at the DB level) can't leave a "burned" number with no PurchaseOrder,
        # and so IntegrityError from a rare numbering collision is caught here
        # instead of surfacing as a 500.
        try:
            with transaction.atomic():
                po_number = PONumberGenerator.generate()
                serializer.save(
                    po_number=po_number,
                    generated_by=self.request.user,
                )
        except IntegrityError:
            logger.warning(
                'purchase_order.create.integrity_error',
                extra={'user_id': getattr(self.request.user, 'id', None)},
            )
            raise NumberingConflict('No se pudo generar la orden de compra, intente nuevamente.')
