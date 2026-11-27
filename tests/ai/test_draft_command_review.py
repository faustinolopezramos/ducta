"""Drafts that run commands are sent back; connection errors say what to do.

The 2026-10-20 review of ``ducta.ai`` and the skill: an extension cannot rebind what
a module already has; a credential is seen inside a connection string, a key or a token;
a broken connection is an ``AIError``; ``new`` and ``fix`` code gets the review an
extension's gets; the scanners stay linear on long text.
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

from ducta.ai.builder import fix
from ducta.ai.config import build_config
from ducta.ai.errors import AIError
from ducta.ai.providers import ChatMessage, OllamaProvider, OpenAICompatibleProvider
from ducta.ai.review_rules import ReviewFacts, code_findings, new_code_problems
from tests.ai.new_draft import generate

sys.path.insert(0, str(Path(__file__).parent))


from test_builder import GOOD, FakeProvider, _project  # noqa: E402


def _failing(exc):
    def handler(request):
        raise exc

    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://localhost:1/v1")


@pytest.mark.parametrize(
    "exc",
    [
        httpx.RemoteProtocolError("Server disconnected without sending a response"),
        httpx.ReadError("connection reset"),
        httpx.WriteError("broken pipe"),
        httpx.ProxyError("proxy"),
        httpx.UnsupportedProtocol("bad scheme"),
        httpx.InvalidURL("bad url"),
    ],
    ids=lambda e: type(e).__name__,
)
@pytest.mark.parametrize("kind", [OpenAICompatibleProvider, OllamaProvider])
def test_a_broken_connection_says_what_to_do(kind, exc):
    provider_name = "ollama" if kind is OllamaProvider else "openai_compatible"
    config = build_config(provider_name, model="m", base_url="http://localhost:1/v1")
    provider = kind(config, None, client=_failing(exc))
    with pytest.raises(AIError, match="connection to .* failed") as raised:
        provider.complete("system", [ChatMessage("user", "hi")])
    assert type(exc).__name__ in raised.value.message
    assert "try again" in raised.value.message


RISKY_NEW = GOOD.replace(
    "def totals(orders, **kwargs):\n    return orders",
    "import subprocess\n\n\ndef totals(orders, **kwargs):\n    subprocess.run(['ls'])\n    return orders",
)


def test_a_new_draft_that_runs_commands_is_sent_back(tmp_path):
    root = _project(tmp_path)
    draft = generate(root, "totals", FakeProvider(RISKY_NEW), max_attempts=1)
    assert not draft.ok
    assert any("runs commands" in p["message"] for p in draft.blocking)


def test_a_new_draft_that_is_clean_still_passes(tmp_path):
    root = _project(tmp_path)
    assert generate(root, "totals", FakeProvider(GOOD)).ok


def test_a_fix_is_not_asked_to_remove_the_reads_it_already_had(tmp_path):
    root = _project(tmp_path)
    old = "import pandas as pd\n\n\ndef clean(df, **kwargs):\n    ref = pd.read_csv('ref.csv')\n    return df\n"
    (root / "src" / "m.py").write_text(old)
    renamed = old.replace("(df, **kwargs)", "(orders, **kwargs)").replace(
        "return df", "return orders"
    )
    assert new_code_problems(root, {"src/m.py": renamed}) == []
    added = renamed.replace("ref.csv", "other.csv")
    assert any("reads files itself" in p for p in new_code_problems(root, {"src/m.py": added}))


def test_a_fix_with_a_new_command_is_sent_back(tmp_path):
    root = _project(tmp_path)
    (root / "src" / "m.py").write_text("def clean(df, x=1):\n    return df\n")
    answer = (
        "```python file=src/m.py\nimport subprocess\n\n\ndef clean(orders, **kwargs):\n"
        "    subprocess.run(['ls'])\n    return orders\n```"
    )
    draft = fix(root, "etl", FakeProvider(answer), note="rename the parameter", max_attempts=1)
    assert not draft.ok
    assert any("runs commands" in p["message"] for p in draft.blocking)


def _flags(code: str):
    facts = ReviewFacts("", "", "", "dev", {}, {}, {})
    facts.function = {"file": "m.py", "line": 1, "function": "f"}
    facts.code_lines = code.splitlines()
    return [f.title for f in code_findings(facts)]


@pytest.mark.parametrize(
    "code",
    [
        "def f(df):\n    df.to_sql('t', con)\n    return df",
        "def f(df):\n    df.to_sql(name='t', con=con)\n    return df",
        "def f(df):\n    df.to_pickle('x.pkl')\n    return df",
        "import pandas as pd\ndef f(df):\n    return pd.read_sql_query('select 1', con)",
        "import pandas as pd\ndef f(df):\n    return pd.read_pickle('x')",
        "from pandas import read_sql_query as q\ndef f(df):\n    return q('select 1', con)",
        "import os as o\ndef f(df):\n    o.system('x')\n    return df",
        "from os import system\ndef f(df):\n    system('x')\n    return df",
        "from os import system as run\ndef f(df):\n    run('x')\n    return df",
        "import importlib\ndef f(df):\n    importlib.import_module('subprocess')\n    return df",
        "import shutil\ndef f(df):\n    shutil.move('a', 'b')\n    return df",
        "import pickle\ndef f(df):\n    return pickle.loads(b'x')",
        "def f(df):\n    return spark.table('db.t')",
        "def f(self):\n    return self.spark.read.parquet('x')",
        "def f(df):\n    return sparkSession.readStream.format('kafka').load()",
    ],
)
def test_the_review_sees_what_a_node_should_not_do(code):
    assert _flags(code), code


@pytest.mark.parametrize(
    "code",
    [
        "def f(df):\n    return df.to_json()",
        "def f(df):\n    return df.to_csv(index=False)",
        "def f(df, F):\n    return df.withColumn('a', F.col('b'))",
        "def f(df):\n    table = df.table\n    return df.groupBy('a')",
    ],
)
def test_the_review_leaves_ordinary_code_alone(code):
    assert _flags(code) == []
