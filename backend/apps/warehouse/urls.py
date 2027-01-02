"""
Warehouse app URL configuration — standalone inventory management.
"""
from django.urls import path, include
from rest_framework.routers import DefaultRouter

from apps.warehouse.views import InventoryViewSet, MovementViewSet, OneDriveViewSet, PendingRequestsViewSet
from apps.warehouse.views_imports import InventoryImportViewSet
from apps.warehouse.views_out_of_service import OutOfServiceViewSet
from apps.warehouse.views_personal import PersonalLookupViewSet
from apps.warehouse.views_rq import PendingRequestDeliveryViewSet
from apps.warehouse.views_tool_loans import ToolLoanViewSet
from apps.warehouse.views_transfers import WarehouseTransferViewSet
from apps.warehouse.views_warehouses import ScopeView, WarehouseViewSet

app_name = 'warehouse'

router = DefaultRouter()
router.register(r'warehouses', WarehouseViewSet, basename='warehouses')
router.register(r'transfers', WarehouseTransferViewSet, basename='transfers')
router.register(r'tool-loans', ToolLoanViewSet, basename='tool-loans')
router.register(r'out-of-service', OutOfServiceViewSet, basename='out-of-service')
router.register(r'inventory', InventoryViewSet, basename='inventory')
router.register(r'movements', MovementViewSet, basename='movements')
router.register(r'onedrive', OneDriveViewSet, basename='onedrive')
router.register(r'pending-requests', PendingRequestsViewSet, basename='pending-requests')
# SYSPCC-029: picking / deliver / reverse live under the same prefix (detail routes only).
router.register(r'pending-requests', PendingRequestDeliveryViewSet, basename='pending-requests-delivery')
router.register(r'personal-lookup', PersonalLookupViewSet, basename='personal-lookup')
router.register(r'imports', InventoryImportViewSet, basename='imports')

urlpatterns = [
    path('scope/', ScopeView.as_view(), name='scope'),
    path('', include(router.urls)),
]
