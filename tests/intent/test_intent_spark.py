"""Proving code against an intent on real Spark, and compiling with a scripted model."""

from __future__ import annotations

from pathlib import Path
from typing import List

import pytest

from ducta.ai.intent.verify import run_verify, verify_project

from .conftest import GOOD_CODE, WRONG_DAY_CODE, make_project, write_code

pytestmark = pytest.mark.spark


def test_good_code_is_proved_on_the_examples_and_on_the_real_sample(project: Path):
    # In a child process, as a draft and the server prove code: a JVM an earlier
    # test started keeps its own working directory, so relative data paths would
    # resolve elsewhere in this process.
    write_code(project, GOOD_CODE)
    result = run_verify(project, "daily_store_sales")
    assert result.static_errors == [] and result.type_problems == []
    assert [e.ok for e in result.examples] == [True, True]
    assert result.sample_status == "checked", result.sample_reason
    assert result.sample_rows_in == {"raw_sales": 4, "raw_returns": 1}
    assert result.sample_rows_out == 2
    assert {r.check for r in result.rules} >= {"duplicates", "null_rate", "range_net_amount"}
    assert result.runtime_only == ["freshness"]
    assert result.observed_schemas["raw_sales"]["ts"] == "timestamp"
    assert result.ok


def test_a_wrong_example_shows_the_rows_expected_and_got(project: Path, monkeypatch):
    monkeypatch.chdir(project)
    write_code(project, WRONG_DAY_CODE)
    result = verify_project(project, "daily_store_sales")
    failed = [e for e in result.examples if not e.ok]
    assert [e.name for e in failed] == ["a return subtracts from its sale day"]
    assert failed[0].missing == [
        {"store_id": "s1", "sale_date": "2026-11-18", "net_amount": 80.0, "orders": 1}
    ]
    assert {r["sale_date"] for r in failed[0].unexpected} == {"2026-11-18", "2026-11-19"}
    assert not result.ok


def test_a_wrong_type_is_a_problem(project: Path, monkeypatch):
    monkeypatch.chdir(project)
    write_code(project, GOOD_CODE.replace('.cast("decimal(12,2)")', ""))
    result = verify_project(project, "daily_store_sales")
    assert any(
        "net_amount is double, the intent says decimal(12,2)" in p for p in result.type_problems
    )
    assert not result.ok


def test_without_local_data_the_rules_are_skipped_not_failed(tmp_path: Path, monkeypatch):
    root = make_project(tmp_path, data=False)
    monkeypatch.chdir(root)
    write_code(root, GOOD_CODE)
    result = verify_project(root, "daily_store_sales")
    assert result.sample_status == "skipped" and result.sample_reason
    assert result.ok  # the examples prove it; the lock will say the sample was skipped


def test_a_stub_is_not_proved(project: Path, monkeypatch):
    monkeypatch.chdir(project)
    write_code(
        project,
        "def daily_store_sales(raw_sales, raw_returns, **kwargs):\n"
        '    raise NotImplementedError("written by `ducta compile`")\n',
    )
    result = verify_project(project, "daily_store_sales")
    assert any("still a stub" in e for e in result.static_errors)


def test_a_draft_is_proved_in_a_child_process_without_touching_the_project(project: Path):
    from ducta.ai.intent.render import render
    from ducta.ai.intent.spec import load_intent

    intent, _, _ = load_intent(project, "daily_store_sales")
    files = render(project, intent, module_source=WRONG_DAY_CODE)
    result = run_verify(project, "daily_store_sales", files=files)
    assert result.static_errors == []
    assert [e.ok for e in result.examples] == [False, True]
    assert result.sample_status == "checked"  # data/ is linked into the scratch copy
    assert not (project / "pipelines" / "daily_store_sales.py").exists()


# ── compiling with a scripted model ─────────────────────────────────────────


class ScriptedModel:
    def __init__(self, *modules: str):
        from ducta.ai.config import AIConfig

        self.config = AIConfig(
            provider="ollama", model="scripted", base_url="http://localhost:1/v1"
        )
        self.answers = [
            f"```python file=pipelines/daily_store_sales.py\n{m}\n```\nDone." for m in modules
        ]
        self.calls: List[list] = []

    def complete(self, system, messages):
        from ducta.ai.providers import Completion

        self.calls.append(list(messages))
        return Completion(text=self.answers.pop(0), model="scripted")

    def list_models(self):
        return ["scripted"]


def test_compile_sends_failed_examples_back_then_applies_and_locks(project: Path, monkeypatch):
    from ducta.ai.builder import apply_draft
    from ducta.ai.intent.compile import compile_intent
    from ducta.ai.intent.lock import IN_SYNC, intent_state, read_lock

    monkeypatch.setenv("DUCTA_HOME", str(project / ".home"))
    model = ScriptedModel(WRONG_DAY_CODE, GOOD_CODE)
    draft = compile_intent(project, "daily_store_sales", model)
    assert draft.kind == "intent" and draft.ok and len(draft.attempts) == 2
    feedback = model.calls[1][-1].content
    assert "Example 'a return subtracts from its sale day' failed" in feedback
    assert "'net_amount': 80.0" in feedback
    # A rule that fails on real data goes back by name, never with the data's values.
    assert "a2" not in feedback and "7.25" not in feedback
    assert draft.verification["examples_passed"] == 2
    assert draft.evidence.startswith("Proved without a model: examples 2/2")

    apply_draft(project, draft)
    lock = read_lock(project, "daily_store_sales")
    assert lock.edited_by == "model" and lock.compiler["model"] == "scripted"
    assert lock.compiler["attempts"] == 2
    assert intent_state(project, "daily_store_sales").state == IN_SYNC


def test_a_draft_whose_intent_changed_is_not_applied(project: Path, monkeypatch):
    from ducta.ai.builder import apply_draft
    from ducta.ai.errors import AIConflictError
    from ducta.ai.intent.compile import compile_intent

    monkeypatch.setenv("DUCTA_HOME", str(project / ".home"))
    draft = compile_intent(project, "daily_store_sales", ScriptedModel(GOOD_CODE))
    assert draft.ok
    path = project / "intents" / "daily_store_sales.intent.yaml"
    path.write_text(path.read_text().replace("row_count: {min: 1}", "row_count: {min: 3}"))
    with pytest.raises(AIConflictError, match="changed after draft"):
        apply_draft(project, draft)


def test_an_intent_draft_writes_only_its_own_files(project: Path, monkeypatch):
    from ducta.ai.apply import unwritable as _unwritable
    from ducta.ai.intent.compile import compile_intent

    monkeypatch.setenv("DUCTA_HOME", str(project / ".home"))
    draft = compile_intent(project, "daily_store_sales", ScriptedModel(GOOD_CODE))
    draft.files["pipelines/other.py"] = "x = 1\n"
    draft.base["pipelines/other.py"] = None
    assert any("an intent draft only writes" in why for why in _unwritable(project, draft))


CATEGORY_TOTALS = """\
from pyspark.sql import functions as F


def category_totals(source_data, **kwargs):
    kept = source_data.where(F.col("amount").isNotNull() & (F.col("amount") > 0))
    return kept.groupBy("category").agg(
        F.count("*").alias("orders"),
        F.sum("amount").cast("decimal(12,2)").alias("total_amount"),
    )
"""


def test_the_intent_eval_case_passes_with_code_that_answers_it(tmp_path: Path, monkeypatch):
    from ducta.ai.evals import make_template, run_case, select

    monkeypatch.setenv("DUCTA_HOME", str(tmp_path / ".home"))
    root = make_template(tmp_path)
    model = ScriptedModel(CATEGORY_TOTALS)
    model.answers = [a.replace("daily_store_sales.py", "category_totals.py") for a in model.answers]
    result = run_case(root, select(["intent-category-totals"])[0], model)
    assert result.passed, result.misses
    assert result.attempts == 1


def test_revising_an_intent_draft_proves_the_revision(project: Path, monkeypatch):
    from ducta.ai.builder import apply_draft, revise
    from ducta.ai.intent.compile import compile_intent
    from ducta.ai.intent.lock import read_lock

    monkeypatch.setenv("DUCTA_HOME", str(project / ".home"))
    first = compile_intent(
        project, "daily_store_sales", ScriptedModel(WRONG_DAY_CODE), max_attempts=1
    )
    assert not first.ok and first.verification is not None
    second = revise(project, first, "subtract returns on the sale day", ScriptedModel(GOOD_CODE))
    assert second.ok and second.kind == "intent" and second.revision_of == first.id
    assert second.evidence.startswith("Proved without a model")
    apply_draft(project, second)
    assert read_lock(project, "daily_store_sales").compiler["attempts"] == 1


def test_code_that_imports_from_lib_is_proved(project: Path):
    # A project whose code lives in lib/ (a folder Ducta imports from), with a helper.
    from ducta.ai.intent.render import code_folder, render
    from ducta.ai.intent.spec import load_intent

    (project / "lib").mkdir()
    (project / "lib" / "__init__.py").write_text("")
    (project / "lib" / "helpers.py").write_text(
        "def paid(df):\n    return df.where(df.status == 'paid')\n"
    )
    (project / "lib" / "etl.py").write_text(
        "def copy_sales(raw_sales, **kwargs):\n    return raw_sales\n"
    )
    etl = project / "pipelines" / "etl.yaml"
    etl.write_text(etl.read_text().replace("pipelines.etl:", "lib.etl:"))
    assert code_folder(project) == "lib"
    code = GOOD_CODE.replace(
        'paid = raw_sales.where(F.col("status") == "paid")',
        "from lib.helpers import paid\n\n    paid = paid(raw_sales)",
    )
    intent, _, _ = load_intent(project, "daily_store_sales")
    result = run_verify(
        project, "daily_store_sales", files=render(project, intent, module_source=code)
    )
    assert result.ok, (result.static_errors, [e.problem for e in result.examples])
    assert not list((project / "lib").glob("__pycache__"))  # nothing left in the real project


def test_a_dated_intent_is_proved_on_the_sample_window(project: Path):
    from ducta.ai.intent.render import render
    from ducta.ai.intent.spec import load_intent

    path = project / "intents" / "daily_store_sales.intent.yaml"
    text = path.read_text().replace("grain:", "requires_dates: true\ngrain:")
    text = text.replace(
        "    expect:", "    start_date: '2026-11-10'\n    end_date: '2026-11-19'\n    expect:"
    )
    path.write_text(text)
    code = GOOD_CODE.replace(
        "def daily_store_sales(raw_sales, raw_returns, **kwargs):",
        "def daily_store_sales(raw_sales, raw_returns, start_date, end_date, **kwargs):\n"
        "    from datetime import date\n"
        "    date.fromisoformat(start_date), date.fromisoformat(end_date)",
    )
    intent, problems, _ = load_intent(project, "daily_store_sales")
    assert intent is not None, problems
    result = run_verify(
        project, "daily_store_sales", files=render(project, intent, module_source=code)
    )
    assert result.sample_status == "checked", result.sample_reason
    assert result.sample_window == {"start_date": "2026-11-10", "end_date": "2026-11-19"}
    assert result.ok
