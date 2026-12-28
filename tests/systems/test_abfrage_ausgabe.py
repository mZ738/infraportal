"""Seit 2.5.1: Auswertung der WinRM-Antwort und die Vorprüfung der Adresse (bisher ungeprüft)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import ClassVar

import pytest

from infraportal.integrations import net, remote
from infraportal.systems import inventory as inv
from infraportal.systems.config import InventorySettings

ACCOUNT = InventorySettings(enabled=True, username="FIRMA\\inventar", password="geheim-im-test")


class FakeClient:
    """Ersetzt pypsrp.client.Client; ``answer`` ist (Ausgabe, Fehlermeldungen, Fehler ja/nein)."""

    answer: ClassVar[tuple[str, list[str], bool]] = ("", [], False)
    seen: ClassVar[dict] = {}

    def __init__(self, host: str, **options: object) -> None:
        FakeClient.seen = {"host": host, **options}

    def execute_ps(self, script: str):
        output, errors, had_errors = self.answer
        assert "ConvertTo-Json" in script
        return output, SimpleNamespace(error=errors), had_errors


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> type[FakeClient]:
    import pypsrp.client

    monkeypatch.setattr(pypsrp.client, "Client", FakeClient)
    return FakeClient


def test_query_passes_the_settings_and_reads_the_last_json_line(fake_client) -> None:
    fake_client.answer = ("Warnung vorab\n" + json.dumps({"os": {"family": "windows"}}), [], False)
    outcome = inv.winrm_query("app01.firma.example", ACCOUNT)
    assert outcome.ok
    assert outcome.payload == {"os": {"family": "windows"}}
    seen = fake_client.seen
    assert (seen["host"], seen["port"], seen["ssl"], seen["auth"]) == (
        "app01.firma.example",
        5986,
        True,
        "negotiate",
    )
    assert seen["read_timeout"] == ACCOUNT.timeout_seconds + 30


@pytest.mark.parametrize(
    ("answer", "reason", "error"),
    [
        (("", ["Access is denied."], True), remote.REASON_ACCESS, "Access is denied."),
        (("", ["Something else"], True), remote.REASON_QUERY, "Something else"),
        (("   ", [], False), remote.REASON_QUERY, "Keine Ausgabe"),
        (("kein json", [], False), remote.REASON_QUERY, "Ausgabe ist kein JSON"),
        (("[1, 2]", [], False), remote.REASON_QUERY, "Ausgabe ist kein Objekt"),
    ],
)
def test_query_names_what_went_wrong(fake_client, answer, reason, error) -> None:
    fake_client.answer = answer
    outcome = inv.winrm_query("app01.firma.example", ACCOUNT)
    assert (outcome.reason, outcome.error) == (reason, error)
    assert "geheim-im-test" not in outcome.error


def test_query_failure_never_shows_the_raw_message(monkeypatch: pytest.MonkeyPatch) -> None:
    import pypsrp.client

    class Broken:
        def __init__(self, *args, **kwargs) -> None:
            raise RuntimeError("Passwort geheim-im-test abgelehnt")

    monkeypatch.setattr(pypsrp.client, "Client", Broken)
    outcome = inv.winrm_query("app01.firma.example", ACCOUNT)
    assert (outcome.reason, outcome.error) == (
        remote.REASON_QUERY,
        "Fehler bei der Abfrage (RuntimeError)",
    )


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("10.0.0.5", True),
        ("::ffff:10.0.0.5", True),  # IPv4 in IPv6
        ("8.8.8.8", False),
        ("127.0.0.1", False),
        ("169.254.1.1", False),
        ("224.0.0.1", False),
        ("0.0.0.0", False),  # noqa: S104 - geprüfter Wert, kein Binden
        ("fe80::1%12", False),
    ],
)
def test_only_private_addresses_are_allowed(address: str, expected: bool) -> None:
    assert net.allowed(address, ()) is expected


def test_extra_networks_open_loopback_on_purpose() -> None:
    assert net.allowed("127.0.0.1", ("127.0.0.1/32",))
    assert not net.allowed("169.254.1.1", ("169.254.0.0/16",))  # Link-Local bleibt zu


def test_check_target_names_unresolvable_and_blocked_hosts() -> None:
    def fails(host: str, port: int) -> list[str]:
        raise OSError("nicht gefunden")

    outcome = inv.check_target("weg.firma.example", ACCOUNT, fails)
    assert outcome is not None
    assert outcome.reason == remote.REASON_UNRESOLVABLE
    empty = inv.check_target("leer.firma.example", ACCOUNT, lambda host, port: [])
    assert empty is not None
    assert empty.reason == remote.REASON_UNRESOLVABLE
    public = inv.check_target("aussen.example", ACCOUNT, lambda host, port: ["8.8.8.8"])
    assert public is not None
    assert (public.reason, public.error) == (
        remote.REASON_BLOCKED,
        "Adresse nicht erlaubt (8.8.8.8)",
    )
    assert inv.check_target("app01.firma.example", ACCOUNT, lambda h, p: ["10.0.0.5"]) is None


def test_remote_errors_show_only_their_first_short_line(fake_client) -> None:
    """Von PowerShell nur die erste Zeile der ersten Meldung, höchstens 120."""
    first = (
        "Der Zugriff auf den Pfad wurde verweigert, weil der Ordner gerade von einem anderen"
        " Prozess gesperrt ist und dieser Text sehr lang wird\n"
        "In Zeile:1 Zeichen:1\n+ & { Get-ChildItem -Path 'D:\\Daten' }"
    )
    fake_client.answer = ("", [first, "zweite Meldung"], True)
    outcome = inv.winrm_query("app01.firma.example", ACCOUNT)
    assert len(outcome.error) <= remote.MAX_REMOTE_LENGTH
    assert outcome.error.startswith("Der Zugriff auf den Pfad wurde verweigert")
    assert outcome.error.endswith("…")
    assert "In Zeile" not in outcome.error
    assert "Get-ChildItem" not in outcome.error
    assert "zweite Meldung" not in outcome.error


def test_the_account_goes_to_the_transport_not_into_the_script(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Konto und Passwort nur an pypsrp, nie als Argument ins Skript."""
    import pypsrp.client

    scripts: list[str] = []

    class Recording(FakeClient):
        def execute_ps(self, script: str):
            scripts.append(script)
            return json.dumps({"os": {}}), SimpleNamespace(error=[]), False

    monkeypatch.setattr(pypsrp.client, "Client", Recording)
    for state in (False, True):
        assert inv.winrm_query("app01.firma.example", ACCOUNT, state=state).ok
        assert Recording.seen["password"] == "geheim-im-test"
    assert scripts
    assert not any("geheim-im-test" in s or ACCOUNT.username in s for s in scripts)
