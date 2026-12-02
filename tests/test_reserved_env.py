"""ducta.reserved_env: names whatever runs Ducta keeps for itself."""

from ducta import reserved_env


def test_reserved_names_travel_in_the_environment(monkeypatch):
    monkeypatch.delenv("DUCTA_RESERVED_ENV", raising=False)
    assert not reserved_env.is_reserved("JWT_SECRET_KEY")
    reserved_env.reserve(["jwt_secret_key", "DATABASE_URL"])
    reserved_env.reserve(["DATABASE_URL"])
    assert reserved_env.is_reserved(" jwt_secret_key ")
    assert reserved_env.reserved() == {"JWT_SECRET_KEY", "DATABASE_URL"}
