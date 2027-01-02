"""
SYSPCC-051 guard: "how much can leave a warehouse?" is answered by the AVAILABLE stock
(``services/availability.py``), never by ``InventoryStock.quantity``.

``quantity`` is what belongs to the warehouse, including what is lent or broken. Code that decides
with it offers units that are not on the shelf and then fails on the check constraint. This test
reads the source of every app and reports each read of the existences:

* ``'stocks__quantity'`` anywhere, also as a ``stocks__quantity__...=`` filter;
* ``.quantity`` read from something that is a stock row by its name (``stock``, ``row``, ``s``...);
* in a function that works with stock rows, ``'quantity'`` given to ``Sum`` / ``F`` / ``values`` /
  ``values_list``, or a ``quantity__...=`` filter.

It is a heuristic on names, not a proof. It does NOT see a row kept in a variable with another name
(``balance``, ``entry``...), ``getattr(row, 'quantity')``, a query on a queryset received as a
parameter (``qs.filter(quantity__gte=n)``), ``order_by('-quantity')``, a related manager other than
``.stocks`` or ``.values()[...]['quantity']``. The behaviour tests of each path cover those.

Every legitimate use is listed in ``ALLOWED`` with its reason and how many reads it has, so a new
read inside an allowed function fails too. If you get here: use ``available_quantity`` /
``available_sum``; only if you really need the existences, add the line and say why.
"""
import ast
import re
from collections import Counter
from pathlib import Path

import pytest

APPS_DIR = Path(__file__).resolve().parents[2]
DEFINITION = APPS_DIR / 'warehouse' / 'services' / 'availability.py'

# (file, function): (number of reads, why the existences are the right figure there)
ALLOWED = {
    # Read-only diagnostics of SYSPCC-026 on how the rows were written; frozen on purpose.
    ('rq/services/stock_diagnostics.py', '_stock_lookup'): (2, 'historical diagnostic report'),
    ('rq/services/stock_diagnostics.py', 'central_scoped_stock'): (2, 'historical diagnostic report'),
    # ``total_stock`` / ``scope_stock`` of the API are the existences (compatibility contract).
    ('warehouse/serializers.py', 'InventoryListSerializer.get_total_stock'): (1, 'existences by contract'),
    ('warehouse/serializers.py', 'InventoryListSerializer.get_scope_stock'): (1, 'existences by contract'),
    ('warehouse/views.py', 'InventoryViewSet.export_excel'): (1, '"Stock total" column: existences'),
    ('warehouse/views.py', 'InventoryViewSet.summary'): (1, '"units in stock" KPI: existences'),
    # Accounting: movements must add up to what belongs to the warehouse, lent or not.
    ('warehouse/services/kardex.py', 'annotate_movement_summary'): (1, 'current_stock of the kardex'),
    ('warehouse/services/imports/planner.py', '_Planner._project_stock'): (
        1, 'projects the existences; what is held is then subtracted from the projection',
    ),
    ('warehouse/services/imports/applier.py', '_Writer.apply_stock'): (
        1, 'new existences = existences + net change; compared with what is held',
    ),
    ('warehouse/services/imports/applier.py', '_verify_stock'): (1, 'reconciliation with the book'),
    # SYSPCC-051: an item with serial is one unit in total, lent or broken included.
    ('warehouse/services/serial_numbers.py', 'units_of'): (1, 'single-unit rule counts existences'),
    ('warehouse/admin.py', 'InventoryStockAdminForm.clean'): (1, 'same rule on the admin stock page'),
    # The detail of INSUFFICIENT_AVAILABLE_STOCK reports the existences next to the available.
    ('warehouse/services/tool_loans.py', 'InsufficientAvailableStock.__init__'): (
        1, 'reported in the error; the decision uses available_quantity',
    ),
    # Writes and limits of the column itself.
    ('warehouse/services/movements.py', 'register_entry_batch'): (3, 'DECIMAL(12, 3) overflow of an entry'),
    ('warehouse/services/movements.py', 'register_exit_batch'): (1, 'F() decrement, after checking available'),
    ('warehouse/services/movements.py', 'register_adjustment'): (
        4, 'new existences, overflow, message and F() write; the decision uses available_quantity',
    ),
    ('warehouse/services/scope.py', '_adopt'): (2, 'merges rows: every column is added up'),
    # "Does the warehouse hold anything?": a lent unit still belongs to it (no deactivation).
    ('warehouse/services/warehouses.py', '_with_stock'): (1, 'deactivation requires zero existences'),
    ('warehouse/services/warehouses.py', 'items_with_stock'): (1, 'items that belong to the warehouse'),
    ('warehouse/services/legacy_assignment.py', 'assign_legacy_site_warehouse'): (
        3, 'moves rows between warehouses; existences',
    ),
}

_ROW_NAME = re.compile(r'stock|locked|survivor|orphan|^row$|^r$|^s$', re.IGNORECASE)
_STOCK_MARKERS = {
    'InventoryStock', 'get_or_create_stock', '_get_or_create_stock', 'lock_stock_rows',
    'stock_rows_q', 'central_pool_q',
}
_QUERY_CALLS = {'Sum', 'F', 'values', 'values_list'}


def _works_with_stock(node) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id in _STOCK_MARKERS:
            return True
        if isinstance(child, ast.Attribute) and child.attr == 'stocks':
            return True
    return False


def _scopes(tree):
    """``(name, node)`` of every top-level function and method, and the rest of the module."""
    loose = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f'{node.name}.{item.name}', item
                else:
                    loose.append(item)
        else:
            loose.append(node)
    yield '<module>', ast.Module(body=loose, type_ignores=[])


def _reads_in(scope) -> int:
    touches_stock = _works_with_stock(scope)
    found = set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.startswith('stocks__quantity'):
                found.add(node)
        elif isinstance(node, ast.Attribute):
            if node.attr == 'quantity' and isinstance(node.ctx, ast.Load):
                if _ROW_NAME.search(ast.unparse(node.value)):
                    found.add(node)
        elif isinstance(node, ast.Call) and touches_stock:
            name = getattr(node.func, 'attr', getattr(node.func, 'id', None))
            if name in _QUERY_CALLS:
                found.update(
                    arg for arg in node.args
                    if isinstance(arg, ast.Constant) and arg.value == 'quantity'
                )
            found.update(kw for kw in node.keywords if kw.arg and kw.arg.startswith('quantity__'))
        elif isinstance(node, ast.keyword) and node.arg and node.arg.startswith('stocks__quantity'):
            found.add(node)        # ``filter(stocks__quantity__gt=0)``: how the filters were written
    return len(found)


def reads(source: str) -> Counter:
    """``{function: number of reads of the existences}``."""
    result = Counter()
    for name, node in _scopes(ast.parse(source)):
        count = _reads_in(node)
        if count:
            result[name] += count
    return result


def _sources():
    for path in APPS_DIR.rglob('*.py'):
        parts = path.relative_to(APPS_DIR).parts
        if 'migrations' not in parts and 'tests' not in parts and path != DEFINITION:
            yield path


def _found() -> dict:
    return {
        (path.relative_to(APPS_DIR).as_posix(), name): count
        for path in _sources()
        for name, count in reads(path.read_text(encoding='utf-8')).items()
    }


def test_no_new_decision_reads_the_existences():
    offenders = {
        key: count for key, count in _found().items() if count > ALLOWED.get(key, (0, ''))[0]
    }
    assert not offenders, (
        'These read InventoryStock.quantity. To decide what can be taken use '
        'available_quantity / available_sum (services/availability.py): '
        + ', '.join(f'{path}::{name} ({count})' for (path, name), count in sorted(offenders.items()))
    )


def test_the_allow_list_has_no_stale_entries():
    found = _found()
    stale = [key for key, (count, _why) in ALLOWED.items() if found.get(key, 0) != count]
    assert not stale, f'Update or remove these entries of ALLOWED: {stale}'


@pytest.mark.parametrize('snippet', [
    "def f(stock, n):\n    return stock.quantity < n",
    "def f(stocks, pk):\n    return stocks[pk].quantity",
    "def f(item):\n    return sum(s.quantity for s in item.stocks.all())",
    "def f(qs):\n    return qs.annotate(t=Sum('stocks__quantity', filter=q))",
    "def f(ids):\n    return InventoryStock.objects.filter(inventory_id__in=ids).values('i').annotate(t=Sum('quantity'))",
    "def f(ids):\n    rows = InventoryStock.objects.filter(central_pool_q())\n    return rows.values_list('inventory_id', 'quantity')",
    "def f():\n    return InventoryStock.objects.filter(quantity__gt=0)",
    "class A:\n    def f(self, site_stock):\n        return site_stock.quantity > 0",
    "def f(qs):\n    return qs.filter(stocks__quantity__gt=0)",
])
def test_the_guard_detects_a_read_of_the_existences(snippet):
    assert reads(snippet)


def test_the_guard_accepts_the_available_stock_and_other_quantities():
    assert not reads("def f(stock, n):\n    return stock.available_quantity < n")
    assert not reads("def f(stock, q):\n    stock.quantity = q")
    assert not reads("def f(item, movement):\n    return item.quantity - movement.quantity")
    assert not reads("def f(qs):\n    return qs.annotate(t=Sum('quantity'))")     # not stock rows
