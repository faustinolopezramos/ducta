"""``ducta.gate.gateway.netguard``: the addresses Ducta refuses to connect to.

Name resolution is replaced by a table, so no test touches the network.
"""

from __future__ import annotations

import socket

import pytest

from ducta.gate.gateway import netguard
from ducta.gate.gateway.netguard import (
    LEGACY_PRIVATE_NETWORKS_ENV,
    PRIVATE_NETWORKS_ENV,
    UnsafeHost,
    check_host,
    is_metadata_host,
    private_networks_denied,
    reaches_metadata,
    resolved_addresses,
    safe_address,
)

DNS = {
    "db.example.com": ["203.0.113.10"],
    "rebind.example.com": ["203.0.113.11", "169.254.169.254"],
    "mapped.example.com": ["::ffff:169.254.169.254"],
    "office-db": ["10.0.0.5"],
    "localhost": ["127.0.0.1"],
}


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    monkeypatch.delenv(PRIVATE_NETWORKS_ENV, raising=False)
    monkeypatch.delenv(LEGACY_PRIVATE_NETWORKS_ENV, raising=False)

    def getaddrinfo(host, port, *args, **kwargs):
        if host not in DNS:
            raise socket.gaierror(f"unknown host {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in DNS[host]]

    monkeypatch.setattr(netguard.socket, "getaddrinfo", getaddrinfo)


class TestMetadataAsWritten:
    @pytest.mark.parametrize(
        "host",
        [
            "169.254.169.254",
            "fe80::1",
            "fe80::1%en0",
            "fd00:ec2::254",
            "100.100.100.200",
            "metadata.google.internal",
            "METADATA.google.internal.",
        ],
    )
    def test_is_recognised(self, host):
        assert is_metadata_host(host)

    @pytest.mark.parametrize("host", ["203.0.113.10", "db.example.com", "10.0.0.5"])
    def test_an_ordinary_host_is_not(self, host):
        assert not is_metadata_host(host)


class TestResolution:
    def test_addresses_are_unique_and_sorted(self):
        assert resolved_addresses("rebind.example.com") == ["169.254.169.254", "203.0.113.11"]

    def test_a_name_that_does_not_resolve_has_none(self):
        assert resolved_addresses("nowhere.invalid") == []

    def test_a_name_pointing_at_metadata_reaches_it(self):
        assert reaches_metadata("rebind.example.com")

    def test_an_ipv4_mapped_metadata_address_is_caught(self):
        assert reaches_metadata("mapped.example.com")

    def test_an_ordinary_name_does_not(self):
        assert not reaches_metadata("db.example.com")


class TestSafeAddress:
    def test_returns_the_address_it_checked(self):
        assert safe_address("db.example.com") == "203.0.113.10"

    def test_refuses_a_metadata_name(self):
        with pytest.raises(UnsafeHost, match="cloud metadata address"):
            safe_address("metadata.google.internal")

    def test_refuses_a_name_with_any_metadata_address(self):
        with pytest.raises(UnsafeHost, match="resolves to a cloud metadata address"):
            safe_address("rebind.example.com")

    def test_refuses_a_name_that_does_not_resolve(self):
        with pytest.raises(UnsafeHost, match="does not resolve"):
            safe_address("nowhere.invalid")

    def test_private_networks_are_allowed_by_default(self):
        assert safe_address("office-db") == "10.0.0.5"

    def test_private_networks_can_be_denied(self, monkeypatch):
        monkeypatch.setenv(PRIVATE_NETWORKS_ENV, "deny")
        with pytest.raises(UnsafeHost, match="private network"):
            safe_address("office-db")


class TestCheckHost:
    def test_an_ordinary_host_passes(self):
        check_host("db.example.com")

    def test_a_host_resolving_to_metadata_is_refused(self):
        with pytest.raises(UnsafeHost, match="metadata"):
            check_host("rebind.example.com")

    def test_loopback_is_refused_when_private_networks_are_denied(self, monkeypatch):
        monkeypatch.setenv(PRIVATE_NETWORKS_ENV, "deny")
        with pytest.raises(UnsafeHost, match="private network"):
            check_host("localhost")

    def test_an_unresolvable_private_literal_is_still_checked(self, monkeypatch):
        monkeypatch.setenv(PRIVATE_NETWORKS_ENV, "deny")
        with pytest.raises(UnsafeHost, match="private network"):
            check_host("192.168.1.9")


class TestSwitch:
    @pytest.mark.parametrize(
        "env, value, denied",
        [
            (PRIVATE_NETWORKS_ENV, "deny", True),
            (PRIVATE_NETWORKS_ENV, " DENY ", True),
            (PRIVATE_NETWORKS_ENV, "allow", False),
            (LEGACY_PRIVATE_NETWORKS_ENV, "deny", True),
        ],
    )
    def test_reads_either_name(self, monkeypatch, env, value, denied):
        monkeypatch.setenv(env, value)
        assert private_networks_denied() is denied

    def test_allow_is_the_default(self):
        assert private_networks_denied() is False
