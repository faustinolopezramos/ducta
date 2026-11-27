"""Canned model answers and eval reports shared by the eval and AI tests."""

from __future__ import annotations

from typing import List

from ducta.ai.config import AIConfig
from ducta.ai.errors import AIError
from ducta.ai.providers import Completion

GOOD_EXPLANATION = (
    "**What happened** transform failed.\n**Why** column amount_usd is missing.\n"
    "**What to do** use amount."
)


#: `ducta ai new` drafts an intent (ADR-0002): the model writes no code.
DAILY = """```yaml file=intents/gold_daily.intent.yaml
intent: 1
want: The total amount per order_date.
from: [silver.etl.clean_data]
produces: gold.etl.daily
grain: [order_date]
columns:
  order_date: {type: date, not_null: true}
  amount:     {type: double}
examples:
  - name: amounts of one day add up
    given:
      silver.etl.clean_data:
        - {order_id: 1, category: toys, amount: 2.0, order_date: 2025-01-02}
        - {order_id: 2, category: home, amount: 3.0, order_date: 2025-01-02}
    expect:
      - {order_date: 2025-01-02, amount: 5.0}
```

```yaml catalog
gold.etl.daily: {description: Amount per day}
```
"""


DAILY_REVISED = DAILY.replace(
    "  amount:     {type: double}\n",
    "  amount:     {type: double}\n  order_count: {type: bigint}\n",
).replace("amount: 5.0}", "amount: 5.0, order_count: 2}")


BLUEPRINT = """```yaml blueprint
name: category_revenue
goal: Amount per category
datasets:
  gold.etl.category_revenue:
    description: Amount per category
    columns: {category: string, amount: double}
pipelines:
  gold.categories:
    description: Amount per category
    owner: data-team
    nodes:
      category_revenue:
        inputs: {clean_data: silver.etl.clean_data}
        outputs: [gold.etl.category_revenue]
        logic: sum amount by category
```
One pipeline.
"""


class Canned:
    """Answers in order; each takes 100 tokens in and 10 out."""

    def __init__(self, *answers, model: str = "fake", provider: str = "ollama"):
        self.config = AIConfig(provider=provider, model=model, base_url="http://localhost:1/v1")
        self.answers = list(answers)

    def complete(self, system, messages):
        if not self.answers:
            raise AIError("no more answers")
        return Completion(
            self.answers.pop(0), "fake", False, {"input_tokens": 100, "output_tokens": 10}
        )

    def list_models(self):
        return ["fake"]


def _report(model: str, created_at: str, passed: List[bool]):
    from ducta.ai.evals import EvalReport, EvalResult

    return EvalReport(
        provider="ollama",
        model=model,
        created_at=created_at,
        results=[
            EvalResult(f"case-{i}", "new", ok, 1.0, attempts=1, passes=int(ok), prompt_version="p1")
            for i, ok in enumerate(passed)
        ],
    )
