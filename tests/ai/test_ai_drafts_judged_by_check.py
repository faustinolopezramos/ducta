"""AI drafts are judged by `ducta check`, warnings included.

AI adoption in pipeline configuration (2026-11-25).

A draft is judged by what ``ducta check`` would say, a fix may correct the
catalog entry of what its pipeline writes, the warnings a draft adds reach the
model, and ``ducta ai quality`` writes the checks where they already live.
"""

import pytest

from ducta.ai.builder import fix
from ducta.ai.errors import AIConfigError
from ducta.ai.loop import validate_files
from tests.ai.config_draft_support import _clean, _project
from tests.ai.test_builder import FakeProvider


def test_a_draft_is_held_to_what_ducta_check_finds(tmp_path):
    root = _project(tmp_path)
    errors = [p for p in validate_files(root, {}) if p["severity"] == "error"]
    assert any("${paths.nope}" in p["message"] for p in errors), errors
    found = next(p for p in errors if "${paths.nope}" in p["message"])
    assert found["source"] == "preflight"
    assert found["pipeline"] == "etl"
    assert str(root) not in found["message"]


def test_the_static_preflight_imports_no_project_code(tmp_path):
    root = _project(tmp_path)
    (root / "src" / "m.py").write_text(
        "import pathlib\npathlib.Path(__file__).with_name('RAN').write_text('x')\n"
        "def clean(orders):\n    return orders\n"
    )
    validate_files(root, {})
    assert not (root / "src" / "RAN").exists()


def test_ai_fix_sees_a_preflight_error(tmp_path):
    root = _project(tmp_path)
    provider = FakeProvider("no files")
    draft = fix(root, "etl", provider, max_attempts=1)
    assert "${paths.nope}" in provider.calls[0][-1].content
    assert not draft.ok


def test_a_project_without_problems_still_has_nothing_to_fix(tmp_path):
    root = _project(tmp_path)
    text = (root / "catalog.yaml").read_text().replace("${paths.nope}", "d")
    (root / "catalog.yaml").write_text(text)
    with pytest.raises(AIConfigError, match="nothing to fix"):
        fix(root, "etl", FakeProvider())


def test_the_hyperparams_file_is_read_from_the_project_not_the_working_dir(tmp_path, monkeypatch):
    from ducta.core.preflight import validate_all_pipelines
    from ducta.setting.project.context import load_project_context

    root = _project(tmp_path)
    (root / "hyperparams.yaml").write_text(
        "etl:\n  algorithm: grid\n  search_space: {a: [1, 2]}\n  objective: {metric: m, direction: max}\n"
    )
    text = (root / "pipelines" / "etl.yaml").read_text()
    (root / "pipelines" / "etl.yaml").write_text("hyperparams_config: etl\n" + text)
    monkeypatch.chdir(tmp_path.parent)
    _, ctx = load_project_context(root, "base")
    reports = validate_all_pipelines(ctx, static=True, root=root)
    assert not any("does not exist" in e for e in reports["etl"].errors), reports["etl"].errors


GOOD_NEW = """```yaml file=pipelines/silver.totals.yaml
requires_dates: false
nodes:
  silver.totals:
    run: src.totals:totals
    inputs: {orders: raw}
    outputs: [silver.sales.totals]
```

```yaml catalog
silver.sales.totals: {format: parquet, path: d/totals}
```

```python file=src/totals.py
def totals(orders, **kwargs):
    return orders
```
"""


#: Reads a dataset nothing writes and that has no path: a wiring warning.
READS_NOTHING = GOOD_NEW.replace(
    "inputs: {orders: raw}", "inputs: {orders: bronze.sales.ghost}"
).replace(
    "silver.sales.totals: {format: parquet, path: d/totals}",
    "silver.sales.totals: {format: parquet, path: d/totals}\nbronze.sales.ghost: {format: parquet, description: nobody writes it}",
)


def test_a_warning_the_draft_adds_goes_back_once_then_the_draft_is_accepted(tmp_path):
    from tests.ai.new_draft import generate

    root = _clean(tmp_path)
    provider = FakeProvider(READS_NOTHING, READS_NOTHING)
    draft = generate(root, "totals", provider)
    assert draft.ok
    assert len(provider.calls) == 2
    advice = provider.calls[1][-1].content
    assert "warns about what is usually a mistake" in advice and "bronze.sales.ghost" in advice
    assert any(str(p.get("code", "")).startswith("wiring.") for p in draft.problems)


def test_the_warned_draft_is_kept_when_the_answer_to_the_warning_is_worse(tmp_path):
    from tests.ai.new_draft import generate

    root = _clean(tmp_path)
    broken = READS_NOTHING.replace("def totals(orders, **kwargs):", "def totals(df):")
    draft = generate(root, "totals", FakeProvider(READS_NOTHING, broken), max_attempts=2)
    assert draft.ok
    assert "def totals(orders, **kwargs)" in draft.files["src/totals.py"]


def test_no_extra_round_without_attempts_left_or_without_new_warnings(tmp_path):
    from tests.ai.new_draft import generate

    root = _clean(tmp_path)
    provider = FakeProvider(READS_NOTHING)
    assert generate(root, "totals", provider, max_attempts=1).ok
    provider = FakeProvider(GOOD_NEW)
    assert generate(root, "totals", provider).ok
    assert len(provider.calls) == 1
