"""The configuration eval cases are solvable; the check hint needs consent.

AI adoption in pipeline configuration (2026-11-25).

A draft is judged by what ``ducta check`` would say, a fix may correct the
catalog entry of what its pipeline writes, the warnings a draft adds reach the
model, and ``ducta ai quality`` writes the checks where they already live.
"""

from pathlib import Path

from tests.ai.config_draft_support import _clean
from tests.ai.test_builder import FakeProvider

BOOKS_NODE = """```yaml file=pipelines/events_stream.yaml
nodes:
  books_events:
    description: Only the books
    kind: stream
    after: [clean_events]
    stream:
      transform: {key: books_only, module: pipelines.transforms}
      input:
        format: file_stream
        file_format: parquet
        schema: event_id STRING, category STRING, amount DOUBLE, ts TIMESTAMP
        options: {path: "${paths.output}/${env}/silver/events"}
      output:
        format: parquet
        path: ${paths.output}/${env}/gold/books
      streaming:
        checkpoint_location: ${paths.output}/${env}/_ckpt/books_events
```
```python file=pipelines/transforms.py
def books_only(df, params=None):
    return df.filter(df.category == "books")
```
"""


def _solved(tmp_path: Path, case_id: str, answer) -> "object":
    import shutil

    from ducta.ai.evals import _break, make_template, run_case, select

    (case,) = select([case_id])
    root = tmp_path / "case"
    shutil.copytree(make_template(tmp_path, case.template), root)
    if callable(answer):
        _break(root, case)
        answer = answer(root)
        case = type(case)(**{**case.__dict__, "breaks": {}, "files": {}})
    return run_case(root, case, FakeProvider(answer))


def test_the_stream_setting_case_is_solvable(tmp_path):
    from ducta.ai.evals import _STREAM_SINK, _STREAM_SINK_BROKEN

    def answer(root):
        text = (root / "pipelines" / "events_stream.yaml").read_text()
        fixed = text.replace(_STREAM_SINK_BROKEN, _STREAM_SINK)
        return f"```yaml file=pipelines/events_stream.yaml\n{fixed}```\n"

    result = _solved(tmp_path, "fix-stream-setting", answer)
    assert result.passed, result.misses


def test_the_quality_file_case_is_solvable(tmp_path):
    def answer(root):
        text = (root / "quality" / "pipelines" / "etl.yaml").read_text().replace("mni", "min")
        return f"```yaml file=quality/pipelines/etl.yaml\n{text}```\n"

    result = _solved(tmp_path, "fix-quality-file", answer)
    assert result.passed, result.misses


def test_the_stream_extension_case_is_solvable(tmp_path):
    result = _solved(tmp_path, "extend-stream-node", BOOKS_NODE)
    assert result.passed, result.misses


def test_the_check_hint_needs_a_model_and_the_projects_consent(tmp_path, monkeypatch):
    from ducta.ai.config import AIConfig, save_config
    from ducta.ai.policy import ai_available

    monkeypatch.setenv("DUCTA_HOME", str(tmp_path / "home"))
    for name in ("DUCTA_AI_PROVIDER", "DUCTA_AI_MODEL", "DUCTA_AI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "p").mkdir()
    root = _clean(tmp_path / "p")
    assert not ai_available(root)  # no model on this machine
    save_config(AIConfig(provider="ollama", model="m", base_url="http://localhost:1/v1"))
    assert ai_available(root)
    text = (root / "ducta.yaml").read_text()
    (root / "ducta.yaml").write_text(text + "ai: {enabled: false}\n")
    assert not ai_available(root)
