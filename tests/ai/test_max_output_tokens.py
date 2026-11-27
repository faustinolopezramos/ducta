"""`max_output_tokens`: read, validated and sent the way each provider wants it.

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

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from ducta.ai.config import AIConfigError, build_config, load_config, update_config
from ducta.ai.providers import (
    AnthropicProvider,
    ChatMessage,
    Completion,
    OllamaProvider,
)

sys.path.insert(0, str(Path(__file__).parent))


from tests.ai.eval_support import Canned  # noqa: E402
from tests.ai.provider_limits_support import (
    _home,  # noqa: F401 — pytest fixtures, used by name
    _openai,
)

pytestmark = pytest.mark.usefixtures("_home")


OK = {"model": "m", "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}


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
