"""
``ducta ai new`` drafts an intent (option A, 2026-11-20): the model writes the
intent, never code; Ducta checks it without a model.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from ducta.ai.intent.draft import (
    draft_intent,
    first_message,
    input_columns,
    next_step,
    spec_scope,
)
from ducta.ai.intent.spec import load_intent, project_problems

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai"))
from test_builder import FakeProvider  # noqa: E402

GOOD = """\
```yaml file=intents/store_totals.intent.yaml
intent: 1
want: >
  Paid amount per store. Cancelled orders do not count.
from: [raw_sales]
produces: gold.sales.store_totals
grain: [store_id]
columns:
  store_id: {type: string, not_null: true}
  amount:   {type: double, min: 0, tolerance: 0.01}
examples:
  - name: cancelled orders do not count
    given:
      raw_sales:
        - {order_id: a, store_id: s1, amount: 10.0, status: paid}
        - {order_id: b, store_id: s1, amount: 5.0, status: cancelled}
    expect:
      - {store_id: s1, amount: 10.0}
```
```yaml catalog
gold.sales.store_totals:
  description: Paid amount per store
```
"""

#: `price` is not a column of raw_sales.
WRONG_COLUMN = GOOD.replace("amount: 10.0, status: paid", "price: 10.0, status: paid")


def test_the_model_is_told_the_inputs_real_columns_and_the_names_taken(project: Path):
    assert input_columns(project, "raw_sales") == {
        "order_id": "string",
        "store_id": "string",
        "ts": "string",
        "amount": "double",
        "status": "string",
    }
    message = first_message(project, "paid amount per store")
    assert "- raw_sales (source data)" in message
    assert "columns: order_id string, store_id string" in message
    assert "daily_store_sales" in message.split("# Names already taken")[1]


def test_a_drafted_intent_writes_the_intent_and_its_new_output_only(project: Path):
    draft = draft_intent(project, "paid amount per store", FakeProvider(GOOD))
    assert draft.ok, draft.blocking
    assert draft.kind == "intent_spec" and draft.target == "store_totals"
    intent_text = draft.files["intents/store_totals.intent.yaml"]
    assert intent_text.startswith("# Drafted by `ducta ai new` from: paid amount per store")
    assert "check every row" in intent_text
    catalog_rel = next(r for r in draft.files if r.startswith("catalog/"))
    entry = yaml.safe_load(draft.files[catalog_rel])["gold.sales.store_totals"]
    assert entry == {"format": "parquet", "description": "Paid amount per store"}
    assert draft.new_datasets == ["gold.sales.store_totals"]
    assert "ducta compile store_totals" in next_step(draft)


def test_an_example_with_a_column_the_input_lacks_goes_back_to_the_model(project: Path):
    provider = FakeProvider(WRONG_COLUMN, GOOD)
    draft = draft_intent(project, "paid amount per store", provider)
    assert draft.ok and len(draft.attempts) == 2
    feedback = provider.calls[1][-1].content
    assert "price is not a column of raw_sales" in feedback


def test_a_taken_name_and_code_are_refused(project: Path):
    taken = GOOD.replace("store_totals.intent.yaml", "daily_store_sales.intent.yaml")
    with_code = GOOD + "```python file=pipelines/store_totals.py\ndef f():\n    pass\n```\n"
    draft = draft_intent(project, "x", FakeProvider(taken, with_code), max_attempts=2)
    assert not draft.ok
    messages = [m for a in draft.attempts for m in a.messages]
    assert any("'daily_store_sales' is taken" in m for m in messages)
    assert any("leave out pipelines/store_totals.py" in m for m in messages)


def test_the_catalog_block_gives_the_new_output_a_description_only(project: Path):
    located = GOOD.replace(
        "  description: Paid amount per store\n",
        "  description: Paid amount per store\n  path: /tmp/elsewhere\n",
    )
    draft = draft_intent(project, "x", FakeProvider(located), max_attempts=1)
    assert not draft.ok
    assert any("only `description`" in m for m in draft.attempts[0].messages)


def test_applied_it_is_an_intent_ready_to_compile(project: Path):
    from ducta.ai.apply import apply_draft

    draft = draft_intent(project, "paid amount per store", FakeProvider(GOOD))
    scope = spec_scope(project, draft)
    assert scope.editable == set(draft.files)
    apply_draft(project, draft)
    intent, problems, _ = load_intent(project, "store_totals")
    assert intent is not None, problems
    assert project_problems(project, intent) == []


def test_a_revision_keeps_the_kind_and_names_the_intent(project: Path):
    from ducta.ai.revise import revise

    draft = draft_intent(project, "paid amount per store", FakeProvider(GOOD))
    renamed = GOOD.replace("store_totals", "store_paid")
    revised = revise(project, draft, "call it store_paid", FakeProvider(renamed))
    assert revised.ok, revised.blocking
    assert revised.kind == "intent_spec" and revised.target == "store_paid"


def test_the_project_defaults_give_the_new_output_its_format(project: Path):
    config = project / "ducta.yaml"
    config.write_text(config.read_text() + 'defaults:\n  catalog:\n    "gold.*": {format: delta}\n')
    draft = draft_intent(project, "paid amount per store", FakeProvider(GOOD))
    catalog_rel = next(r for r in draft.files if r.startswith("catalog/"))
    entry = yaml.safe_load(draft.files[catalog_rel])["gold.sales.store_totals"]
    assert entry == {"description": "Paid amount per store"}  # delta, from the defaults
