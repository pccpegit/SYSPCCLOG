"""
SYSPCC-043 guard: the Central pool is defined ONLY in ``warehouse/services/scope.py``.

A query that filters it by hand elsewhere stops seeing stock (or stops discounting it in an RQ
delivery) without any error. This test reads the source of every app and fails on:

* a filter on ``warehouse_type`` with a CENTRAL value (keyword or ``**{...}`` dict key);
* a filter on ``warehouse_type`` together with ``project__isnull`` / ``department__isnull``;
* a filter on the warehouse of a row by ``kind`` / ``code`` = CENTRAL.
"""
import ast
from pathlib import Path

import pytest

APPS_DIR = Path(__file__).resolve().parents[2]
ALLOWED = {APPS_DIR / 'warehouse' / 'services' / 'scope.py'}
QUERY_METHODS = {'filter', 'exclude', 'get', 'Q', 'get_or_create', 'update_or_create'}


def _keywords(call):
    """(name, value node) of the keywords of a call, including literal ``**{...}`` dicts."""
    for keyword in call.keywords:
        if keyword.arg is not None:
            yield keyword.arg, keyword.value
        elif isinstance(keyword.value, ast.Dict):
            for key, value in zip(keyword.value.keys, keyword.value.values):
                if key is not None:
                    yield ast.unparse(key).strip('f\'"'), value


def _field(key: str) -> str:
    """The keyword without a value lookup: ``warehouse_type__in`` is still a filter on the type."""
    name = key.split('}')[-1]
    for lookup in ('__in', '__exact', '__iexact'):
        name = name.removesuffix(lookup)
    return name


def violations(source: str) -> list:
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, 'attr', getattr(node.func, 'id', None))
        if name not in QUERY_METHODS:
            continue
        keywords = list(_keywords(node))
        by_type = [value for key, value in keywords if _field(key).endswith('warehouse_type')]
        central = any('CENTRAL' in ast.unparse(value) for value in by_type)
        pool_shape = by_type and any(
            key.endswith(('project__isnull', 'department__isnull')) for key, _ in keywords
        )
        by_warehouse = any(
            'warehouse' in key and key.endswith(('__kind', '__code')) and 'CENTRAL' in ast.unparse(value)
            for key, value in keywords
        )
        if central or pool_shape or by_warehouse:
            found.append(node.lineno)
    return found


def _sources():
    for path in APPS_DIR.rglob('*.py'):
        parts = path.relative_to(APPS_DIR).parts
        if 'migrations' not in parts and 'tests' not in parts and path not in ALLOWED:
            yield path


def test_no_module_filters_the_central_pool_by_hand():
    offenders = [
        f'{path.relative_to(APPS_DIR)}:{line}'
        for path in _sources()
        for line in violations(path.read_text(encoding='utf-8'))
    ]
    assert not offenders, (
        'Use apps.warehouse.services.scope.central_pool_q() instead of filtering the pool by hand: '
        + ', '.join(offenders)
    )


@pytest.mark.parametrize('snippet', [
    "S.objects.filter(warehouse_type='CENTRAL')",
    "S.objects.filter(inventory=i, warehouse_type=WarehouseOriginChoices.CENTRAL)",
    "Q(**{f'{prefix}warehouse_type': WarehouseOriginChoices.CENTRAL})",
    "S.objects.filter(warehouse_type=code, project__isnull=True)",
    "Q(warehouse__kind='CENTRAL')",
    "S.objects.filter(warehouse_type__in=['CENTRAL', 'SITE'])",
    "S.objects.filter(stocks__warehouse_type__exact='CENTRAL')",
])
def test_the_guard_detects_a_hand_written_filter(snippet):
    assert violations(snippet)


def test_the_guard_accepts_the_selector_and_plain_writes():
    assert not violations("S.objects.filter(central_pool_q(), inventory=i)")
    assert not violations("register_exit_batch(warehouse='CENTRAL')")
    assert not violations("S.objects.filter(warehouse_type=warehouse)")
