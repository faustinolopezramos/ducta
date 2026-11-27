"""Extensions answered as additions only, or as whole files.

AI review 2026-11-19: what a real-model evaluation showed.

* An answer's output limit can be set (``max_output_tokens``): an OpenAI-compatible
  server's own default (often 4096) cut every pipeline review off.
* An evaluation tells a run the model never answered (429, timeout) from one that
  fell short, and leaves the first out of the pass rate.
* Architect's questions are answered once in an evaluation; a revision's column is
  looked for in the code too.
* An extension's answer holds only what it adds; Ducta puts it into the files.
* A review's answer is read from whichever block holds it.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


from test_builder import FakeProvider  # noqa: E402
from test_extend_and_pipeline_review import (  # noqa: E402
    CATALOG,
    NEW_FUNCTION,
    NEW_NODE,
    SALES,
    _module,
    _pipeline,
)

from tests.ai.provider_limits_support import _home  # noqa: F401 — pytest fixtures, used by name

pytestmark = pytest.mark.usefixtures("_home")


@pytest.fixture
def sales(tmp_path):
    root = tmp_path / "sales"
    shutil.copytree(SALES, root)
    return root


def _additions(nodes: str = NEW_NODE, code: str = NEW_FUNCTION, extra: str = "") -> str:
    return (
        f"```yaml file=pipelines/silver.sales.yaml\nnodes:\n{nodes.rstrip()}\n```\n"
        f"```python file=pipelines/sales.py\n{extra}{code.strip()}\n```\n{CATALOG}\nAdds it."
    )


def test_an_additions_only_answer_is_put_into_the_files(sales):
    from ducta.ai.extend import extend

    before_pipeline, before_module = _pipeline(sales), _module(sales)
    answer = _additions(extra="from functools import reduce\n\n")
    draft = extend(sales, "silver.sales", "customers", FakeProvider(answer))
    assert draft.ok, draft.blocking
    pipeline = draft.files["pipelines/silver.sales.yaml"]
    module = draft.files["pipelines/sales.py"]
    assert pipeline.startswith(before_pipeline.rstrip("\n")) and "latest_customers:" in pipeline
    # Every original line is kept, the import goes with the imports, the function at the end.
    assert all(line in module.splitlines() for line in before_module.splitlines())
    assert module.rstrip().endswith('return orders.dropDuplicates(["order_id"])')
    import_at = module.index("from functools import reduce")
    assert import_at < module.index("def ")
    assert [
        ln
        for ln in draft.diff(sales).splitlines()
        if ln.startswith("-") and not ln.startswith("---")
    ] == []


def test_a_whole_file_answer_is_still_taken(sales):
    from ducta.ai.extend import extend

    whole = (
        f"```yaml file=pipelines/silver.sales.yaml\n{_pipeline(sales).rstrip()}\n{NEW_NODE}```\n"
        f"```python file=pipelines/sales.py\n{_module(sales).rstrip()}{NEW_FUNCTION}```\n{CATALOG}"
    )
    draft = extend(sales, "silver.sales", "customers", FakeProvider(whole))
    assert draft.ok, draft.blocking


def test_an_existing_node_changed_in_an_additions_answer_is_refused(sales):
    from ducta.ai.extend import extend

    changed = NEW_NODE + "  clean_orders:\n    run: pipelines.sales:clean_orders\n"
    good = _additions()
    draft = extend(sales, "silver.sales", "customers", FakeProvider(_additions(changed), good))
    assert draft.ok
    assert any("node clean_orders changed" in r for r in draft.attempts[0].rejected)


def test_a_redefined_function_in_an_additions_answer_is_refused(sales):
    from ducta.ai.extend import extend

    redefined = NEW_FUNCTION + "\n\ndef clean_orders(orders, **kwargs):\n    return orders\n"
    draft = extend(
        sales, "silver.sales", "customers", FakeProvider(_additions(code=redefined), _additions())
    )
    assert draft.ok
    assert any("clean_orders already exists" in r for r in draft.attempts[0].rejected)


def test_the_extend_prompt_asks_for_additions_only():
    from ducta.ai.extend import AGAIN_EXTEND, EXTEND_PROMPT

    assert "ONLY what you add" in EXTEND_PROMPT and "COMPLETE pipeline file" not in EXTEND_PROMPT
    assert "ONLY the new nodes" in AGAIN_EXTEND
