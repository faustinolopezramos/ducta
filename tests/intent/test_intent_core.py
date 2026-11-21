"""Intents without Spark or a model: the format, the files Ducta writes, the lock, the guard."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ducta.ai.intent.guard import check_before_run
from ducta.ai.intent.lock import (
    CODE_EDITED,
    IN_SYNC,
    INTENT_CHANGED,
    NOT_COMPILED,
    SOURCE_CHANGED,
    build_lock,
    intent_state,
    read_lock,
    write_lock,
)
from ducta.ai.intent.render import (
    all_checks,
    compile_time_checks,
    derived_checks,
    owned_files,
    render,
    stub_module,
    with_header,
)
from ducta.ai.intent.spec import list_intents, load_intent, parse_intent, project_problems
from ducta.ai.intent.verify import VerifyResult, match_rows, normalize

from .conftest import GOOD_CODE, INTENT, write_code

# ── the format ──────────────────────────────────────────────────────────────


def test_a_valid_intent_reads_with_parameters_named_after_its_inputs(project: Path):
    intent, problems, _ = load_intent(project, "daily_store_sales")
    assert problems == []
    assert intent.inputs == {"raw_sales": "raw_sales", "raw_returns": "raw_returns"}
    assert intent.grain == ["store_id", "sale_date"]
    assert intent.columns["net_amount"].tolerance == 0.01
    assert [e.name for e in intent.examples][0] == "a return subtracts from its sale day"
    assert list_intents(project) == ["daily_store_sales"]


def _data(**changes):
    data = yaml.safe_load(INTENT)
    data.update(changes)
    return data


@pytest.mark.parametrize(
    ("changes", "needle"),
    [
        ({"colour": "blue"}, "unknown key(s) colour"),
        ({"want": ""}, "`want`"),
        ({"from": []}, "`from`"),
        ({"rules": {"no_such_check": {}}}, "not a Ducta check"),
        ({"grain": ["store_id", "nope"]}, "`grain` names column(s) nope"),
        ({"intent": 2}, "not a format"),
        ({"examples": []}, "`examples`"),
    ],
)
def test_what_is_wrong_with_an_intent_is_said(changes, needle):
    intent, problems = parse_intent("daily_store_sales", _data(**changes))
    assert intent is None
    assert any(needle in p for p in problems), problems


def test_an_example_may_only_name_inputs_and_declared_columns():
    data = _data()
    data["examples"][0]["given"]["other"] = []
    data["examples"][0]["expect"][0]["colour"] = "red"
    _, problems = parse_intent("daily_store_sales", data)
    assert any("'other', which is not in `from`" in p for p in problems)
    assert any("colour" in p and "does not declare" in p for p in problems)


def test_a_mapping_from_names_the_parameters():
    intent, problems = parse_intent(
        "x",
        _data(
            **{
                "from": {"sales": "raw_sales", "rets": "raw_returns"},
                "examples": [{"name": "e", "given": {"raw_sales": []}, "expect": []}],
            }
        ),
    )
    assert problems == [] and list(intent.inputs) == ["sales", "rets"]


def test_a_name_that_is_not_an_identifier_is_refused():
    _, problems = parse_intent("daily-sales", _data())
    assert any("cannot name an intent" in p for p in problems)


def test_the_project_must_declare_both_ends_and_nobody_else_may_write_the_output(project: Path):
    intent, _, _ = load_intent(project, "daily_store_sales")
    assert project_problems(project, intent) == []
    (project / "pipelines" / "other.yaml").write_text(
        "nodes:\n  w:\n    run: src.o:w\n    inputs: {s: raw_sales}\n"
        "    outputs: [gold.daily_store_sales]\n"
    )
    assert any("already written by other.w" in p for p in project_problems(project, intent))
    intent.produces = "gold.not_declared"
    assert any("not in the catalog" in p for p in project_problems(project, intent))


# ── the files Ducta writes ──────────────────────────────────────────────────


def test_columns_and_grain_become_ducta_checks(project: Path):
    intent, _, _ = load_intent(project, "daily_store_sales")
    checks = derived_checks(intent)
    assert checks["duplicates"] == {"columns": ["store_id", "sale_date"], "max_duplicate_rate": 0.0}
    assert checks["null_rate"]["columns"] == ["store_id", "sale_date"]
    assert checks["range_net_amount"] == {"type": "range", "column": "net_amount", "min": 0}
    assert checks["schema"]["expected_columns"] == ["store_id", "sale_date", "net_amount", "orders"]
    assert "freshness" in all_checks(intent) and "freshness" not in compile_time_checks(intent)


def test_the_pipeline_yaml_is_one_node_that_validates(project: Path):
    from ducta.setting.project.validation import validate_project

    intent, _, _ = load_intent(project, "daily_store_sales")
    files = render(project, intent)
    assert (
        set(files)
        == set(owned_files(project, intent))
        == {
            "pipelines/daily_store_sales.yaml",
            "pipelines/daily_store_sales.py",
        }
    )
    doc = yaml.safe_load(files["pipelines/daily_store_sales.yaml"])
    node = doc["nodes"]["daily_store_sales"]
    assert node["run"] == "pipelines.daily_store_sales:daily_store_sales"
    assert node["outputs"] == ["gold.daily_store_sales"]
    assert doc["description"] == "Net sales per store and calendar day of the sale"
    assert "raise NotImplementedError" in stub_module(intent)
    write_code(project, GOOD_CODE)
    validate_project(project, "dev")  # raises when the project does not validate


def test_the_header_is_added_once(project: Path):
    intent, _, _ = load_intent(project, "daily_store_sales")
    once = with_header(intent, "def f(): pass\n")
    assert with_header(intent, once) == once
    assert once.startswith("# daily_store_sales: compiled from intents/")


# ── the lock and the state ──────────────────────────────────────────────────


def _lock(project: Path, edited_by: str = "model") -> None:
    intent, _, text = load_intent(project, "daily_store_sales")
    write_lock(
        project,
        build_lock(
            project,
            "daily_store_sales",
            intent_text=text,
            files=owned_files(project, intent),
            datasets=list(intent.inputs.values()),
            verified={"ok": True, "examples": "2/2"},
            edited_by=edited_by,
            compiler={"model": "m"},
            observed_schemas={"raw_sales": {"order_id": "string", "ts": "timestamp"}},
        ),
    )


def test_a_lock_on_the_files_as_they_are_is_in_sync(project: Path):
    assert intent_state(project, "daily_store_sales").state == NOT_COMPILED
    write_code(project, GOOD_CODE)
    _lock(project)
    state = intent_state(project, "daily_store_sales")
    assert state.state == IN_SYNC and state.next_step == ""
    lock = read_lock(project, "daily_store_sales")
    assert lock.compiler == {"model": "m"} and set(lock.files) == {
        "pipelines/daily_store_sales.yaml",
        "pipelines/daily_store_sales.py",
    }


def test_a_changed_intent_says_which_part(project: Path):
    write_code(project, GOOD_CODE)
    _lock(project)
    path = project / "intents" / "daily_store_sales.intent.yaml"
    path.write_text(path.read_text().replace("row_count: {min: 1}", "row_count: {min: 2}"))
    state = intent_state(project, "daily_store_sales")
    assert state.state == INTENT_CHANGED
    assert state.details == ["rules"]
    assert state.next_step == "ducta compile daily_store_sales"


def test_a_hand_edit_is_code_edited(project: Path):
    write_code(project, GOOD_CODE)
    _lock(project)
    module = project / "pipelines" / "daily_store_sales.py"
    module.write_text(module.read_text() + "\n# tweak\n")
    state = intent_state(project, "daily_store_sales")
    assert state.state == CODE_EDITED
    assert state.next_step == "ducta compile --verify daily_store_sales"


def test_a_changed_source_entry_or_schema_is_source_changed(project: Path):
    write_code(project, GOOD_CODE)
    _lock(project)
    seen = {"raw_sales": {"order_id": "string", "ts": "string"}}
    deep = intent_state(project, "daily_store_sales", observed_schemas=seen)
    assert deep.state == SOURCE_CHANGED
    assert "type changed: ts timestamp → string" in deep.details[0]
    catalog = project / "catalog" / "sources.yaml"
    catalog.write_text(catalog.read_text().replace("data/sales.csv", "data/sales_v2.csv"))
    assert intent_state(project, "daily_store_sales").state == SOURCE_CHANGED


# ── the run guard and the certificate ───────────────────────────────────────


def _context(project: Path) -> SimpleNamespace:
    return SimpleNamespace(_config_file_path=str(project / "ducta.yaml"))


def test_a_pipeline_no_intent_compiled_is_left_alone(project: Path):
    assert check_before_run(_context(project), "etl", "prod") is None


def test_stale_code_is_refused_in_prod_and_warned_about_in_dev(project: Path):
    from ducta.core.errors import ConfigurationError

    write_code(project, GOOD_CODE)
    _lock(project)
    ctx = _context(project)
    block = check_before_run(ctx, "daily_store_sales", "prod")
    assert block["state"] == IN_SYNC and block["code_matches_lock"] is True
    assert ctx.compiled_from == block
    path = project / "intents" / "daily_store_sales.intent.yaml"
    path.write_text(path.read_text().replace("want: >", "want: >\n  Changed."))
    with pytest.raises(ConfigurationError) as raised:
        check_before_run(ctx, "daily_store_sales", "PROD")
    assert "compiled from an older intent" in raised.value.message
    assert "fix:  ducta compile daily_store_sales" in raised.value.message
    block = check_before_run(ctx, "daily_store_sales", "dev")
    assert block["state"] == INTENT_CHANGED


def test_the_certificate_carries_compiled_from_only_when_set():
    from ducta.core.certificate import RunCertificate

    now = datetime.now(timezone.utc).isoformat()
    plain = RunCertificate("r", "p", "dev", "success", now, now, "0")
    assert "compiled_from" not in plain.content()
    before = plain.compute_hash()
    plain.compiled_from = None
    assert plain.compute_hash() == before
    plain.compiled_from = {"intent": "intents/x.intent.yaml"}
    assert plain.content()["compiled_from"] == {"intent": "intents/x.intent.yaml"}
    assert plain.compute_hash() != before


# ── comparing rows ──────────────────────────────────────────────────────────


def test_rows_match_in_any_order_within_a_column_tolerance():
    expected = [{"a": 1, "x": 80.0}, {"a": 2, "x": 1.0}]
    actual = [{"a": 2, "x": 1.0, "extra": 9}, {"a": 1, "x": 80.004}]
    assert match_rows(expected, actual, {"x": 0.01}) == ([], [])
    missing, unexpected = match_rows(expected, actual, {})
    assert missing == [{"a": 1, "x": 80.0}] and unexpected[0]["a"] == 1


def test_dates_and_timestamps_compare_whatever_their_spelling():
    from datetime import date

    assert normalize(date(2026, 11, 18)) == normalize("2026-11-18")
    assert normalize("2026-11-18 10:00") == normalize(datetime(2026, 11, 18, 10, 0))


def test_a_verification_round_trips_and_its_summary_is_what_a_lock_keeps():
    result = VerifyResult(intent="x", sample_status="checked", sample_rows_in={"a": 3})
    data = json.loads(json.dumps(result.decide().to_dict()))
    again = VerifyResult.from_dict(data)
    assert again.sample_rows_in == {"a": 3} and again.ok is False  # no examples: not proved
    assert again.summary()["sample_rows"] == 3


# ── review 2026-11-20 ───────────────────────────────────────────────────────


def test_an_intent_with_dates_needs_dates_on_every_example():
    data = _data(requires_dates=True)
    _, problems = parse_intent("daily_store_sales", data)
    assert any("every example needs start_date and end_date" in p for p in problems)
    for ex in data["examples"]:
        ex.update(start_date="2026-11-18", end_date="2026-11-19")
    assert parse_intent("daily_store_sales", data)[1] == []


def test_the_sample_window_is_the_one_given_or_the_examples_span():
    from ducta.ai.intent.verify import sample_window

    data = _data(requires_dates=True)
    data["examples"][0].update(start_date="2026-11-18", end_date="2026-11-19")
    data["examples"][1].update(start_date="2026-11-10", end_date="2026-11-12")
    intent, _ = parse_intent("daily_store_sales", data)
    window = sample_window(intent)
    assert (window.start_date, window.end_date) == ("2026-11-10", "2026-11-19")
    given = sample_window(intent, "2026-01-01", "2026-01-31")
    assert (given.start_date, given.end_date) == ("2026-01-01", "2026-01-31")


def test_a_proof_without_a_model_keeps_when_the_model_compiled(project: Path):
    from ducta.ai.intent.lock import relock_after_verify

    write_code(project, GOOD_CODE)
    _lock(project)
    compiled = read_lock(project, "daily_store_sales").compiled_at
    intent, _, text = load_intent(project, "daily_store_sales")
    lock, _, changed = relock_after_verify(project, intent, text, verified={"ok": True})
    assert changed == [] and lock.edited_by == "model"
    assert lock.compiled_at == compiled and lock.compiler == {"model": "m"}


def test_the_scratch_copy_links_folders_it_does_not_write(project: Path, tmp_path: Path):
    from ducta.ai.intent.verify import scratch_copy

    (project / "lib").mkdir()
    (project / "lib" / "helpers.py").write_text("X = 1\n")
    (project / ".git").mkdir()
    dest = tmp_path / "scratch"
    scratch_copy(project, dest, {"pipelines/new.py": "y = 2\n"})
    assert (dest / "lib").is_symlink() and (dest / "data").is_symlink()
    assert not (dest / "pipelines").is_symlink()  # written into: a copy
    assert (dest / "pipelines" / "new.py").read_text() == "y = 2\n"
    assert not (project / "pipelines" / "new.py").exists()
    assert not (dest / ".git").exists() and (dest / "ducta.yaml").is_file()


# ── an intent owns its files ────────────────────────────────────────────────


def test_fix_extend_and_quality_send_an_intent_pipeline_back_to_its_intent(project: Path):
    from ducta.ai.builder import fix_scope
    from ducta.ai.errors import AIConfigError
    from ducta.ai.extend import extend_scope
    from ducta.ai.proposals import propose_quality

    write_code(project, GOOD_CODE)
    for call in (
        lambda: fix_scope(project, "daily_store_sales"),
        lambda: extend_scope(project, "daily_store_sales"),
        lambda: propose_quality(project, "daily_store_sales", "daily_store_sales", None),
    ):
        with pytest.raises(AIConfigError, match="ducta compile daily_store_sales"):
            call()
    assert fix_scope(project, "etl").pipeline == "etl"  # other pipelines as before


def test_no_other_draft_may_write_an_intent_file(project: Path):
    from ducta.ai.apply import unwritable as _unwritable
    from ducta.ai.drafts import Draft

    write_code(project, GOOD_CODE)
    draft = Draft(
        id="20261120-000000-abcdef",
        request="r",
        provider="p",
        model="m",
        created_at="",
        ok=True,
        files={"pipelines/daily_store_sales.py": "x = 1\n"},
        base={"pipelines/daily_store_sales.py": "sha"},
        problems=[],
        kind="new",
    )
    why = _unwritable(project, draft)
    assert why and "compiled from intents/daily_store_sales.intent.yaml" in why[0]


def test_docs_proposals_leave_intent_pipelines_out(project: Path):
    from ducta.ai.proposals import docs_facts

    write_code(project, GOOD_CODE)
    facts = docs_facts(project, columns=False)
    assert "daily_store_sales" not in facts.pipeline_files
    assert "etl" in facts.pipeline_files


def test_a_type_mismatch_names_the_cast_and_the_pyspark_class():
    from ducta.ai.intent.verify import _pyspark_type

    # A model's usual mistake: bigint is LongType, not IntegerType.
    assert _pyspark_type("bigint") == "pyspark.sql.types.LongType()"
    assert _pyspark_type("decimal(12,2)") == "pyspark.sql.types.DecimalType(12, 2)"
