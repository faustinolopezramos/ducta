"""Reading a model's review block, whatever shape it comes in.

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

import sys
from pathlib import Path

import pytest

from tests.ai.provider_limits_support import _home  # noqa: F401 — pytest fixtures, used by name

sys.path.insert(0, str(Path(__file__).parent))


pytestmark = pytest.mark.usefixtures("_home")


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
