"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0

What a credential looks like, in one place.

* :func:`redact` / :func:`redact_text` mask credentials in free text (an
  error, a log line) — the engine uses them on what outlives a run.
* :func:`find_secrets` / :func:`redact_code` find and mask credentials written
  in code or YAML, and :func:`redact_config` in parsed settings
  (:func:`is_secret_name` decides which names hold one). Ducta AI uses them on
  everything it sends to a model.

Standard library only: the engine imports it without any extra.
"""

from __future__ import annotations

import re
from typing import Any, List

_MAY_HOLD_SECRET = re.compile(
    r"://|pass|pwd|secret|token|key|sig|bearer|authoriz|credential", re.IGNORECASE
)

_PREFIXED_KEY = (
    r"(?:sk-[\w-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_\w{30,}|xox[abp]-[\w-]{10,}"
    r"|dapi[0-9a-f]{32}(?:-\d+)?)"
)
_PRIVATE_KEY = r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"

_SECRETS = (
    (re.compile(_PRIVATE_KEY, re.DOTALL), "***"),
    (re.compile(rf"\b{_PREFIXED_KEY}"), "***"),
    (re.compile(r"(\b[a-zA-Z][\w+.-]{0,32}://[^/\s:@]+:)[^/\s@]+@"), r"\1***@"),
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9])([\w.-]{0,64}"
            r"(?:password|passwd|pwd|secret|token(?!s\b)|api[_-]?key|access[_-]?key|account[_-]?key)"
            r"[\w.-]{0,64}[\"']?\s*[=:]\s*[\"']?)[^\s\"';,&]+"
        ),
        r"\1***",
    ),
    (
        re.compile(
            r"(?i)\b([\w-]*(?:secret|password|passwd|token|access|api)[\w-]*"
            r"\.(?:key|secret|password|token)[ \t]+)[^\s\"';,&]+"
        ),
        r"\1***",
    ),
    (re.compile(r"(?i)(?<![A-Za-z0-9])(sig\s*=\s*)[^\s\"';,&]+"), r"\1***"),
    (re.compile(r"(?i)\b(bearer\s+)[\w.~+/=-]+"), r"\1***"),
    (
        re.compile(
            r"(?i)\b(authorization[\"']?\s*[=:]\s*[\"']?(?:basic|digest|negotiate)\s+)[^\s\"';,]+"
        ),
        r"\1***",
    ),
)


def redact(text: str) -> str:
    """*text* with the credentials it obviously contains replaced by ``***``."""
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


def redact_secrets(text: str) -> str:
    """*text* with credentials masked; may raise (callers that must not, use ``redact_text``)."""
    if not _MAY_HOLD_SECRET.search(text):
        return text
    return redact(text)


def redact_text(text: Any) -> Any:
    """*text* with credentials masked (``password=***``); anything not a string as given."""
    if not isinstance(text, str):
        return text
    try:
        return redact_secrets(text)
    except Exception:  # noqa: BLE001 — masking must never fail what it protects
        return text


# ── credentials written in code, YAML or parsed settings ───────────────────


#: Name parts that make a setting a credential, alone (``password``) or as a
#: pair of parts (``account.key``, ``apiKey``, ``fs.s3a.secret.key``).
_SECRET_PARTS = frozenset(
    {"password", "passwd", "pwd", "passphrase", "secret", "token", "credential", "credentials"}
    | {"sig", "apikey", "accesskey", "accountkey", "privatekey", "sastoken", "connectionstring"}
)
_SECRET_PAIRS = frozenset({"apikey", "accesskey", "accountkey", "privatekey", "sastoken"})
_SECRET_PAIRS |= frozenset({"connectionstring", "secretkey", "clientsecret"})
#: A last part that makes the setting *about* a credential, not the credential:
#: ``token_url``, ``password_file``, ``api_key_env`` (the name of a variable).
_NOT_SECRET_LAST = frozenset(
    {"url", "uri", "endpoint", "path", "file", "env", "var", "name", "type", "id", "provider"}
    | {"scope", "header", "prefix", "length", "expiry", "hint", "enabled", "required"}
    | {"count", "ttl", "timeout", "mode", "format", "column", "field", "dir", "location"}
)


def _name_parts(name: str) -> List[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return [p for p in re.split(r"[^a-zA-Z0-9]+", spaced.lower()) if p]


def is_secret_name(name: Any) -> bool:
    """Whether a setting called *name* holds a credential (``password``, ``spark…account.key…``)."""
    parts = _name_parts(str(name))
    if not parts or parts[-1] in _NOT_SECRET_LAST:
        return False
    if any(p in _SECRET_PARTS for p in parts):
        return True
    return any(a + b in _SECRET_PAIRS for a, b in zip(parts, parts[1:], strict=False))


#: Values that are placeholders, not secrets.
_PLACEHOLDER = re.compile(
    r"^(?:\*+|x+|changeme|password|secret|none|null|nan|todo|empty|<[^>]*>|\{[^}]*\})$", re.I
)
#: YAML scalars that cannot be a credential (``use_token: true``).
_YAML_WORDS = re.compile(r"^(?:true|false|yes|no|on|off|null|~)$", re.I)


def _is_placeholder(value: str) -> bool:
    return "${" in value or "{{" in value or bool(_PLACEHOLDER.match(value.strip()))


#: Credentials written into code or YAML: a quoted value given to a
#: secret-sounding name, a URL's password, a bearer token, or a key whose
#: prefix gives it away. Narrower than :data:`_SECRETS`, which also catches
#: ``token = tokenize(x)`` — fine for an error message, not for code. An entry
#: with a ``k`` group counts only when :func:`is_secret_name` says so.
_CODE_SECRETS = (
    (
        "a quoted password, secret, token or key",
        re.compile(
            r"(?<![\w.-])(?P<k>[A-Za-z_][\w.-]{0,63})[\"']?\s*[=:]\s*(?P<q>[\"'])"
            r"(?P<v>[^\"'\s$]{4,})(?P=q)"
        ),
    ),
    (
        "a URL with a password",
        re.compile(r"\b[a-zA-Z][\w+.-]{0,32}://[^/\s:@]+:(?P<v>[^/\s@$]+)@"),
    ),
    ("a bearer token", re.compile(r"(?i)\bbearer\s+(?P<v>[\w.~+/-]{16,}=*)")),
    (
        "an API key",
        re.compile(rf"\b(?P<v>{_PREFIXED_KEY})"),
    ),
)
#: The same in YAML, where a value is rarely quoted: ``password: Hunter2`` on
#: its own line, or ``{user: etl, password: Hunter2}`` in a flow mapping.
_YAML_SECRETS = (
    (
        "an unquoted password, secret, token or key",
        re.compile(
            r"(?m)^[ \t]*(?:-[ \t]+)?(?P<k>[\w.-]+)[ \t]*:[ \t]+"
            r"(?P<v>[^\s\"'#{}\[\],&*!|>$][^\s#]*)[ \t]*(?:#.*)?$"
        ),
    ),
    (
        "an unquoted password, secret, token or key",
        re.compile(r"[{,][ \t]*(?P<k>[\w.-]+)[ \t]*:[ \t]+(?P<v>[^\s\"',{}\[\]$][^\s,}]*)"),
    ),
)


#: ``name=value`` inside a text: a connection string (``jdbc:…;password=X``, ODBC ``PWD=X``,
#: libpq ``host=h password=X``), a SAS URL (``?sig=X``). The name must be a credential's.
_INNER_SECRET = re.compile(
    r"(?<![\w.-])(?P<k>[A-Za-z][\w.-]{0,63})[ \t]*=[ \t]*(?P<v>[^\s\"';,&$\\{}()\[\]]{4,})"
)
#: Whatever has a shape of its own, in code or in YAML.
_SHAPED_SECRETS = (
    (
        "a private key",
        re.compile(rf"(?P<v>{_PRIVATE_KEY})", re.DOTALL),
    ),
    ("a token", re.compile(r"\b(?P<v>eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})")),
)


def _inside_string(text: str, at: int) -> bool:
    """Whether *at* is, by its line, in a string (an odd number of one quote before it) or a comment."""
    prefix = text[text.rfind("\n", 0, at) + 1 : at]
    return prefix.count('"') % 2 == 1 or prefix.count("'") % 2 == 1 or "#" in prefix


def _secret_spans(text: str, yaml: bool = False) -> List[tuple]:
    spans: List[tuple] = []
    for label, pattern in _SHAPED_SECRETS:
        for m in pattern.finditer(text):
            spans.append((m.start("v"), m.end("v"), label))
    for m in _INNER_SECRET.finditer(text):
        value = m.group("v")
        if _is_placeholder(value) or _YAML_WORDS.match(value) or not is_secret_name(m.group("k")):
            continue
        # In Python only inside a string (``password=os.environ[…]`` is code); YAML values are text.
        if yaml or _inside_string(text, m.start("k")):
            span = (m.start("v"), m.end("v"), "a password, secret or key inside a text")
            if span not in spans:
                spans.append(span)
    for label, pattern in _CODE_SECRETS + (_YAML_SECRETS if yaml else ()):
        for m in pattern.finditer(text):
            value = m.group("v")
            if _is_placeholder(value) or (yaml and _YAML_WORDS.match(value)):
                continue
            if "k" in pattern.groupindex and not is_secret_name(m.group("k")):
                continue
            if (m.start("v"), m.end("v")) not in {(s, e) for s, e, _ in spans}:
                spans.append((m.start("v"), m.end("v"), label))
    return spans


def find_secrets(text: str, yaml: bool = False) -> List[str]:
    """What kinds of credential *text* seems to contain — never the values.

    *yaml* also looks for unquoted values (``password: Hunter2``), which in
    Python would be a type annotation.
    """
    return sorted({label for _, _, label in _secret_spans(text, yaml)})


def redact_code(text: str, yaml: bool = False) -> str:
    """*text* (code or, with *yaml*, YAML) with what :func:`find_secrets` sees replaced by ``***``."""
    limit = len(text)
    for start, end, _ in sorted(_secret_spans(text, yaml), reverse=True):
        if end > limit:
            continue  # inside a span already masked
        text = text[:start] + "***" + text[end:]
        limit = start
    return text


def redact_config(value: Any, key: str = "") -> Any:
    """A parsed setting or node spec with its credentials replaced by ``***``.

    A text value under a credential's name (:func:`is_secret_name`) is masked
    whole unless it is a placeholder (``${VAR}``); any other text goes through
    :func:`redact` (a URL's password, ``password=…`` inside a connection string).
    """
    if isinstance(value, dict):
        return {k: redact_config(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_config(v, key) for v in value]
    if not isinstance(value, str):
        return value
    if key and value.strip() and is_secret_name(key) and not _is_placeholder(value):
        return "***"
    return redact(value)
