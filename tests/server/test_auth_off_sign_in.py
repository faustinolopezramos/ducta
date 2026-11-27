"""With authentication off, the web app signs in by itself.

UX review 2026-11-16: the history must agree with itself.

* Runs started from the CLI have a certificate and no server record: Runs and
  Certificates showed nothing while Health (reading certificates) showed them.
* A run a previous server left queued or running stayed "pending" forever.
* The stream page read "running" from the journal of a run that was over.
* With authentication off, the web app still asked for credentials.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.server.run_history_support import (
    _fresh_cache,  # noqa: F401 — pytest fixtures, used by name
)


class TestAuthOff:
    def _auth_svc(self):
        from ducta_server.auth.service import get_auth_service

        return get_auth_service()

    def test_refresh_gives_the_dev_admin_a_session(self):
        from ducta_server.routes.auth import RefreshRequest, refresh_token

        response = SimpleNamespace(
            set_cookie=lambda **_k: pytest.fail("no cookie when auth is off")
        )
        token = asyncio.run(
            refresh_token(
                RefreshRequest(),
                SimpleNamespace(headers={}, cookies={}),
                response,
                self._auth_svc(),
                store=None,
                settings=SimpleNamespace(auth_enabled=False),
            )
        )

        assert token.user.id == "dev-admin"
        assert token.access_token

    def test_refresh_still_needs_a_session_when_auth_is_on(self):
        from fastapi import HTTPException

        from ducta_server.routes.auth import RefreshRequest, refresh_token

        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                refresh_token(
                    RefreshRequest(),
                    SimpleNamespace(headers={}, cookies={}),
                    SimpleNamespace(),
                    self._auth_svc(),
                    store=None,
                    settings=SimpleNamespace(auth_enabled=True),
                )
            )
        assert exc.value.status_code == 401

    @pytest.mark.parametrize("enabled", [True, False])
    def test_auth_config_says_whether_credentials_are_asked(self, enabled):
        from ducta_server.routes.auth import get_auth_config

        config = asyncio.run(get_auth_config(SimpleNamespace(auth_enabled=enabled)))

        assert config.auth_enabled is enabled
