"""Credentials in Python and YAML are found and masked, in linear time.

The 2026-10-20 review of ``ducta.ai`` and the skill: an extension cannot rebind what
a module already has; a credential is seen inside a connection string, a key or a token;
a broken connection is an ``AIError``; ``new`` and ``fix`` code gets the review an
extension's gets; the scanners stay linear on long text.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from ducta.redaction import find_secrets, redact, redact_code

sys.path.insert(0, str(Path(__file__).parent))


SECRET_PY = {
    "jdbc": 'URL = "jdbc:sqlserver://h:1433;databaseName=d;user=u;password=Hunter2xx;"\n',
    "odbc": "conn = 'DRIVER={x};SERVER=h;UID=u;PWD=Hunter2xx'\n",
    "libpq": "dsn = 'host=h dbname=d user=u password=Hunter2xx'\n",
    "short": "password = 'abc12'\n",
    "pem": "k = '''-----BEGIN RSA PRIVATE KEY-----\nMIIEvQIBADANBgkq\n-----END RSA PRIVATE KEY-----'''\n",
    "jwt": "t = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk'\n",
    "comment": "# password=Hunter2xx\n",
}


SECRET_YAML = {
    "quoted": 'url: "jdbc:sqlserver://h;user=u;password=Hunter2xx"\n',
    "bare": "url: jdbc:sqlserver://h;user=u;password=Hunter2xx\n",
    "list": "options:\n  - password=Hunter2xx\n",
    "sas": "path: abfss://c@acct.dfs.core.windows.net/x?sv=1&sig=AbCdEf123456\n",
}


@pytest.mark.parametrize("text", SECRET_PY.values(), ids=SECRET_PY)
def test_python_credentials_are_seen_and_masked(text):
    assert find_secrets(text)
    masked = redact_code(text)
    assert "Hunter2xx" not in masked and "abc12" not in masked and "MIIEvQ" not in masked
    assert "abcdefghijk" not in masked
    assert not find_secrets(masked)


@pytest.mark.parametrize("text", SECRET_YAML.values(), ids=SECRET_YAML)
def test_yaml_credentials_are_seen_and_masked(text):
    assert find_secrets(text, yaml=True)
    masked = redact_code(text, yaml=True)
    assert "Hunter2xx" not in masked and "AbCdEf123456" not in masked
    assert not find_secrets(masked, yaml=True)


@pytest.mark.parametrize(
    "text",
    [
        "conn = connect(host, password=os.environ['DB_PASSWORD'])\n",
        "def login(user, password=None):\n    return connect(user, password=password)\n",
        "token_url = 'https://login.example.com/token'\n",
        "max_tokens = 4000\n",
        "headers = {'Authorization': f'Bearer {token}'}\n",
        "url = f'postgresql://u:{password}@h/db'\n",
        "query = 'select * from t where a=1 and b=2'\n",
        "password = '${DB_PASSWORD}'\n",
        "sig = 'x'\n",
    ],
)
def test_code_that_only_uses_a_credential_is_not_one(text):
    assert find_secrets(text) == []


def test_yaml_that_names_a_variable_is_not_a_credential():
    assert (
        find_secrets("password: ${DB_PASSWORD}\nurl: jdbc:x://h;password=${PW}\n", yaml=True) == []
    )


@pytest.mark.parametrize("unit", ["a_", "ab.c-", "http", "a:/", "a=", "x" * 40 + " "])
def test_the_scanners_stay_linear_on_long_text(unit):
    text = unit * (400_000 // len(unit))
    started = time.perf_counter()
    redact(text)
    find_secrets(text)
    find_secrets(text, yaml=True)
    # Quadratic, 400 KB of these took minutes; linear is well under a second.
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    "text, secret",
    [
        ("db_password=abc12345", "abc12345"),
        ("PGPASSWORD=abc12345", "abc12345"),
        ("AWS_SECRET_ACCESS_KEY=abc12345", "abc12345"),
        ("fs.s3a.secret.key=abc12345", "abc12345"),
        ("jdbc:postgresql://u:hunter2@h/db", "hunter2"),
        ("Authorization: Basic abcdef12", "abcdef12"),
    ],
)
def test_redact_still_masks_what_it_masked(text, secret):
    assert secret not in redact(text)


def test_redact_keeps_what_is_not_a_credential():
    assert redact("max_tokens=5000 assigned=3") == "max_tokens=5000 assigned=3"
