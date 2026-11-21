"""AI review 2026-11-19: what a real-model evaluation showed.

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

import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from ducta.ai.config import AIConfig, AIConfigError, build_config, load_config, update_config
from ducta.ai.errors import AIError, AIProviderError
from ducta.ai.providers import (
    AnthropicProvider,
    ChatMessage,
    Completion,
    OllamaProvider,
    OpenAICompatibleProvider,
)

sys.path.insert(0, str(Path(__file__).parent))
from test_builder import FakeProvider  # noqa: E402
from test_evals_2026_10_24 import BLUEPRINT, DAILY, DAILY_REVISED, Canned  # noqa: E402
from test_extend_and_pipeline_review import (  # noqa: E402
    CATALOG,
    NEW_FUNCTION,
    NEW_NODE,
    SALES,
    _module,
    _pipeline,
)

pytestmark = pytest.mark.usefixtures("_home")


@pytest.fixture
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCTA_HOME", str(tmp_path / "home"))


OK = {"model": "m", "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}


def _openai(handler, **config: Any) -> OpenAICompatibleProvider:
    cfg = build_config("openai_compatible", base_url="https://api.example.com/v1", model="m")
    for k, v in config.items():
        setattr(cfg, k, v)
    client = httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler))
    return OpenAICompatibleProvider(cfg, client=client)


# ── 1a. the output limit ────────────────────────────────────────────────────


def test_max_output_tokens_is_read_validated_and_kept(tmp_path):
    path = tmp_path / "ai.toml"
    path.write_text('provider = "ollama"\nmodel = "m"\nmax_output_tokens = 8192\n')
    assert load_config(path, env={}).max_output_tokens == 8192
    assert update_config("ollama", {"max_output_tokens": 2048}, path).max_output_tokens == 2048
    with pytest.raises(AIConfigError, match="max_output_tokens"):
        update_config("ollama", {"max_output_tokens": 10}, path)
    # Not set: nothing is written, and the server's default applies.
    assert "max_output_tokens" not in build_config("ollama").to_toml_dict()


def test_openai_compatible_sends_the_limit_only_when_set():
    bodies: List[Dict[str, Any]] = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=OK)

    _openai(handler).complete("s", [ChatMessage("user", "q")])
    _openai(handler, max_output_tokens=16000).complete("s", [ChatMessage("user", "q")])
    assert "max_tokens" not in bodies[0]
    assert bodies[1]["max_tokens"] == 16000


def test_a_server_that_wants_max_completion_tokens_gets_it_and_it_is_remembered():
    bodies: List[Dict[str, Any]] = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "max_tokens" in body:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Unsupported parameter: 'max_tokens'. "
                        "Use 'max_completion_tokens' instead."
                    }
                },
            )
        return httpx.Response(200, json=OK)

    provider = _openai(handler, max_output_tokens=4000)
    assert provider.complete("s", [ChatMessage("user", "q")]).text == "hi"
    provider.complete("s", [ChatMessage("user", "again")])
    assert bodies[1]["max_completion_tokens"] == 4000 and "max_tokens" not in bodies[1]
    # Learnt once: the second request goes straight with the new name.
    assert len(bodies) == 3 and "max_tokens" not in bodies[2]


def test_ollama_sends_the_limit_as_num_predict():
    bodies: List[Dict[str, Any]] = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "m", "message": {"content": "hi"}})

    cfg = build_config("ollama", model="m")
    cfg.max_output_tokens = 3000
    client = httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler))
    OllamaProvider(cfg, client=client).complete("s", [ChatMessage("user", "q")])
    assert bodies[0]["options"]["num_predict"] == 3000


def test_anthropic_takes_the_limit_over_its_own():
    sent: Dict[str, Any] = {}

    class Stream:
        def __init__(self, **kwargs):
            sent.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_final_message(self):
            from types import SimpleNamespace

            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="hi")],
                stop_reason="end_turn",
                model="claude-x",
                usage=None,
            )

    from types import SimpleNamespace

    client = SimpleNamespace(
        messages=SimpleNamespace(stream=Stream),
        beta=SimpleNamespace(messages=SimpleNamespace(stream=Stream)),
    )
    cfg = build_config("anthropic", model="claude-x")
    cfg.max_output_tokens = 9000
    pytest.importorskip("anthropic")
    AnthropicProvider(cfg, client=client).complete("s", [ChatMessage("user", "q")])
    assert sent["max_tokens"] == 9000


def test_a_cut_off_review_says_which_setting_to_raise(tmp_path):
    from ducta.ai.evals import make_template
    from ducta.ai.pipeline_review import review_pipeline

    class Truncated(Canned):
        def complete(self, system, messages):
            return Completion("```yaml review\nfindings:\n  - node: ex", "fake", True, {})

    root = make_template(tmp_path)
    review = review_pipeline(root, "etl", Truncated())
    assert "max_output_tokens" in review.notes


# ── 1b. an unanswered run is not a failed one ───────────────────────────────


class Unreachable(Canned):
    def complete(self, system, messages):
        raise AIProviderError(
            "https://api.groq.com is limiting requests (HTTP 429): Rate limit reached in "
            "organization `org_01j7rqefn7eagbtatx54dh1h42`"
        )


def test_provider_failures_are_provider_errors():
    def handler(request):
        return httpx.Response(429, json={"error": "slow down"})

    with pytest.raises(AIProviderError):
        _openai(handler).complete("s", [ChatMessage("user", "q")])
    # Still an AIError: callers that catch those are unchanged.
    assert issubclass(AIProviderError, AIError)


def test_an_unanswered_case_is_an_error_and_stays_out_of_the_pass_rate(tmp_path):
    from ducta.ai.evals import EvalReport, make_template, run_case, select

    root = make_template(tmp_path)
    unanswered = run_case(root, select(["explain-keyerror"])[0], Unreachable())
    assert unanswered.status == "error" and unanswered.errors == 1 and not unanswered.passed
    # The account id a provider puts in its message is not kept.
    assert "org_01j7" not in unanswered.misses[0] and "org_…" in unanswered.misses[0]

    shutil.rmtree(root)
    root = make_template(tmp_path)
    passed = run_case(root, select(["new-gold-daily"])[0], Canned(DAILY))
    report = EvalReport("ollama", "fake", "2026-11-19T00:00:00+00:00", [passed, unanswered])
    summary = report.summary()
    assert summary["errors"] == ["explain-keyerror"]
    assert summary["measured"] == 1 and summary["pass_rate"] == 1.0
    assert report.to_dict()["results"][1]["status"] == "error"


def test_merged_runs_keep_the_errors_and_a_failure_wins():
    from ducta.ai.evals import EvalResult, _merge

    ok = EvalResult("c", "new", True, 1.0, passes=1)
    error = EvalResult("c", "new", False, 1.0, errors=1)
    failed = EvalResult("c", "new", False, 1.0)
    assert _merge([ok, error]).status == "error" and not _merge([ok, error]).flaky
    assert _merge([ok, error, failed]).status == "failed"
    assert _merge([ok, ok]).status == "passed"


def test_compare_calls_an_unanswered_side_inconclusive():
    from ducta.ai.evals import EvalReport, EvalResult, compare

    a = EvalReport("p", "m", "1", [EvalResult("c", "new", False, 1.0, errors=1)])
    b = EvalReport("p", "m", "2", [EvalResult("c", "new", True, 1.0, passes=1)])
    (case,) = compare(a, b)["cases"]
    assert case["change"] == "inconclusive" and case["a"] == "0/1 (1 unanswered)"


def test_a_report_from_before_errors_were_counted_still_loads():
    from ducta.ai.evals import EvalReport

    old = {
        "provider": "openai_compatible",
        "model": "m",
        "created_at": "2026-10-25T01:38:46+00:00",
        "results": [
            {"case": "x", "kind": "new", "passed": False, "seconds": 1.0, "runs": 3, "passes": 2}
        ],
    }
    report = EvalReport.from_dict(old)
    assert report.results[0].errors == 0 and report.results[0].status == "failed"
    assert report.summary()["measured"] == 1


# ── 1c. cases that scored the wrong thing ───────────────────────────────────

QUESTIONS = "```yaml questions\nquestions:\n  - What should the new dataset be called?\n```"


def test_architect_questions_are_answered_once(tmp_path):
    from ducta.ai.evals import make_template, run_case, select

    root = make_template(tmp_path)
    result = run_case(root, select(["architect-plan"])[0], Canned(QUESTIONS, BLUEPRINT))
    assert result.passed, result.misses


def test_architect_asking_again_fails(tmp_path):
    from ducta.ai.evals import make_template, run_case, select

    root = make_template(tmp_path)
    result = run_case(root, select(["architect-plan"])[0], Canned(QUESTIONS, QUESTIONS))
    assert result.status == "failed"
    assert result.misses == ["asked questions again after they were answered"]


def test_a_revision_column_in_the_intent_counts(tmp_path):
    # `ai new` drafts an intent: the column a revision adds is in it, not in code.
    from ducta.ai.evals import make_template, run_case, select

    root = make_template(tmp_path)
    result = run_case(root, select(["revise-draft"])[0], Canned(DAILY, DAILY_REVISED))
    assert result.passed, result.misses


# ── 1d. an extension's answer holds only what it adds ───────────────────────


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


# ── 1e. a review is read from whichever block holds it ──────────────────────


def test_the_review_block_wins_over_a_quoted_one():
    from ducta.ai.review import answer_mapping

    quoted = "```yaml\nextract:\n  run: pipelines.etl:extract\n```\n"
    review = "```yaml review\nfindings: []\nideas: [a node]\n```"
    assert answer_mapping(quoted + review) == {"findings": [], "ideas": ["a node"]}


def test_a_json_review_block_is_read():
    from ducta.ai.review import answer_mapping

    assert answer_mapping('```json\n{"findings": [], "ideas": []}\n```') == {
        "findings": [],
        "ideas": [],
    }


def test_an_unfenced_review_is_read_but_prose_is_not():
    from ducta.ai.review import answer_mapping

    assert answer_mapping("findings:\n  - title: x\n") == {"findings": [{"title": "x"}]}
    assert answer_mapping("Summary: the pipeline looks fine.") == {}
    # A lone mapping block without the keys is still taken, as before.
    assert answer_mapping("```yaml\nnotes: fine\n```") == {"notes": "fine"}


# The shape qwen2.5-coder:7b answered with (2026-11-19): numbered code lines pasted
# under `code:` and a value with ": " in it — the whole block failed to parse.
BROKEN_REVIEW = """```yaml review
findings:
  - node: extract
    severity: high
    area: code
    title: Missing error handling
    line: 46
    code: raise ValueError("No data provided from source")
    detail: The function does not handle an empty source.
    suggestion: Check for it first.

  - node: transform
    severity: high
    area: code
    title: Potential performance issue
    line: 90
    code: cleaned = (
 91              cleaned.filter(f"{VALUE_COLUMN} IS NULL OR {VALUE_COLUMN} >= 0")
 92              if hasattr(cleaned, "filter")
 93          )
    detail: The function filters twice.
    suggestion: Filter once.

  - node: load
    severity: low
    area: code
    title: Branches
    line: 140
    code: if hasattr(clean_data, "rdd"):  # Spark
 141          from pyspark.sql import functions as F
 142
    detail: Two code paths: it's harder to test.
    suggestion: Keep one.

ideas:
  - Add a node to validate the schema of the input data.
```"""


def test_a_review_with_pasted_numbered_code_is_still_read():
    import yaml

    from ducta.ai.review import answer_mapping

    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(BROKEN_REVIEW.split("\n", 1)[1].rsplit("```", 1)[0])
    data = answer_mapping(BROKEN_REVIEW)
    assert [f["line"] for f in data["findings"]] == [46, 90, 140]
    assert data["findings"][2]["code"] == 'if hasattr(clean_data, "rdd"):  # Spark'
    assert data["findings"][2]["detail"] == "Two code paths: it's harder to test."
    assert data["ideas"] == ["Add a node to validate the schema of the input data."]


def test_one_unreadable_finding_does_not_lose_the_others():
    from ducta.ai.review import answer_mapping

    broken = (
        "```yaml review\nfindings:\n  - node: a\n    title: ok\n"
        "  - node: b\n    title: [unclosed\n  - node: c\n    title: ok too\n```"
    )
    assert [f["node"] for f in answer_mapping(broken)["findings"]] == ["a", "c"]
