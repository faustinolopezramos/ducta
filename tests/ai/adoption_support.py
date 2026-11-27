"""Helpers shared by the tests that came from one module: test_ai_answer_limits.py, test_ai_policy.py, test_ai_usage_and_retries.py, test_eval_cases.py."""

from __future__ import annotations

from typing import List

from ducta.ai.config import AIConfig
from ducta.ai.errors import AIError
from ducta.ai.providers import (
    ChatMessage,
    Completion,
)


class Canned:
    """Answers in order, with usage and an optional cut-off flag per answer."""

    def __init__(self, *answers, config: AIConfig = None):
        self.config = config or AIConfig(
            provider="ollama", model="fake", base_url="http://localhost:1/v1"
        )
        self.answers = list(answers)
        self.calls: List[List[ChatMessage]] = []

    def complete(self, system, messages):
        self.calls.append(list(messages))
        if not self.answers:
            raise AIError("no more answers")
        answer = self.answers.pop(0)
        text, truncated = answer if isinstance(answer, tuple) else (answer, False)
        return Completion(text, "fake", truncated, {"input_tokens": 100, "output_tokens": 10})

    def list_models(self):
        return ["fake"]


REMOTE = AIConfig(provider="openai", model="gpt", base_url="https://api.openai.com/v1")
