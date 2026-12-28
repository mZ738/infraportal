"""Auflösung von Servernamen (dnslookup) und Zuordnung Ziel zu Server (crosslinks)."""

from __future__ import annotations

import socket
import time
from pathlib import Path

import pytest

from infraportal import dnslookup
from infraportal.config import load_settings
from infraportal.crosslinks import (
    BY_ADDRESS,
    BY_BOTH,
    BY_NAME,
    ServerRef,
    match_reason,
    servers_for_target,
)
from infraportal.env import ConfigError


def resolver(table: dict[str, tuple[str, ...]]):
    asked: list[str] = []

    def resolve(name: str) -> tuple[str, ...]:
        asked.append(name)
        if name not in table:
            raise socket.gaierror("unbekannt")
        return table[name]

    resolve.asked = asked  # type: ignore[attr-defined]
    return resolve


def test_short_name_tries_suffixes_in_order_then_plain() -> None:
    assert dnslookup.candidates("web01", ("a.example", "b.example")) == [
        "web01.a.example",
        "web01.b.example",
        "web01",
    ]
    assert dnslookup.candidates("web01.firma.example.", ("a.example",)) == ["web01.firma.example"]


def test_lookup_returns_first_candidate_that_resolves() -> None:
    resolve = resolver({"web01.b.example": ("192.0.2.10", "192.0.2.11")})
    result = dnslookup.lookup("web01", ("a.example", "b.example"), resolver=resolve)
    assert result == dnslookup.Lookup("web01.b.example", ("192.0.2.10", "192.0.2.11"))
    assert resolve.asked == ["web01.a.example", "web01.b.example"]


def test_lookup_without_answer_names_a_reason() -> None:
    result = dnslookup.lookup("web01", ("a.example",), resolver=resolver({}))
    assert not result.found
    assert result.reason == "nicht auflösbar"


def test_ip_address_is_returned_without_asking() -> None:
    resolve = resolver({})
    assert dnslookup.lookup("192.0.2.7", resolver=resolve).addresses == ("192.0.2.7",)
    assert resolve.asked == []


@pytest.mark.parametrize("name", ["", "web 01", "web01;rm", "-web", "a" * 64, "x" * 300])
def test_invalid_names_are_not_asked(name: str) -> None:
    resolve = resolver({})
    result = dnslookup.lookup(name, resolver=resolve)
    assert not result.found
    assert resolve.asked == []


def test_slow_resolver_ends_in_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dnslookup, "TIMEOUT_SECONDS", 0.05)

    def slow(name: str) -> tuple[str, ...]:
        time.sleep(0.5)
        return ("192.0.2.1",)

    started = time.monotonic()
    result = dnslookup.lookup("web01", resolver=slow)
    assert not result.found
    assert result.reason == "Zeitüberschreitung"
    assert time.monotonic() - started < 0.4


def test_suffix_setting_is_parsed_and_checked(tmp_path: Path) -> None:
    env = {"DATABASE_PATH": str(tmp_path / "x.sqlite3")}
    assert load_settings(env).dns_search_suffixes == ()
    settings = load_settings(
        {**env, "DNS_SEARCH_SUFFIXES": " .Firma.Example. ,b.example,firma.example"}
    )
    assert settings.dns_search_suffixes == ("firma.example", "b.example")
    with pytest.raises(ConfigError):
        load_settings({**env, "DNS_SEARCH_SUFFIXES": "nicht gültig"})
    with pytest.raises(ConfigError):
        load_settings({**env, "DNS_SEARCH_SUFFIXES": ",".join(f"s{i}.example" for i in range(11))})


@pytest.mark.parametrize(
    ("host", "address", "expected"),
    [
        ("web01.firma.example", "10.0.10.5", BY_BOTH),
        ("WEB01", "", BY_NAME),
        ("alias.firma.example", "10.0.10.6", BY_ADDRESS),
        ("10.0.10.5", "10.0.10.5", BY_ADDRESS),
        ("web011.firma.example", "10.0.99.1", None),
        ("alias.firma.example", "", None),
    ],
)
def test_target_belongs_to_server_by_address_or_name(
    host: str, address: str, expected: str | None
) -> None:
    assert match_reason(host, address, "web01", ("10.0.10.5", "10.0.10.6")) == expected


def test_server_name_with_domain_matches_short_host() -> None:
    assert match_reason("web01", "", "web01.firma.example", ("10.0.10.5",)) == BY_NAME


def test_servers_for_target_lists_every_match() -> None:
    servers = [
        ServerRef(1, "web01", ("10.0.10.5",)),
        ServerRef(2, "lb01", ("10.0.10.5", "10.0.10.9")),
        ServerRef(3, "db01", ("10.0.10.7",)),
    ]
    found = servers_for_target("web01.firma.example", "10.0.10.5", servers)
    assert [(server.id, reason) for server, reason in found] == [(1, BY_BOTH), (2, BY_ADDRESS)]
