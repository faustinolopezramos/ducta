"""Helpers shared by the tests that came from one module: test_architect_questions.py, test_eval_unanswered_cases.py, test_extend_additions_answers.py, test_max_output_tokens.py, test_review_block_parsing.py."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ducta.ai.config import build_config
from ducta.ai.providers import (
    OpenAICompatibleProvider,
)


@pytest.fixture
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCTA_HOME", str(tmp_path / "home"))


def _openai(handler, **config: Any) -> OpenAICompatibleProvider:
    cfg = build_config("openai_compatible", base_url="https://api.example.com/v1", model="m")
    for k, v in config.items():
        setattr(cfg, k, v)
    client = httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler))
    return OpenAICompatibleProvider(cfg, client=client)
