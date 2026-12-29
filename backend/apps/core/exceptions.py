"""
Custom exception handler and exception classes for SYSPCCLOG.
"""

from rest_framework.views import exception_handler
from rest_framework.response import Response
from rest_framework import status
from rest_framework.exceptions import APIException


def custom_exception_handler(exc, context):
    """
    Custom exception handler that returns consistent error responses.
    Format: { "error": "...", "detail": "...", "code": "..." }
    """
    response = exception_handler(exc, context)

    if response is not None:
        error_data = {
            'error': True,
            'status_code': response.status_code,
        }

        if isinstance(response.data, dict):
            if 'detail' in response.data:
                error_data['detail'] = str(response.data['detail'])
                error_data['code'] = getattr(response.data.get('detail', ''), 'code', 'error')
            else:
                error_data['detail'] = response.data
        elif isinstance(response.data, list):
            error_data['detail'] = response.data
        else:
            error_data['detail'] = str(response.data)

        response.data = error_data

    return response


class ResourceInUseError(APIException):
    """A record cannot be deleted because other records protect it (HTTP 409)."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = 'No se puede eliminar porque tiene registros asociados.'
    default_code = 'RESOURCE_IN_USE'


class WorkflowError(Exception):
    """Raised when a workflow transition is invalid."""

    def __init__(self, message: str, current_status: str = None, attempted_action: str = None):
        self.message = message
        self.current_status = current_status
        self.attempted_action = attempted_action
        super().__init__(message)


class BudgetValidationError(Exception):
    """Raised when budget validation fails."""

    def __init__(self, message: str, required_amount: float = None, available_amount: float = None):
        self.message = message
        self.required_amount = required_amount
        self.available_amount = available_amount
        super().__init__(message)


class PermissionDeniedForAction(Exception):
    """Raised when a user lacks the role required for an action."""

    def __init__(self, message: str, required_role: str = None, user_roles: list = None):
        self.message = message
        self.required_role = required_role
        self.user_roles = user_roles or []
        super().__init__(message)


class RequestItemConflict(Exception):
    """
    Raised (SYSPCC-026) when the items of a request cannot be edited: the RQ is
    terminal, it is in a state outside the editable window (before validation or
    from the dispatch on), an item already has warehouse dispatches, or an item
    already has warehouse receipts and the edit would change its catalog link. The
    view maps it to HTTP 409.

    `code` is a stable machine-readable reason for the frontend;
    `item_ids` lists the offending RequestItem ids when applicable.
    """

    REQUEST_TERMINAL = 'REQUEST_TERMINAL'
    REQUEST_STATE_NOT_EDITABLE = 'REQUEST_STATE_NOT_EDITABLE'
    ITEMS_ALREADY_DISPATCHED = 'ITEMS_ALREADY_DISPATCHED'
    ITEMS_ALREADY_RECEIVED = 'ITEMS_ALREADY_RECEIVED'

    def __init__(self, message: str, code: str = None, item_ids: list = None):
        self.message = message
        self.code = code
        self.item_ids = item_ids or []
        super().__init__(message)
