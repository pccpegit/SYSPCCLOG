"""Helpers of the SYSPCC-047 QA suites (``test_qa6_*``). All names are invented."""
import io

import openpyxl
from pypdf import PdfReader

from apps.core.enums import RoleChoices
from apps.core.models import UserRole

from .conftest import client_for, make_user
from .transfer_world import BASE, URL, build_world, load, payload, reception

__all__ = [
    'BASE', 'URL', 'client_for', 'load', 'payload', 'reception', 'qa_world', 'create', 'act',
    'sheet_dicts', 'pdf_text', 'MODULE_ACTORS', 'REACH', 'LOGISTICS',
]

# Independent oracle: which warehouses each actor reaches (and operates, all being active).
EVERY = frozenset({'central', 'a', 'b', 'legacy', 'office'})
REACH = {
    'chief': EVERY,
    'supervisor': EVERY,
    'coordinator': EVERY,
    'central_keeper': frozenset({'central'}),
    'keeper_a': frozenset({'a'}),
    'keeper_b': frozenset({'b'}),
    'keeper_ab': frozenset({'a', 'b'}),
    'keeper_none': frozenset(),
}
LOGISTICS = frozenset({'chief', 'supervisor', 'coordinator'})
MODULE_ACTORS = tuple(REACH)


def qa_world():
    """``transfer_world`` plus a keeper of two sites, one without project and a bare superuser."""
    world = build_world()
    world.keeper_ab = make_user('t_keeper_ab', RoleChoices.SITE_WAREHOUSE, world.project_a)
    UserRole.objects.create(
        user=world.keeper_ab, role=RoleChoices.SITE_WAREHOUSE, project=world.project_b,
    )
    world.keeper_none = make_user('t_keeper_none', RoleChoices.SITE_WAREHOUSE)
    world.root = type(world.chief).objects.create_superuser(
        username='t_root', email='t_root@test.com', password='TestPass2026!',
    )
    return world


def create(world, user, origin, destination, *lines, **extra):
    return client_for(user).post(URL, payload(origin, destination, *lines, **extra), format='json')


def act(user, transfer_id, action, body):
    return client_for(user).post(f'{URL}{transfer_id}/{action}/', body, format='json')


def sheet_dicts(response, sheet=None) -> list:
    assert response.status_code == 200, response.content[:300]
    book = openpyxl.load_workbook(io.BytesIO(response.content))
    rows = list((book[sheet] if sheet else book.active).iter_rows(values_only=True))
    return [dict(zip(rows[0], row)) for row in rows[1:]]


def pdf_text(response) -> str:
    assert response.status_code == 200, response.content[:300]
    assert response['Content-Type'] == 'application/pdf'
    return '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)
