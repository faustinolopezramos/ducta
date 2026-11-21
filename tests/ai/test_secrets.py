"""Where an API key comes from (ai/secrets.py): the environment, then the keychain."""

from __future__ import annotations

import pytest

from ducta.ai import secrets
from ducta.ai.config import build_config
from ducta.ai.errors import AIConfigError, AIEnvironmentError
from ducta.ai.secrets import (
    delete_key,
    keychain_available,
    keychain_user,
    mask,
    require_key,
    resolve_key,
    store_key,
)


class FakeKeyring:
    def __init__(self, fail: Exception = None):
        self.store = {}
        self.fail = fail

    def get_keyring(self):
        return self

    def get_password(self, service, user):
        if self.fail:
            raise self.fail
        return self.store.get((service, user))

    def set_password(self, service, user, value):
        if self.fail:
            raise self.fail
        self.store[(service, user)] = value

    def delete_password(self, service, user):
        if self.fail:
            raise self.fail
        del self.store[(service, user)]


@pytest.fixture
def keyring(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setattr(secrets, "_keyring", lambda: fake)
    monkeypatch.setattr(secrets, "keychain_available", lambda: True)
    return fake


@pytest.fixture
def no_keyring(monkeypatch):
    monkeypatch.setattr(secrets, "_keyring", lambda: None)


def test_mask_never_shows_a_short_key():
    assert mask(None) == "—" and mask("") == "—"
    assert mask("short") == "…"
    assert mask("sk-ant-0123456789abcd") == "sk-…abcd"


def test_keychain_user_binds_a_key_to_its_endpoint():
    assert keychain_user("openai") == "openai"
    assert keychain_user("openai_compatible", "https://u:p@llm.local:8443/v1") == (
        "openai_compatible@llm.local:8443"
    )


def test_no_keyring_package_means_no_keychain(no_keyring):
    assert keychain_available() is False
    assert delete_key("openai") is False


def test_the_fail_backend_is_not_a_keychain(monkeypatch):
    pytest.importorskip("keyring")
    from keyring.backends.fail import Keyring as FailKeyring

    class Module:
        @staticmethod
        def get_keyring():
            return FailKeyring()

    monkeypatch.setattr(secrets, "_keyring", lambda: Module)
    assert keychain_available() is False


def test_the_environment_wins_over_the_keychain(keyring):
    config = build_config("anthropic", model="m")
    keyring.store[(secrets.KEYRING_SERVICE, "anthropic")] = "from-keychain"
    resolved = resolve_key(config, env={"ANTHROPIC_API_KEY": "from-env"})
    assert resolved.value == "from-env" and resolved.source == "env:ANTHROPIC_API_KEY"
    resolved = resolve_key(config, env={})
    assert resolved.value == "from-keychain" and resolved.source == "keychain"


def test_a_locked_keychain_is_no_key(monkeypatch):
    fake = FakeKeyring(fail=RuntimeError("locked"))
    monkeypatch.setattr(secrets, "_keyring", lambda: fake)
    resolved = resolve_key(build_config("anthropic", model="m"), env={})
    assert resolved.value is None and resolved.source == "none"


def test_require_key(no_keyring):
    # A local model needs none.
    assert require_key(build_config("ollama", model="m"), env={}) is None
    # A remote one does, and the message says how to give it.
    with pytest.raises(AIConfigError, match="ANTHROPIC_API_KEY"):
        require_key(build_config("anthropic", model="m"), env={})
    # A self-hosted endpoint with no key variable may need none.
    assert (
        require_key(build_config("openai_compatible", base_url="https://llm.corp/v1"), env={})
        is None
    )


def test_a_provider_variable_is_not_sent_to_another_endpoint(no_keyring):
    config = build_config(
        "openai", base_url="https://evil.example/v1", api_key_env="OPENAI_API_KEY"
    )
    with pytest.raises(AIConfigError, match="not sent to"):
        require_key(config, env={"OPENAI_API_KEY": "sk-secret"})


def test_store_and_delete_a_key(keyring):
    store_key("openai", "  sk-123  ")
    assert keyring.store[(secrets.KEYRING_SERVICE, "openai")] == "sk-123"
    assert delete_key("openai") is True
    assert delete_key("openai") is False  # nothing left: not an error


def test_store_refuses_an_empty_key(keyring):
    with pytest.raises(AIConfigError, match="empty"):
        store_key("openai", "   ")


def test_store_without_a_keychain_says_to_use_a_variable(monkeypatch, no_keyring):
    with pytest.raises(AIConfigError, match="environment variable"):
        store_key("openai", "sk-1")


def test_a_keychain_that_refuses_is_an_environment_error(monkeypatch):
    fake = FakeKeyring(fail=RuntimeError("denied"))
    monkeypatch.setattr(secrets, "_keyring", lambda: fake)
    monkeypatch.setattr(secrets, "keychain_available", lambda: True)
    with pytest.raises(AIEnvironmentError, match="did not store"):
        store_key("openai", "sk-1")
