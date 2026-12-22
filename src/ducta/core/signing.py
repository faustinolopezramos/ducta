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

Signatures over a certificate's hash (ADR-0003 of ducta-server's 0004, part B):

* **HMAC-SHA256** (``DUCTA_CERTIFICATE_KEY``): one shared key signs and verifies, so
  whoever verifies could also sign. The default, and every existing certificate.
* **Ed25519** (``DUCTA_CERTIFICATE_PRIVATE_KEY``: a PEM file): the private key signs, the
  public key verifies — an auditor checks a certificate with a key that cannot forge one
  (``ducta certify verify --public-key key.pub.pem``). Needs ``cryptography``
  (``pip install "ducta[signing]"``).

A key is passed around as bytes: an HMAC secret, or a PEM (private to sign, public to
verify); :func:`is_pem` tells them apart.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any, Optional, Tuple

PRIVATE_KEY_ENV = "DUCTA_CERTIFICATE_PRIVATE_KEY"
ED25519_PREFIX = "ed25519:"
HMAC_PREFIX = "hmac-sha256:"
HASH_PREFIX = "sha256:"


def is_pem(key: Optional[bytes]) -> bool:
    return bool(key) and key.lstrip().startswith(b"-----BEGIN")  # type: ignore[union-attr]


def private_key_from_env() -> Optional[bytes]:
    """The Ed25519 private key PEM named by ``DUCTA_CERTIFICATE_PRIVATE_KEY``, if set."""
    path = os.environ.get(PRIVATE_KEY_ENV, "").strip()
    if not path:
        return None
    data = Path(path).expanduser().read_bytes()
    if not is_pem(data):
        raise ValueError(f"{PRIVATE_KEY_ENV} must name a PEM file with an Ed25519 private key")
    return data


def _crypto():  # type: ignore[no-untyped-def]
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
            Ed25519PublicKey,
        )
    except ImportError as e:  # pragma: no cover - depends on the install
        raise ImportError(
            'Ed25519 signatures need cryptography: pip install "ducta[signing]"'
        ) from e
    return serialization, Ed25519PrivateKey, Ed25519PublicKey


def _public_raw(public: object) -> bytes:
    serialization, _, _ = _crypto()
    return public.public_bytes(  # type: ignore[attr-defined, no-any-return]
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def ed25519_sign(private_pem: bytes, text: str) -> Tuple[str, str]:
    """``(signature, key_id)`` of *text* signed with an Ed25519 private key."""
    serialization, private_cls, _ = _crypto()
    key = serialization.load_pem_private_key(private_pem, password=None)
    if not isinstance(key, private_cls):
        raise ValueError("the private key is not an Ed25519 key")
    signature = base64.b64encode(key.sign(text.encode("utf-8"))).decode("ascii")
    return ED25519_PREFIX + signature, hashlib.sha256(_public_raw(key.public_key())).hexdigest()[:8]


def ed25519_verify(public_pem: bytes, text: str, signature: str) -> bool:
    """Whether *signature* (``ed25519:<base64>``) signs *text* under the public key."""
    from cryptography.exceptions import InvalidSignature

    serialization, private_cls, public_cls = _crypto()
    try:
        key = serialization.load_pem_public_key(public_pem)
    except ValueError:
        # A private key given to verify: use its public half.
        key = serialization.load_pem_private_key(public_pem, password=None).public_key()
    if not isinstance(key, public_cls):
        return False
    try:
        key.verify(base64.b64decode(signature[len(ED25519_PREFIX) :]), text.encode("utf-8"))
    except (InvalidSignature, ValueError):
        return False
    return True


def generate_ed25519_pair() -> Tuple[bytes, bytes]:
    """``(private PEM, public PEM)`` of a new Ed25519 key pair."""
    serialization, private_cls, _ = _crypto()
    key = private_cls.generate()
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())  # fmt: skip
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)  # fmt: skip
    return private, public


def canonical_hash(content: Any) -> str:
    """``sha256:<hex>`` of *content* as deterministic JSON (sorted keys, compact): the
    hash a certificate, or any record signed like one, carries."""
    text = json.dumps(content, sort_keys=True, separators=(",", ":"), default=str)
    return HASH_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def sign_digest(key: bytes, digest: str) -> Tuple[str, str]:
    """``(signature, key_id)`` of *digest*: Ed25519 when *key* is a private key PEM,
    HMAC-SHA256 with *key* as the shared secret otherwise."""
    if is_pem(key):
        return ed25519_sign(key, digest)
    signature = hmac.new(key, digest.encode("utf-8"), hashlib.sha256).hexdigest()
    return HMAC_PREFIX + signature, hashlib.sha256(key).hexdigest()[:8]


def verify_digest(key: bytes, digest: str, signature: str) -> Optional[bool]:
    """Whether *signature* signs *digest* under *key*; None when the two are of different
    kinds (an Ed25519 signature needs a public key PEM, an HMAC one the shared secret)."""
    if str(signature).startswith(ED25519_PREFIX) or is_pem(key):
        if not (str(signature).startswith(ED25519_PREFIX) and is_pem(key)):
            return None
        return ed25519_verify(key, digest, str(signature))
    expected = HMAC_PREFIX + hmac.new(key, digest.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature))
