"""A static preflight checks node functions from their syntax tree, with the same rules
as the one that imports them.

The static mode (what a platform runs on unreviewed code) used to skip the functions,
and ducta-server kept its own copy of the rules, which disagreed: it took ``spark`` as
injected and a parameter no input fills as a warning, so its editor said "fine" to a
node the run then refused.
"""

from __future__ import annotations

import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from ducta.core.preflight import validate_all_pipelines
from ducta.setting.project.context import load_project_context

EXAMPLE = (
    Path(__file__).resolve().parents[2] / "src/ducta/console/skills/ducta/assets/examples/sales"
)

CODE = textwrap.dedent(
    """
    def clean_orders(orders):
        return orders


    def daily_revenue(orders):
        return orders
    """
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "sales"
    shutil.copytree(EXAMPLE, root)
    monkeypatch.chdir(root)
    monkeypatch.syspath_prepend(str(root))
    for name in [m for m in sys.modules if m == "pipelines" or m.startswith("pipelines.")]:
        monkeypatch.delitem(sys.modules, name)
    return root


def _errors(root: Path, static: bool) -> list:
    for name in [m for m in sys.modules if m == "pipelines" or m.startswith("pipelines.")]:
        del sys.modules[name]
    _, ctx = load_project_context(root, "base", allow_python_config=False)
    reports = validate_all_pipelines(ctx, static=static, root=root)
    return sorted(e for r in reports.values() for e in r.errors if "function" in e or "input" in e)


def _write(root: Path, code: str) -> None:
    (root / "pipelines" / "sales.py").write_text(textwrap.dedent(code))


@pytest.mark.parametrize(
    "code, expected",
    [
        (CODE, None),
        # an inputs key that is no parameter
        (CODE.replace("def clean_orders(orders)", "def clean_orders(order)"), "is not a parameter"),
        # a parameter no input fills; `spark` is not injected into a node function
        (
            CODE.replace("def clean_orders(orders)", "def clean_orders(orders, spark)"),
            "needs 'spark'",
        ),
        # the function is not there
        (CODE.replace("def daily_revenue", "def daily_total"), "has no function 'daily_revenue'"),
    ],
)
def test_static_and_imported_agree(project, code, expected):
    _write(project, code)
    static = _errors(project, static=True)
    if expected is None:
        assert static == []
    else:
        assert any(expected in e for e in static), static
        assert _errors(project, static=False), "the imported preflight must refuse it too"


def test_a_function_bound_by_an_import_is_left_to_the_run(project):
    _write(
        project,
        CODE.replace("def daily_revenue(orders):\n    return orders\n", "")
        + "\nfrom os.path import join as daily_revenue\n",
    )
    assert not any("daily_revenue" in e for e in _errors(project, static=True))


def test_a_module_outside_the_project_is_not_read(project):
    pipeline = project / "pipelines" / "silver.sales.yaml"
    pipeline.write_text(pipeline.read_text().replace("pipelines.sales:daily_revenue", "json:dumps"))
    assert not any("daily_revenue" in e or "json" in e for e in _errors(project, static=True))
