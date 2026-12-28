"""Seit 3.41.0: Dienstkonten aus dem AD - Sonderwerte, Stufen des Kennwortablaufs, Auswahl."""

from __future__ import annotations

from datetime import UTC, date, timedelta

import pytest

from infraportal.licenses.ad import NEVER, AdAccounts, AdSourceError, filetime, to_found
from infraportal.licenses.config import LicenseSettings, ou_dn

from .fake import DOMAIN, FakeDirectory, account, days

OU = ((DOMAIN, ("Dienste", "Konten")),)


def read(directory: FakeDirectory, **extra) -> dict:
    settings = LicenseSettings(ad_ous=OU, **extra)
    accounts, notes = AdAccounts(directory.open, settings).read()
    return {a.sam: a for a in accounts} | {"_notes": notes}


def test_filetime_special_values() -> None:
    assert filetime("0") is None
    assert filetime(str(NEVER)) is None
    assert filetime("kaputt") is None
    assert filetime(None) is None
    moment = filetime(str(116444736000000000))  # 1970-01-01
    assert moment is not None
    assert moment.year == 1970
    assert moment.tzinfo == UTC


def test_ou_path_becomes_a_distinguished_name() -> None:
    assert ou_dn(DOMAIN, ("Dienste", "Konten")) == "OU=Konten,OU=Dienste,DC=firma,DC=example"


def test_account_and_password_expiry_with_special_values() -> None:
    directory = FakeDirectory()
    directory.add(account("svc_ok", account_expires=days(100), password_expires=days(20)))
    directory.add(account("svc_never", account_expires=0, password_expires=NEVER))
    directory.add(account("svc_change", password_expires=0))
    directory.add(account("svc_noexp", uac=0x200 | 0x10000, password_expires=days(5)))
    directory.add(account("svc_off", uac=0x202, password_expires=days(3)))
    found = read(directory)
    assert found["svc_ok"].account_expires.date() == days(100).date()
    assert found["svc_ok"].password_expires.date() == days(20).date()
    assert found["svc_never"].account_expires is None
    assert found["svc_never"].password_expires is None
    assert "nie" in found["svc_never"].password_note
    assert found["svc_change"].password_expires is None
    assert "nächsten Anmeldung" in found["svc_change"].password_note
    # DONT_EXPIRE_PASSWORD geht vor dem berechneten Wert.
    assert found["svc_noexp"].password_expires is None
    assert found["svc_off"].disabled


def test_gmsa_only_counts_the_account_expiry() -> None:
    directory = FakeDirectory()
    directory.add(
        account("gmsa_web$", gmsa=True, account_expires=days(30), password_expires=days(2))
    )
    found = read(directory)["gmsa_web$"]
    assert found.gmsa
    assert found.password_expires is None
    assert "gMSA" in found.password_note
    credential = to_found([found], UTC)[0]
    assert credential.expires_on == days(30).date()
    assert "gMSA" in credential.service


def test_missing_computed_attribute_is_read_per_account() -> None:
    directory = FakeDirectory()
    dn = directory.add(account("svc_base", password_expires=days(40), computed_on_subtree=False))
    found = read(directory)
    assert found["svc_base"].password_expires.date() == days(40).date()
    assert (dn, "(objectClass=*)", "base") in directory.calls
    assert any("einzeln nachgelesen" in note for note in found["_notes"])


def test_without_computed_attribute_the_policy_is_used() -> None:
    directory = FakeDirectory(max_pwd_age_days=90)
    last = days(-80)
    directory.add(account("svc_calc", pwd_last_set=last, computed_on_subtree=False))
    found = read(directory, ad_base_reads=0)["svc_calc"]
    assert found.password_expires == last + timedelta(days=90)
    assert "berechnet" in found.password_note
    # Keine Richtlinie: kein Ablauf.
    directory = FakeDirectory(max_pwd_age_days=0)
    directory.add(account("svc_calc", pwd_last_set=last, computed_on_subtree=False))
    assert read(directory, ad_base_reads=0)["svc_calc"].password_expires is None


def test_groups_nested_and_patterns_select_accounts() -> None:
    directory = FakeDirectory()
    inner = directory.add(account("svc_inner", ou="OU=Andere", password_expires=days(9)))
    outer = directory.add(account("svc_outer", ou="OU=Andere", password_expires=days(10)))
    directory.add(account("svc_pattern", ou="OU=Weit", password_expires=days(11)))
    directory.add(account("mensch", ou="OU=Weit", password_expires=days(11)))
    nested = directory.group("Gruppe-Unter", [inner])
    directory.group("Gruppe-Dienste", [outer, nested])
    settings = LicenseSettings(
        ad_groups=((DOMAIN, "Gruppe-Dienste"),), ad_patterns=((DOMAIN, "svc_p*"),)
    )
    accounts, _ = AdAccounts(directory.open, settings).read()
    assert sorted(a.sam for a in accounts) == ["svc_inner", "svc_outer", "svc_pattern"]


def test_unknown_group_is_a_note_not_an_error() -> None:
    directory = FakeDirectory()
    _, notes = AdAccounts(
        directory.open, LicenseSettings(ad_groups=((DOMAIN, "Gruppe-Fehlt"),))
    ).read()
    assert any("nicht gefunden" in note for note in notes)


def test_unreachable_ad_raises() -> None:
    directory = FakeDirectory()
    directory.fail = True
    with pytest.raises(AdSourceError, match="nicht erreichbar"):
        AdAccounts(directory.open, LicenseSettings(ad_ous=OU)).read()


def test_found_credential_takes_the_earlier_expiry() -> None:
    directory = FakeDirectory()
    directory.add(
        account("svc_a", account_expires=days(10), password_expires=days(50), display="Dienst A")
    )
    found = to_found([read(directory)["svc_a"]], UTC)
    item = found[0]
    assert item.source_key == "firma.example\\svc_a"
    assert item.expires_on == days(10).date()
    assert item.detail.startswith("Konto läuft ab")
    assert item.owner == "Dienst A"
    assert isinstance(item.expires_on, date)


def test_accounts_of_the_connections_in_every_format() -> None:
    """Vollständig aus dem AD: Konten der Anbindungen, soweit im AD auffindbar."""
    directory = FakeDirectory()
    directory.add(
        account(
            "svc_ldap", ou="OU=Technik", upn="svc_ldap@firma.example", password_expires=days(30)
        )
    )
    directory.add(account("svc_inv", ou="OU=Technik", password_expires=days(31)))
    directory.add(account("svc_soft", ou="OU=Technik", password_expires=days(32)))
    directory.add(account("svc_ok", password_expires=days(20)))
    settings = LicenseSettings(ad_ous=OU)
    accounts, notes = AdAccounts(directory.open, settings).read(
        (
            ("AD-Zugang", "svc_ldap@firma.example"),
            ("Windows-Server", r"FIRMA\svc_inv"),
            ("Software-Freigaben", "svc_soft"),
            ("Mailserver", "noreply@mail.example"),
            ("Zweites", "svc_ok"),
        ),
        (DOMAIN,),
    )
    found = {a.sam: a for a in accounts}
    assert found["svc_ldap"].connections == ("AD-Zugang",)
    assert found["svc_inv"].connections == ("Windows-Server",)
    assert found["svc_soft"].connections == ("Software-Freigaben",)
    # Schon als Dienstkonto in der OU: nur einmal, mit der Anbindung.
    assert sorted(a.sam for a in accounts).count("svc_ok") == 1
    assert found["svc_ok"].connections == ("Zweites",)
    assert "Anbindung Mailserver: nicht im AD gefunden" in notes
    credential = {c.name: c for c in to_found(accounts, UTC)}["svc_ldap"]
    assert credential.service.endswith("; Anbindung AD-Zugang")
    assert credential.expires_on == days(30).date()


def test_ambiguous_connection_account_is_not_taken() -> None:
    directory = FakeDirectory()
    directory.add(account("svc_x", ou="OU=A"))
    directory.add(account("svc_x2", ou="OU=B", upn="svc_x@firma.example"))
    accounts, notes = AdAccounts(directory.open, LicenseSettings()).read(
        (("AD-Zugang", "svc_x@firma.example"),), ()
    )
    assert accounts == []
    assert any("mehrdeutig" in note for note in notes)


def test_connection_without_known_domain_is_a_note() -> None:
    directory = FakeDirectory()
    accounts, notes = AdAccounts(directory.open, LicenseSettings()).read(
        (("Windows-Server", r"FIRMA\svc_inv"),), ()
    )
    assert accounts == []
    assert notes == ["Anbindung Windows-Server: nicht im AD gefunden (keine Domäne bekannt)"]
