"""Token usage is counted, and providers are retried on rate limits and unreadable answers.

AI adoption review (2026-10-23): measurement, cost, robustness, policy, structure.
"""

from __future__ import annotations

import json
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import List

import httpx
import pytest

from ducta.ai.config import build_config
from ducta.ai.drafts import Attempt, add_usage, usage_line
from ducta.ai.errors import AIError
from ducta.ai.providers import (
    AnthropicProvider,
    ChatMessage,
    OpenAICompatibleProvider,
    claude_version,
    takes_effort,
    takes_fallbacks,
)
from tests.ai.adoption_support import Canned
from tests.ai.test_builder import GOOD, _project


def test_builder_keeps_its_documented_names():
    import ducta.ai.builder as builder

    for name in builder.__all__:
        assert hasattr(builder, name), name
    from ducta.ai.drafts import Draft
    from ducta.ai.loop import parse_answer

    assert builder.Draft is Draft and builder.parse_answer is parse_answer


def test_run_loop_needs_an_assembler():
    import inspect

    from ducta.ai.loop import run_loop

    assert inspect.signature(run_loop).parameters["assembler"].default is inspect.Parameter.empty


def test_install_hints_name_only_the_ai_extra():
    root = Path(__file__).resolve().parents[2] / "src" / "ducta" / "ai"
    for path in root.rglob("*.py"):
        assert "ducta[api,ai]" not in path.read_text(encoding="utf-8"), path


def test_usage_adds_up_and_reads_in_words():
    total = add_usage({"input_tokens": 10, "output_tokens": 2}, {"input_tokens": 5}, {})
    assert total == {"input_tokens": 15, "output_tokens": 2}
    assert usage_line({}) == ""
    line = usage_line({"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 7})
    assert line == "1,000 tokens in (900 cached) · 7 out"


def test_a_draft_adds_up_its_attempts_and_records_its_prompt(tmp_path):
    from ducta.ai.loop import prompt_version
    from tests.ai.new_draft import TEST_PROMPT, generate

    bad = GOOD.replace("def totals(orders, **kwargs):", "def totals(df):")
    draft = generate(_project(tmp_path), "totals", Canned(bad, GOOD))
    assert draft.ok and len(draft.attempts) == 2
    assert draft.usage == {"input_tokens": 200, "output_tokens": 20}
    assert draft.prompt_version == prompt_version(TEST_PROMPT) and len(draft.prompt_version) == 12


def test_the_api_summary_carries_usage_and_prompt_version():
    from ducta.ai.drafts import Draft
    from ducta_server.routes.ai import _summary

    draft = Draft(
        id="20261023-000000-abcdef",
        request="r",
        provider="ollama",
        model="m",
        created_at="now",
        ok=True,
        files={},
        base={},
        problems=[],
        attempts=[Attempt(1, [], 0, 0, [], {"input_tokens": 3})],
        prompt_version="abc",
    )
    summary = _summary(draft)
    assert summary.usage == {"input_tokens": 3} and summary.prompt_version == "abc"


def _provider(responses, sleeps):
    config = build_config("openai_compatible", base_url="https://api.groq.com/openai/v1", model="m")
    queue = list(responses)
    client = httpx.Client(
        base_url=config.base_url, transport=httpx.MockTransport(lambda request: queue.pop(0))
    )
    provider = OpenAICompatibleProvider(config, client=client)
    provider._sleep = sleeps.append
    return provider, queue


OK = httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": "hi"}}]})


def test_a_rate_limit_is_retried_after_what_the_server_says():
    sleeps: List[float] = []
    provider, queue = _provider(
        [httpx.Response(429, headers={"retry-after": "7"}, json={"error": "slow down"}), OK], sleeps
    )
    assert provider.complete("s", [ChatMessage("user", "q")]).text == "hi"
    assert sleeps == [7.0] and not queue


def test_an_overloaded_server_is_retried_with_backoff():
    sleeps: List[float] = []
    provider, _ = _provider([httpx.Response(503), httpx.Response(502), OK], sleeps)
    assert provider.complete("s", [ChatMessage("user", "q")]).text == "hi"
    assert sleeps == [2.0, 4.0]


def test_a_rate_limit_that_lasts_says_so():
    sleeps: List[float] = []
    provider, _ = _provider([httpx.Response(429, json={"error": "limit"})] * 3, sleeps)
    with pytest.raises(AIError, match="HTTP 429") as e:
        provider.complete("s", [ChatMessage("user", "q")])
    assert "retried up to 2 times" in e.value.message and len(sleeps) == 2


def test_a_long_retry_after_is_not_waited_for():
    sleeps: List[float] = []
    provider, queue = _provider(
        [httpx.Response(429, headers={"retry-after": "3600"}, json={"error": "daily"}), OK], sleeps
    )
    with pytest.raises(AIError, match="HTTP 429"):
        provider.complete("s", [ChatMessage("user", "q")])
    assert sleeps == [] and queue == [OK]


def test_a_client_error_is_not_retried():
    sleeps: List[float] = []
    provider, queue = _provider([httpx.Response(400, json={"error": "bad"}), OK], sleeps)
    with pytest.raises(AIError, match="HTTP 400"):
        provider.complete("s", [ChatMessage("user", "q")])
    assert sleeps == [] and queue == [OK]


@pytest.mark.parametrize(
    "model, version, effort, fallbacks",
    [
        ("claude-opus-5-5", ("opus", 5, 5), True, True),
        ("claude-sonnet-5-5", ("sonnet", 5, 5), True, True),
        ("claude-haiku-5-5", ("haiku", 5, 5), True, False),
        ("claude-opus-6", ("opus", 6, 0), True, True),
        ("claude-opus-4-7", ("opus", 4, 7), True, False),
        ("claude-opus-4-1", ("opus", 4, 1), False, False),
        ("claude-sonnet-4-20250514", ("sonnet", 4, 0), False, False),
        ("claude-haiku-4-5", ("haiku", 4, 5), False, False),
        ("claude-3-5-haiku-latest", ("haiku", 3, 5), False, False),
        ("my-gateway-model", None, True, False),
    ],
)
def test_claude_options_follow_the_version(model, version, effort, fallbacks):
    assert claude_version(model) == version
    assert takes_effort(model) is effort
    assert takes_fallbacks(model) is fallbacks


class _Messages:
    def __init__(self, reject: str = ""):
        self.reject, self.calls = reject, []

    @contextmanager
    def stream(self, **kwargs):
        self.calls.append(kwargs)
        if self.reject and self.reject in json.dumps(kwargs):
            error = sys.modules["anthropic"].APIStatusError(f"{self.reject}: not supported")
            error.status_code, error.message = 400, f"{self.reject}: Extra inputs not permitted"
            raise error
        response = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ok")],
            stop_reason="end_turn",
            model="m",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )
        yield SimpleNamespace(get_final_message=lambda: response)


@pytest.fixture
def fake_anthropic(monkeypatch):
    module = types.ModuleType("anthropic")
    for name in ("AuthenticationError", "NotFoundError", "RateLimitError", "APIConnectionError"):
        setattr(module, name, type(name, (Exception,), {}))
    module.APIStatusError = type("APIStatusError", (Exception,), {})
    module.APITimeoutError = type("APITimeoutError", (module.APIConnectionError,), {})
    monkeypatch.setitem(sys.modules, "anthropic", module)


def test_a_model_that_rejects_effort_is_asked_again_without_it(fake_anthropic):
    messages = _Messages(reject="output_config")
    config = build_config("anthropic", model="claude-opus-6", base_url="https://gw.example/v1")
    provider = AnthropicProvider(config, "k", client=SimpleNamespace(messages=messages))
    assert provider.complete("s", [ChatMessage("user", "q")]).text == "ok"
    assert "output_config" in messages.calls[0] and "output_config" not in messages.calls[1]
    provider.complete("s", [ChatMessage("user", "q")])
    assert "output_config" not in messages.calls[2]  # remembered


def test_another_400_is_an_error(fake_anthropic):
    messages = _Messages(reject="messages")
    config = build_config("anthropic", model="claude-opus-6", base_url="https://gw.example/v1")
    provider = AnthropicProvider(config, "k", client=SimpleNamespace(messages=messages))
    with pytest.raises(AIError, match="HTTP 400"):
        provider.complete("s", [ChatMessage("user", "q")])


def test_ask_retries_an_unreadable_answer_and_adds_the_usage():
    from ducta.ai.loop import ask

    provider = Canned("no yaml here", "```yaml\nfindings: []\n```")
    completion, usage = ask(
        provider, "s", "m", readable=lambda t: "findings" in t, again="Only the block."
    )
    assert "findings" in completion.text and usage["input_tokens"] == 200
    assert provider.calls[1][-1].content == "Your answer could not be read. Only the block."


def test_ask_retries_a_cut_answer_and_keeps_the_first_if_the_retry_fails():
    from ducta.ai.loop import ask

    provider = Canned(("partial", True))
    completion, usage = ask(provider, "s", "m", readable=lambda t: True, again="Again.")
    assert completion.text == "partial" and usage["input_tokens"] == 100
    assert "cut off" in provider.calls[1][-1].content
