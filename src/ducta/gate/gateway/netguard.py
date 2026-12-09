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

Where Ducta must never connect on anyone's behalf: a cloud's metadata service
(link-local addresses, ``metadata.google.internal``…), which hands out the machine's own
credentials. Every connection Ducta opens goes through here: JDBC sources at run time
(:class:`ducta.gate.gateway.connector.JDBCConnector`), and the platforms built on Ducta
(ducta-server's database connectors and AI providers) use it too.

``DUCTA_PRIVATE_NETWORKS=deny`` also refuses loopback, private and unique-local
addresses: a shared server then cannot be used to reach, or probe, its own network. The
default, ``allow``, keeps a database on this machine or the office network reachable.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import List, Union

_METADATA_NAMES = {"metadata.google.internal", "metadata", "instance-data"}

#: Metadata services outside the link-local ranges: AWS over IPv6 (Nitro), Alibaba Cloud,
#: Oracle Cloud. The link-local ones (169.254.169.254, fe80::…) are caught by range.
_METADATA_ADDRESSES = {
    ipaddress.ip_address("fd00:ec2::254"),
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("192.0.0.192"),
}

PRIVATE_NETWORKS_ENV = "DUCTA_PRIVATE_NETWORKS"
#: The name ducta-server used before the guard moved here; still honoured.
LEGACY_PRIVATE_NETWORKS_ENV = "DUCTA_CONNECT_PRIVATE_NETWORKS"

_Address = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def _address(text: str) -> _Address | None:
    """*text* as an address (an IPv4-mapped IPv6 address as its IPv4 one), else ``None``."""
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_metadata_address(address: _Address) -> bool:
    return address.is_link_local or address in _METADATA_ADDRESSES


def _is_private_address(address: _Address) -> bool:
    return (
        address.is_loopback
        or address.is_private
        or address.is_unspecified
        or address.is_reserved
        or address.is_multicast
    )


def is_metadata_host(host: str) -> bool:
    """Whether *host*, as written, is a link-local address (``169.254.x.x``, ``fe80::``), a
    known metadata address (``fd00:ec2::254``, ``100.100.100.200``…) or a metadata name."""
    if host.lower().rstrip(".") in _METADATA_NAMES:
        return True
    address = _address(host)
    return address is not None and _is_metadata_address(address)


def resolved_addresses(host: str) -> List[str]:
    """The addresses *host* resolves to (empty when it does not resolve)."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return []
    return sorted({str(info[4][0]) for info in infos})


def reaches_metadata(host: str) -> bool:
    """Whether *host* is, or resolves to, a metadata address: a name pointing at
    ``169.254.169.254`` is as dangerous as the address itself."""
    if is_metadata_host(host):
        return True
    for text in resolved_addresses(host):
        address = _address(text)
        if address is not None and _is_metadata_address(address):
            return True
    return False


def private_networks_denied() -> bool:
    """Whether ``DUCTA_PRIVATE_NETWORKS=deny`` (or the older
    ``DUCTA_CONNECT_PRIVATE_NETWORKS=deny``) is set."""
    value = os.environ.get(PRIVATE_NETWORKS_ENV) or os.environ.get(LEGACY_PRIVATE_NETWORKS_ENV)
    return (value or "allow").strip().lower() == "deny"


class UnsafeHost(ValueError):
    """A host Ducta must not reach; the message says why."""


def safe_address(host: str) -> str:
    """The one address to connect to for *host*, checked.

    *host* is resolved **once**; every address it resolves to is checked, and the caller
    connects to the address returned, not to the name: a name that answers a safe address
    when checked and a metadata address when the driver resolves it again (DNS rebinding)
    reaches nothing. Raises :class:`UnsafeHost` when the host does not resolve, or any of
    its addresses is a metadata address (or private, with
    ``DUCTA_PRIVATE_NETWORKS=deny``).
    """
    if is_metadata_host(host):
        raise UnsafeHost(f"{host} is a cloud metadata address: it cannot be connected to.")
    found = [a for a in (_address(t) for t in resolved_addresses(host)) if a is not None]
    if not found:
        raise UnsafeHost(f"{host} does not resolve to an address.")
    deny_private = private_networks_denied()
    for address in found:
        if _is_metadata_address(address):
            raise UnsafeHost(
                f"{host} resolves to a cloud metadata address: it cannot be connected to."
            )
        if deny_private and _is_private_address(address):
            raise UnsafeHost(
                f"{host} is on a private network, which this server does not connect to "
                f"({PRIVATE_NETWORKS_ENV}=deny)."
            )
    return str(found[0])


def check_host(host: str) -> None:
    """Refuse *host* when it is, or resolves to, a metadata address (or a private one with
    ``DUCTA_PRIVATE_NETWORKS=deny``). For drivers that must connect by name (JDBC, where
    TLS checks the name), so the address is not pinned; :func:`safe_address` pins it."""
    if reaches_metadata(host):
        raise UnsafeHost(
            f"{host} is, or resolves to, a cloud metadata address: it cannot be connected to."
        )
    if private_networks_denied():
        for text in resolved_addresses(host) or [host]:
            address = _address(text)
            if address is not None and _is_private_address(address):
                raise UnsafeHost(
                    f"{host} is on a private network, which this server does not connect to "
                    f"({PRIVATE_NETWORKS_ENV}=deny)."
                )
