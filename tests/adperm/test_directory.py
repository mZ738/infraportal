"""AD-Zugriff gegen den Test-Server von ldap3 (MOCK_SYNC): Auflösung und rekursive Gruppen."""

from __future__ import annotations

from datetime import date

import pytest
from ldap3 import MOCK_SYNC, Connection, Server

from infraportal.integrations.ldap.directory import (
    DirectoryError,
    LdapDirectory,
    domain_dn,
    escape_filter,
    sid_filter_value,
)
from infraportal.integrations.ldap.settings import AdSettings

DOMAIN = "firma.example"
BIND = "CN=svc,DC=firma,DC=example"


def _sid(*subs: int) -> bytes:
    return bytes([1, len(subs), 0, 0, 0, 0, 0, 5]) + b"".join(s.to_bytes(4, "little") for s in subs)


def _user(sam: str, given: str, sn: str, **extra) -> dict:
    return {
        "objectClass": ["top", "person", "organizationalPerson", "user"],
        "objectCategory": "person",
        "sAMAccountName": sam,
        "givenName": given,
        "sn": sn,
        "displayName": f"{sn}, {given}",
        **extra,
    }


@pytest.fixture
def directory() -> LdapDirectory:
    server = Server("mock")
    seed = Connection(server, user=BIND, password="geheim", client_strategy=MOCK_SYNC)
    add = seed.strategy.add_entry
    add(BIND, {"userPassword": "geheim", "objectClass": ["top", "user"]})
    add(
        "CN=Max Muster,OU=Benutzer,DC=firma,DC=example",
        _user(
            "mmuster",
            "Max",
            "Muster",
            userAccountControl="514",
            # 100-ns-Schritte seit 1601 bis zum 01.01.2026, 12:00 Uhr (UTC).
            lastLogonTimestamp="134117424000000000",
        ),
    )
    add("CN=Maxi Muster,OU=Benutzer,DC=firma,DC=example", _user("mxmuster", "Maxi", "Muster"))
    add(
        "CN=Erika Beispiel,OU=Benutzer,DC=firma,DC=example", _user("ebeispiel", "Erika", "Beispiel")
    )
    add(
        "CN=Rechner01,OU=Rechner,DC=firma,DC=example",
        {
            "objectClass": ["top", "person", "organizationalPerson", "user", "computer"],
            "sAMAccountName": "RECHNER01$",
        },
    )
    # Ohne objectSid: Ob der Test-Server von ldap3 Binärwerte vergleicht, hängt von der Umgebung
    # ab (unter PowerShell ja, unter Git Bash nicht). Die Suche über die SID prüft dafür
    # test_foreign_principal_is_searched_by_sid am gesendeten Filter.
    add("CN=Fremd Person,OU=Benutzer,DC=fremd,DC=intern", _user("fperson", "Fremd", "Person"))
    add(
        "CN=Gruppe-App-Lesen,OU=Gruppen,DC=firma,DC=example",
        {
            "objectClass": ["top", "group"],
            "sAMAccountName": "Gruppe-App-Lesen",
            "member": [
                "CN=Max Muster,OU=Benutzer,DC=firma,DC=example",
                "CN=Gruppe-Unter,OU=Gruppen,DC=firma,DC=example",
                "CN=Rechner01,OU=Rechner,DC=firma,DC=example",
                "CN=S-1-5-21-1-2-3-1001,CN=ForeignSecurityPrincipals,DC=firma,DC=example",
            ],
        },
    )
    add(
        "CN=Gruppe-Unter,OU=Gruppen,DC=firma,DC=example",
        {
            "objectClass": ["top", "group"],
            "sAMAccountName": "Gruppe-Unter",
            # Kreis zurück zur oberen Gruppe darf nicht endlos laufen.
            "member": [
                "CN=Erika Beispiel,OU=Benutzer,DC=firma,DC=example",
                "CN=Gruppe-App-Lesen,OU=Gruppen,DC=firma,DC=example",
            ],
        },
    )

    def connect(domain: str, global_catalog: bool) -> Connection:
        return Connection(server, user=BIND, password="geheim", client_strategy=MOCK_SYNC)

    settings = AdSettings(bind_user=BIND, bind_password="geheim")
    return LdapDirectory(settings, connect=connect, gc_base="DC=intern")


def test_helpers() -> None:
    assert escape_filter("a*(b)\\") == r"a\2a\28b\29\5c"
    assert domain_dn("Firma.Example.") == "DC=Firma,DC=Example"
    assert sid_filter_value("S-1-5-21-1-2-3-1001") == "".join(
        f"\\{b:02x}" for b in _sid(21, 1, 2, 3, 1001)
    )
    with pytest.raises(ValueError, match="keine SID"):
        sid_filter_value("S-1-x")


def test_resolve_by_account_name(directory: LdapDirectory) -> None:
    result = directory.resolve(" mmuster ", DOMAIN)
    assert result.status == "found"
    assert result.user is not None
    assert result.user.label == "mmuster - Muster, Max"


def test_resolve_by_name_both_orders(directory: LdapDirectory) -> None:
    assert directory.resolve("Erika Beispiel", DOMAIN).user.sam == "ebeispiel"  # type: ignore[union-attr]
    assert directory.resolve("Beispiel, Erika", DOMAIN).user.sam == "ebeispiel"  # type: ignore[union-attr]


def test_resolve_ambiguous_is_never_picked(directory: LdapDirectory) -> None:
    result = directory.resolve("Muster", DOMAIN)
    assert result.status == "ambiguous"
    assert [c.sam for c in result.candidates] == ["mmuster", "mxmuster"]


def test_resolve_not_found(directory: LdapDirectory) -> None:
    assert directory.resolve("niemand", DOMAIN).status == "not_found"


def test_members_recursive_without_computers(directory: LdapDirectory) -> None:
    # Der Test-Server kann objectSid nicht binär vergleichen; die SID-Suche prüft der Test
    # test_foreign_principal_is_searched_by_sid. Rechner (Klasse computer) zählen nicht.
    members = directory.members("Gruppe-App-Lesen", DOMAIN)
    assert [m.sam for m in members] == ["ebeispiel", "mmuster"]
    # Verschachtelte Mitglieder tragen den Weg mit Domäne, direkte nicht (seit 1.24.0).
    assert [m.via for m in members] == ["Gruppe-Unter (firma.example)", ""]


def test_members_carry_the_state_of_their_account(directory: LdapDirectory) -> None:
    """userAccountControl und lastLogonTimestamp; was das AD nicht nennt, bleibt None."""
    erika, max_ = directory.members("Gruppe-App-Lesen", DOMAIN)
    assert (erika.disabled, erika.last_logon) == (None, None)
    assert (max_.disabled, max_.last_logon) == (True, date(2026, 1, 1))


def test_members_by_distinguished_name(directory: LdapDirectory) -> None:
    members = directory.members("CN=Gruppe-Unter,OU=Gruppen,DC=firma,DC=example", DOMAIN)
    assert {m.sam for m in members} == {"ebeispiel", "mmuster"}


def test_foreign_principal_is_searched_by_sid(directory: LdapDirectory) -> None:
    sent: list[tuple[str, str]] = []

    class Recorder:
        def __init__(self) -> None:
            self.entries: list = []

        def search(self, base, search_filter, **_kwargs):
            sent.append((base, search_filter))

    member = "CN=S-1-5-21-1-2-3-1001,CN=ForeignSecurityPrincipals,DC=firma,DC=example"
    assert directory._lookup_member(Recorder(), Recorder(), member) is None
    assert sent == [("DC=intern", f"(objectSid={sid_filter_value('S-1-5-21-1-2-3-1001')})")]


def test_unknown_group_has_no_members(directory: LdapDirectory) -> None:
    assert directory.members("gibt-es-nicht", DOMAIN) == []


def test_not_configured_without_bind_user() -> None:
    with pytest.raises(DirectoryError, match="nicht eingerichtet"):
        LdapDirectory(AdSettings()).check(DOMAIN)


def test_unresolved_foreign_member_keeps_its_sid(directory: LdapDirectory) -> None:
    """Ein Mitglied aus einer anderen Domäne, das sich nicht nachschlagen lässt, zählt mit der SID
    aus seinem Namen (Zugang zur AD-Anmeldung, 1.19.0)."""
    sids = directory.member_sids("Gruppe-App-Lesen", DOMAIN)
    assert "S-1-5-21-1-2-3-1001" in sids


# --- Gruppen eines Benutzers (Anwendung AD-Vergleich, seit 3.20.0) -----------------------------


def test_groups_of_a_user_direct_and_inherited(directory: LdapDirectory) -> None:
    found = directory.user_groups("mmuster", DOMAIN)
    assert found is not None
    assert (found.user.sam, found.domain, found.truncated) == ("mmuster", DOMAIN, False)
    groups = {group.name: group for group in found.groups}
    # Direkt in Gruppe-App-Lesen; Gruppe-Unter enthält Gruppe-App-Lesen (Kreis),
    # also geerbt über diese.
    assert set(groups) == {"Gruppe-App-Lesen", "Gruppe-Unter"}
    assert not groups["Gruppe-App-Lesen"].indirect
    assert groups["Gruppe-Unter"].indirect
    assert groups["Gruppe-Unter"].via == "Gruppe-App-Lesen"
    assert groups["Gruppe-App-Lesen"].domain == DOMAIN


def test_groups_of_a_user_follow_the_chain_without_looping(directory: LdapDirectory) -> None:
    found = directory.user_groups("ebeispiel", DOMAIN)
    assert found is not None
    groups = {group.name: group.via for group in found.groups}
    assert groups == {"Gruppe-Unter": "", "Gruppe-App-Lesen": "Gruppe-Unter"}


def test_unknown_account_has_no_groups(directory: LdapDirectory) -> None:
    assert directory.user_groups("gibt-es-nicht", DOMAIN) is None
    assert directory.user_groups("a*(b)", DOMAIN) is None
    lonely = directory.user_groups("mxmuster", DOMAIN)
    assert lonely is not None
    assert lonely.groups == ()


def test_search_users_for_suggestions(directory: LdapDirectory) -> None:
    assert [u.sam for u in directory.search_users("m", DOMAIN)] == ["mmuster", "mxmuster"]
    # Die Grenze gilt schon im AD; welcher der Treffer kommt, bestimmt der Server.
    (limited,) = directory.search_users("Muster", DOMAIN, limit=1)
    assert limited.sam in {"mmuster", "mxmuster"}
    assert [u.sam for u in directory.search_users("Erika Beis", DOMAIN)] == ["ebeispiel"]
    assert [u.label for u in directory.search_users("ebei", DOMAIN)] == [
        "ebeispiel - Beispiel, Erika"
    ]
    # Rechner und Unbekanntes kommen nicht, Sonderzeichen sind maskiert.
    assert directory.search_users("RECHNER", DOMAIN) == []
    assert directory.search_users("*", DOMAIN) == []
    assert directory.search_users("  ", DOMAIN) == []


# --- Gruppen suchen (AD-Vergleich, Reiter „Gruppen“, seit 3.22.0) ------------------------------


def test_search_groups_for_suggestions(directory: LdapDirectory) -> None:
    found = directory.search_groups("gruppe-", DOMAIN)
    assert [(group.name, group.domain) for group in found] == [
        ("Gruppe-App-Lesen", DOMAIN),
        ("Gruppe-Unter", DOMAIN),
    ]
    assert [group.name for group in directory.search_groups("Gruppe-App", DOMAIN)] == [
        "Gruppe-App-Lesen"
    ]
    assert len(directory.search_groups("Gruppe-", DOMAIN, limit=1)) == 1
    # Benutzer und Unbekanntes kommen nicht, Sonderzeichen sind maskiert.
    assert directory.search_groups("mmuster", DOMAIN) == []
    assert directory.search_groups("*", DOMAIN) == []
    assert directory.search_groups("  ", DOMAIN) == []


def test_find_group_by_exact_name(directory: LdapDirectory) -> None:
    found = directory.find_group(" gruppe-app-lesen ", DOMAIN)
    assert found is not None
    assert (found.name, found.domain, found.indirect) == ("Gruppe-App-Lesen", DOMAIN, False)
    # Nur der genaue Name; ein Anfang oder ein Platzhalter genügt nicht.
    assert directory.find_group("Gruppe-App", DOMAIN) is None
    assert directory.find_group("Gruppe-*", DOMAIN) is None
    assert directory.find_group("", DOMAIN) is None
    assert directory.find_group("mmuster", DOMAIN) is None
