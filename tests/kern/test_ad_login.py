"""Anmeldung am Portal mit dem AD-Konto (seit 1.18.0), gegen ein nachgebautes AD."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from infraportal.adauth import RECHECK_PAUSE_SECONDS, AdIdentity, AdLogin
from infraportal.adlogin_settings import AdLoginSettings
from infraportal.audit import AuditLog
from infraportal.config import load_settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.integrations.ldap.directory import DirectoryError
from infraportal.integrations.ldap.settings import AdSettings
from infraportal.repository import Repository
from infraportal.runtime_settings import resolve_settings
from infraportal.web import create_app

from ..conftest import TEST_PASSWORD, base_env, csrf_from, login

AD_PW = "windows-passwort-123"
SID_ALICE = "S-1-5-21-1-2-3-1101"
SID_BOB = "S-1-5-21-1-2-3-1102"


class FakeAd:
    """Zwei Konten in firma.test; nur alice ist in der Zugangsgruppe."""

    def __init__(self) -> None:
        self.accounts = {
            "alice": (AdIdentity(SID_ALICE, "alice", "firma.test", "Alice A"), True),
            "bob": (AdIdentity(SID_BOB, "bob", "firma.test", "Bob B"), True),
        }
        self.group = {SID_ALICE}
        self.reachable = True
        self.binds: list[str] = []
        self.now = 1000.0

    def bind_as(self, domain: str, name: str, password: str) -> None:
        from infraportal import adauth

        if not self.reachable:
            raise DirectoryError("weg")
        self.binds.append(name)
        if password != AD_PW:
            raise adauth._BindRejectedError("invalidCredentials, data 52e")

    lookup_override = None

    def lookup(self, domain: str, search: str):
        if self.lookup_override is not None:
            return self.lookup_override(domain, search)
        if not self.reachable:
            raise DirectoryError("weg")
        for sam, found in self.accounts.items():
            if f"={sam}" in search or f"={sam}@" in search or found[0].sid in search:
                return found
        if "objectSid" in search:
            # Filter mit Binärwert: nach SID der Konten suchen.
            from infraportal.integrations.ldap.directory import sid_filter_value

            for found in self.accounts.values():
                if sid_filter_value(found[0].sid) in search:
                    return found
        return None

    by_name: ClassVar[dict[str, set[str]]] = {}
    unreadable: ClassVar[set[str]] = set()

    def member_sids(self, name: str, domain: str) -> frozenset[str]:
        if not self.reachable or name in self.unreadable:
            raise DirectoryError("weg")
        return frozenset(self.by_name.get(name, self.group))


def ad_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        **base_env(tmp_path),
        "AD_BIND_USER": "svc@firma.test",
        "AD_BIND_PASSWORD": "dienstkonto-passwort",
        "AUTH_AD_ENABLED": "true",
        "AUTH_AD_DOMAINS": "firma.test",
        "AUTH_AD_REQUIRE_GROUP": "firma.test\\Portal-Zugang",
        **extra,
    }


def portal(env: dict[str, str], fake: FakeAd) -> TestClient:
    settings = load_settings(env)
    ad = AdLogin(
        settings.ad_login,
        settings.ad,
        directory=fake,  # type: ignore[arg-type]
        bind_as=fake.bind_as,
        lookup=fake.lookup,
        netbios_names={"FIRMA": "firma.test"},
        clock=lambda: fake.now,
    )
    app = create_app(settings, start_scheduler=False, ad_login=ad)
    return TestClient(app, base_url="https://portal.example.test")


@pytest.fixture
def fake() -> FakeAd:
    return FakeAd()


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return ad_env(tmp_path)


@pytest.fixture
def client(env: dict[str, str], fake: FakeAd) -> Iterator[TestClient]:
    with portal(env, fake) as c:
        yield c


def repo(env: dict[str, str]) -> Repository:
    return Repository(Database(Path(env["DATABASE_PATH"])))


def sign_in(client: TestClient, name: str, password: str):
    page = client.get("/login")
    return client.post(
        "/login",
        data={"username": name, "password": password, "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )


def test_first_ad_login_creates_user_without_rights(
    client: TestClient, env: dict[str, str]
) -> None:
    assert "Mit dem AD-Konto" in client.get("/login").text
    done = sign_in(client, "alice@firma.test", AD_PW)
    assert done.status_code == 303
    row = next(r for r in repo(env).user_rows() if r.username == "alice")
    assert row.role == "user"
    assert row.app_roles == ()
    assert row.ad_label == "firma.test\\alice"
    # Keine Anwendung sichtbar, Konto-Seite ohne Passwortformular.
    account = client.get("/account").text
    assert "Angemeldet mit dem AD-Konto" in account
    assert 'action="/account/password"' not in account


def test_netbios_name_and_second_login_reuse_user(client: TestClient, env: dict[str, str]) -> None:
    assert sign_in(client, "FIRMA\\alice", AD_PW).status_code == 303
    client.cookies.clear()
    assert sign_in(client, "alice@firma.test", AD_PW).status_code == 303
    assert [r.username for r in repo(env).user_rows()].count("alice") == 1


def test_wrong_password_and_throttle(client: TestClient, fake: FakeAd) -> None:
    for _ in range(3):
        refused = sign_in(client, "alice@firma.test", "falsch")
        assert refused.status_code == 401
        assert "Passwort falsch oder kein Zugang" in refused.text
    sign_in(client, "alice@firma.test", "falsch")
    # Der vierte Versuch erreicht das AD nicht mehr (Kontosperre im AD schützen).
    assert len(fake.binds) == 3


def test_not_in_group_is_refused(client: TestClient, env: dict[str, str]) -> None:
    refused = sign_in(client, "bob@firma.test", AD_PW)
    assert refused.status_code == 401
    assert "bob" not in [r.username for r in repo(env).user_rows()]


def test_existing_user_with_ad_account_is_linked_and_keeps_roles(
    client: TestClient, env: dict[str, str]
) -> None:
    r = repo(env)
    r.create_user("alice.portal", "ein-langes-lokales-passwort", "user", apps=["firewall"])
    r.set_ad_account("alice.portal", "ALICE")
    assert sign_in(client, "alice@firma.test", AD_PW).status_code == 303
    row = next(x for x in r.user_rows() if x.username == "alice.portal")
    assert row.ad_label == "firma.test\\ALICE"
    assert row.role_for("firewall") == "user"
    assert "alice" not in [x.username for x in r.user_rows()]


def test_disabled_portal_user_cannot_use_ad(client: TestClient, env: dict[str, str]) -> None:
    assert sign_in(client, "alice@firma.test", AD_PW).status_code == 303
    repo(env).set_disabled("alice", True)
    client.cookies.clear()
    refused = sign_in(client, "alice@firma.test", AD_PW)
    assert "Das Konto ist gesperrt" in refused.text


def test_local_login_only_for_admins(tmp_path: Path, fake: FakeAd) -> None:
    env = ad_env(tmp_path, AUTH_AD_DOMAINS="firma.test,tochter.test")
    with portal(env, fake) as client:
        repo(env).create_user("lokal", "ein-langes-lokales-passwort", "user")
        refused = sign_in(client, "lokal", "ein-langes-lokales-passwort")
        assert refused.status_code == 401
        assert "Bitte mit dem AD-Konto anmelden" in refused.text
        assert login(client).status_code == 303  # der lokale Admin bleibt der Notzugang


# --- Ohne Domäne bei genau einer erlaubten (1.18.1) -------------------------------------------


def test_plain_name_uses_ad_with_single_domain(
    client: TestClient, env: dict[str, str], fake: FakeAd
) -> None:
    assert "Windows-Kontoname" in client.get("/login").text
    assert sign_in(client, "alice", AD_PW).status_code == 303
    assert fake.binds == ["alice@firma.test"]
    assert "alice" in repo(env).list_users()


def test_plain_name_of_local_admin_stays_local(client: TestClient, fake: FakeAd) -> None:
    assert login(client).status_code == 303
    assert fake.binds == []


def test_plain_name_of_local_non_admin_goes_to_ad(
    client: TestClient, env: dict[str, str], fake: FakeAd
) -> None:
    """Lokal darf es sich nicht anmelden (nur Admins), also entscheidet das AD."""
    repo(env).create_user("lokal", "ein-langes-lokales-passwort", "user")
    refused = sign_in(client, "lokal", "ein-langes-lokales-passwort")
    assert refused.status_code == 401
    assert fake.binds == ["lokal@firma.test"]


def test_plain_name_stays_local_with_several_domains(tmp_path: Path, fake: FakeAd) -> None:
    env = ad_env(tmp_path, AUTH_AD_DOMAINS="firma.test,tochter.test")
    with portal(env, fake) as client:
        refused = sign_in(client, "alice", AD_PW)
        assert "Anmeldung abgelehnt: Name oder Passwort falsch oder kein Zugang." in refused.text
        assert "Windows-Kontoname" not in client.get("/login").text
    assert fake.binds == []


def test_upn_search_also_matches_account_name() -> None:
    from infraportal.adauth import parse_login_name
    from infraportal.adlogin_settings import AdLoginSettings

    settings = AdLoginSettings(enabled=True, domains=("firma.test",))
    domain, bind, search = parse_login_name("Alice@firma.test", settings, lambda _p: None)
    assert (domain, bind) == ("firma.test", "Alice@firma.test")
    assert "(sAMAccountName=Alice)" in search
    assert "(userPrincipalName=Alice@firma.test)" in search


def test_throttle_counts_plain_and_upn_together(client: TestClient, fake: FakeAd) -> None:
    for name in ("alice", "alice@firma.test", "FIRMA\\alice"):
        sign_in(client, name, "falsch")
    sign_in(client, "ALICE", "falsch")
    assert len(fake.binds) == 3


def test_local_login_for_all_when_set(tmp_path: Path, fake: FakeAd) -> None:
    env = ad_env(tmp_path, AUTH_LOCAL_LOGIN="all")
    with portal(env, fake) as client:
        repo(env).create_user("lokal", "ein-langes-lokales-passwort", "user")
        assert sign_in(client, "lokal", "ein-langes-lokales-passwort").status_code == 303


def test_unknown_domain_is_a_local_name(client: TestClient) -> None:
    refused = sign_in(client, "alice@andere.test", AD_PW)
    assert "Anmeldung abgelehnt: Name oder Passwort falsch oder kein Zugang." in refused.text


def test_ad_unreachable(client: TestClient, fake: FakeAd) -> None:
    fake.reachable = False
    refused = sign_in(client, "alice@firma.test", AD_PW)
    assert "nicht erreichbar" in refused.text
    assert login(client).status_code == 303


def age_ad_check(env: dict[str, str], minutes: int) -> None:
    old = to_db_timestamp(utc_now() - timedelta(minutes=minutes))
    with Database(Path(env["DATABASE_PATH"])).transaction() as conn:
        conn.execute(
            "UPDATE sessions SET ad_checked_at = ? WHERE ad_checked_at IS NOT NULL", (old,)
        )


def test_recheck_ends_session_when_removed_from_group(
    client: TestClient, env: dict[str, str], fake: FakeAd
) -> None:
    sign_in(client, "alice@firma.test", AD_PW)
    assert client.get("/account").status_code == 200
    fake.group = {SID_BOB}  # alice ist nicht mehr Mitglied
    fake.now += 400  # Gruppenmitglieder liegen 5 Minuten im Speicher
    age_ad_check(env, 5)
    assert client.get("/account").status_code == 200  # noch innerhalb von 15 Minuten
    age_ad_check(env, 20)
    gone = client.get("/account", follow_redirects=False)
    assert gone.headers["location"].startswith("/login")


def test_recheck_keeps_session_when_ad_unreachable(
    client: TestClient, env: dict[str, str], fake: FakeAd
) -> None:
    sign_in(client, "alice@firma.test", AD_PW)
    fake.reachable = False
    age_ad_check(env, 20)
    assert client.get("/account").status_code == 200
    fake.reachable = True
    fake.accounts["alice"] = (fake.accounts["alice"][0], False)  # im AD deaktiviert
    age_ad_check(env, 20)
    # Seit 3.71.0: Nach dem Ausfall fragt das Portal die Domäne erst nach der Pause wieder.
    assert client.get("/account").status_code == 200
    fake.now += RECHECK_PAUSE_SECONDS + 1
    assert client.get("/account", follow_redirects=False).headers["location"].startswith("/login")


def test_ad_settings_only_in_portal(tmp_path: Path) -> None:
    env = ad_env(tmp_path)
    settings, _ = resolve_settings(env)  # erster Start: einmalige Übernahme
    assert settings.ad_login.enabled is True
    # Danach zählt die Umgebung für AUTH_AD_* nicht mehr.
    settings, _ = resolve_settings({**env, "AUTH_AD_ENABLED": "false"})
    assert settings.ad_login.enabled is True


def test_admin_can_enable_ad_in_portal(tmp_path: Path) -> None:
    from infraportal.host import PortalHost

    env = {
        **base_env(tmp_path),
        "AD_BIND_USER": "svc@firma.test",
        "AD_BIND_PASSWORD": "dienstkonto-passwort",
    }
    with TestClient(
        PortalHost(env, start_scheduler=False), base_url="https://portal.example.test"
    ) as client:
        assert login(client, "admin", TEST_PASSWORD).status_code == 303
        page = client.get("/admin/settings?app=sicherheit")
        assert 'id="AUTH_LOCAL_LOGIN"' in page.text
        missing = client.post(
            "/admin/settings",
            data={
                "csrf_token": csrf_from(page.text),
                "app": "sicherheit",
                "AUTH_AD_ENABLED": "true",
            },
            follow_redirects=False,
        )
        assert missing.status_code == 400
        assert "AUTH_AD_DOMAINS" in missing.text
        page = client.get("/admin/settings")
        done = client.post(
            "/admin/settings",
            data={
                "csrf_token": csrf_from(page.text),
                "app": "sicherheit",
                "AUTH_AD_ENABLED": "true",
                "AUTH_AD_DOMAINS": "firma.test",
                "AUTH_AD_REQUIRE_GROUP": "firma.test\\Portal-Zugang",
            },
            follow_redirects=False,
        )
        assert done.status_code == 303
        settings, problem = resolve_settings(env)
        assert problem is None
        assert settings.ad_login.enabled is True
        assert settings.ad_login.local_login == "admins_only"


# --- Funde des Sicherheits-Reviews ------------------------------------------------------------


def test_no_link_by_name_with_several_domains(tmp_path: Path, fake: FakeAd) -> None:
    """Fund A: ad_account kennt keine Domäne; bei mehreren Domänen wäre es nicht eindeutig."""
    env = ad_env(tmp_path, AUTH_AD_DOMAINS="firma.test,tochter.test")
    with portal(env, fake) as client:
        r = repo(env)
        r.create_user("chef", "ein-langes-lokales-passwort", "admin")
        r.set_ad_account("chef", "alice")
        assert sign_in(client, "alice@firma.test", AD_PW).status_code == 303
        chef = next(x for x in r.user_rows() if x.username == "chef")
        assert chef.ad_label == ""
        assert next(x for x in r.user_rows() if x.username == "alice").role == "user"


def test_disabled_user_is_not_linked(client: TestClient, env: dict[str, str]) -> None:
    r = repo(env)
    r.create_user("alt", "ein-langes-lokales-passwort", "user")
    r.set_ad_account("alt", "alice")
    r.set_disabled("alt", True)
    sign_in(client, "alice@firma.test", AD_PW)
    assert next(x for x in r.user_rows() if x.username == "alt").ad_label == ""


def test_ad_user_keeps_ad_account(client: TestClient, env: dict[str, str]) -> None:
    """Seit 1.25.1: Das AD-Konto eines AD-Benutzers lässt sich nicht ändern."""
    sign_in(client, "alice@firma.test", AD_PW)
    r = repo(env)
    with pytest.raises(ValueError, match="AD-Konto lässt sich nicht ändern"):
        r.set_ad_account("alice", "anders")
    with pytest.raises(ValueError, match="AD-Konto lässt sich nicht ändern"):
        r.set_ad_account("alice", "")
    r.set_ad_account("alice", "ALICE")  # gleiches Konto, andere Schreibweise: unschädlich
    row = next(x for x in r.user_rows() if x.username == "alice")
    assert row.ad_label.endswith("\\ALICE")
    assert row.ad_account == "ALICE"


def test_ad_user_has_no_portal_password(client: TestClient, env: dict[str, str]) -> None:
    """Seit 1.25.1: kein Passwort und keine Passwortänderung für AD-Benutzer."""
    sign_in(client, "alice@firma.test", AD_PW)
    r = repo(env)
    with pytest.raises(ValueError, match="kein Portal-Passwort"):
        r.set_password("alice", "ein-langes-neues-passwort")
    with pytest.raises(ValueError, match="kein Portal-Passwort"):
        r.set_must_change_password("alice", True)
    r.set_must_change_password("alice", False)  # aufheben geht
    assert not next(x for x in r.user_rows() if x.username == "alice").must_change_password


def test_admin_list_hides_password_and_ad_account_for_ad_user(
    client: TestClient, env: dict[str, str], fake: FakeAd
) -> None:
    sign_in(client, "alice@firma.test", AD_PW)
    with portal(env, fake) as admin:
        assert sign_in(admin, "admin", TEST_PASSWORD).status_code == 303
        page = admin.get("/admin/users?q=alice").text
    entry = page.split('name="username" value="alice"', 1)[1].split("</details>", 1)[0]
    assert 'action="/admin/users/password"' not in entry
    assert 'action="/admin/users/must-change"' not in entry
    assert 'name="ad_account"' not in entry
    assert "firma.test" + chr(92) + "alice" in page


def test_empty_group_keeps_sessions(client: TestClient, env: dict[str, str], fake: FakeAd) -> None:
    """Fund C: Eine leere Antwort kann ein Suchfehler sein und beendet keine Sitzung."""
    sign_in(client, "alice@firma.test", AD_PW)
    fake.group = set()
    fake.now += 400
    age_ad_check(env, 20)
    assert client.get("/account").status_code == 200


def test_ad_errors_do_not_break_pages(
    client: TestClient, env: dict[str, str], fake: FakeAd
) -> None:
    """Fund B: Fehler der LDAP-Bibliothek gelten als „nicht erreichbar“, nicht als Absturz."""
    from ldap3.core.exceptions import LDAPSocketReceiveError

    sign_in(client, "alice@firma.test", AD_PW)

    def broken(domain: str, search: str):
        raise LDAPSocketReceiveError("timeout")

    fake.lookup_override = broken
    age_ad_check(env, 20)
    assert client.get("/account").status_code == 200


def test_throttle_counts_one_account_however_written(client: TestClient, fake: FakeAd) -> None:
    """Fund D: Schreibweisen desselben Kontos zählen gemeinsam."""
    for name in ("FIRMA\\alice", "FIRMA \\alice", "firma\\ALICE"):
        sign_in(client, name, "falsch")
    sign_in(client, "FIRMA\\alice", "falsch")
    assert len(fake.binds) == 3


def test_concurrent_first_login_reuses_winner(env: dict[str, str], client: TestClient) -> None:
    """Fund E: Hat eine gleichzeitige Erstanmeldung die SID schon vergeben, gilt deren Benutzer."""
    r = repo(env)
    r.create_user("sieger", "ein-langes-lokales-passwort", "user")
    with Database(Path(env["DATABASE_PATH"])).transaction() as conn:
        conn.execute("UPDATE users SET ad_sid = ? WHERE username = 'sieger'", (SID_ALICE,))
    row = r._create_ad_user(SID_ALICE, "alice", "firma.test")
    assert row["username"] == "sieger"
    assert "alice" not in r.list_users()


# --- Ohne Anwendung (1.18.1) -----------------------------------------------------------------


def test_home_without_apps_explains(client: TestClient) -> None:
    sign_in(client, "alice@firma.test", AD_PW)
    home = client.get("/")
    assert home.status_code == 200
    assert "Noch keine Anwendung freigeschaltet" in home.text
    assert "mit deinem AD-Konto verbunden" in home.text


def test_login_with_next_app_without_rights_lands_on_home(client: TestClient) -> None:
    page = client.get("/login?next=/certmanager/")
    done = client.post(
        "/login",
        data={
            "username": "alice@firma.test",
            "password": AD_PW,
            "csrf_token": csrf_from(page.text),
            "next": "/certmanager/",
        },
        follow_redirects=False,
    )
    # Seit 4.10.0 führt die erste Anmeldung eines neuen Kontos in den Einrichtungs-Dialog,
    # auch mit dem AD-Konto. Das Ziel ohne Recht ist verworfen: Danach folgt die Startseite.
    assert done.headers["location"] == "/account/setup/welcome"
    assert '<a class="button" href="/">Später</a>' in client.get("/account/setup/design").text
    denied = client.get("/certmanager/")
    assert denied.status_code == 403
    assert "Kein Zugriff auf Zertifikatsinventar" in denied.text


# --- SID in Textform (1.20.1) ----------------------------------------------------------------


def _sid_bytes(*subs: int) -> bytes:
    return bytes([1, len(subs), 0, 0, 0, 0, 0, 5]) + b"".join(s.to_bytes(4, "little") for s in subs)


def test_sid_text_forms() -> None:
    from infraportal.integrations.ldap.sid import sid_text

    raw = _sid_bytes(21, 1, 2, 3, 1101)
    assert sid_text(raw) == SID_ALICE
    assert sid_text(str(raw)) == SID_ALICE  # so stand es bis 1.20.0 in der Datenbank
    assert sid_text(SID_ALICE) == SID_ALICE
    for broken in ("", "kaputt", "b'\x01'", "b'abc", raw[:-1], 1101, None):
        assert sid_text(broken) == ""


def test_entry_sid_reads_raw_bytes() -> None:
    """ldap3 ohne Schema: formatierter Wert je nach Umgebung Text oder Bytes, roh immer Bytes."""
    from types import SimpleNamespace

    from infraportal.integrations.ldap.sid import entry_sid

    entry = SimpleNamespace(
        entry_raw_attributes={"objectSid": [_sid_bytes(21, 1, 2, 3, 1101)]},
        entry_attributes_as_dict={"objectSid": ["\x01\x05 unlesbar"]},
    )
    assert entry_sid(entry) == SID_ALICE
    assert entry_sid(object()) == ""


def test_recheck_with_unusable_sid_keeps_page_working(
    client: TestClient, env: dict[str, str]
) -> None:
    """Nachprüfung mit gespeicherter b'…'-SID ergab HTTP 500."""
    sign_in(client, "alice@firma.test", AD_PW)
    with Database(Path(env["DATABASE_PATH"])).transaction() as conn:
        conn.execute("UPDATE users SET ad_sid = 'keine-sid' WHERE ad_sid = ?", (SID_ALICE,))
    age_ad_check(env, 20)
    assert client.get("/account").status_code == 200
    assert client.get("/").status_code == 200


def test_legacy_sid_is_repaired_on_start(
    client: TestClient, env: dict[str, str], fake: FakeAd
) -> None:
    sign_in(client, "alice@firma.test", AD_PW)
    users_before = repo(env).list_users()
    legacy = str(_sid_bytes(21, 1, 2, 3, 1101))
    database = Database(Path(env["DATABASE_PATH"]))
    with database.transaction() as conn:
        conn.execute("UPDATE users SET ad_sid = ? WHERE ad_sid = ?", (legacy, SID_ALICE))
    database.migrate()  # läuft bei jedem Start
    with database.connect() as conn:
        stored = conn.execute("SELECT ad_sid FROM users WHERE ad_sid IS NOT NULL").fetchall()
    assert [row[0] for row in stored] == [SID_ALICE]
    database.migrate()  # zweiter Lauf ändert nichts
    # Nachprüfung und erneute Anmeldung finden dasselbe Konto.
    age_ad_check(env, 20)
    assert client.get("/account").status_code == 200
    client.cookies.clear()  # neue Anmeldung
    sign_in(client, "alice@firma.test", AD_PW)
    assert repo(env).list_users() == users_before


def test_favicon_without_login(client: TestClient) -> None:
    moved = client.get("/favicon.ico", follow_redirects=False)
    assert moved.status_code == 308
    icon = client.get(moved.headers["location"])
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")
    assert "/-/static/favicon.svg" in client.get("/login").text


# --- Name aus dem AD (1.21.0) ----------------------------------------------------------------


def test_person_name() -> None:
    from infraportal.adauth import person_name

    assert person_name("Erika", "Muster", "Muster, Erika (IT)") == "Erika Muster"
    assert person_name("", "Muster", "Muster, Erika") == "Muster, Erika"
    assert person_name(" Erika ", "", "") == "Erika"
    assert person_name("", "", "") == ""
    assert len(person_name("x" * 100, "y" * 100, "")) == 128


def test_ad_name_is_stored_and_shown(client: TestClient, env: dict[str, str], fake: FakeAd) -> None:
    sign_in(client, "alice@firma.test", AD_PW)
    assert 'user-label">: Alice A</span></a>' in client.get("/").text
    assert "<strong>Alice A</strong> (Konto " in client.get("/account").text
    # Name im AD geändert: gilt ab der nächsten Anmeldung.
    fake.accounts["alice"] = (AdIdentity(SID_ALICE, "alice", "firma.test", "Alice Neu"), True)
    client.cookies.clear()  # neue Anmeldung
    sign_in(client, "alice@firma.test", AD_PW)
    assert 'user-label">: Alice Neu</span></a>' in client.get("/").text
    rows = {row.username: row for row in repo(env).user_rows()}
    assert rows["alice"].display_name == "Alice Neu"


def test_admin_list_shows_ad_name(env: dict[str, str], fake: FakeAd) -> None:
    with portal(env, fake) as client:
        sign_in(client, "alice@firma.test", AD_PW)
    with portal(env, fake) as admin:
        assert login(admin).status_code == 303
        page = admin.get("/admin/users")
        assert "Alice A" in page.text
        assert 'user-label">: admin</span></a>' in page.text  # lokales Konto ohne Namen


# --- Zugangsgruppe in der Benutzerliste (1.26.0) ----------------------------------------------

GROUP_A = "firma.test" + chr(92) + "Portal-Zugang"
GROUP_B = "firma.test" + chr(92) + "Portal-Admins"


def test_login_records_access_group(client: TestClient, env: dict[str, str], fake: FakeAd) -> None:
    sign_in(client, "alice@firma.test", AD_PW)
    row = next(x for x in repo(env).user_rows() if x.username == "alice")
    assert row.ad_groups == (GROUP_A,)
    with portal(env, fake) as admin:
        assert sign_in(admin, "admin", TEST_PASSWORD).status_code == 303
        page = admin.get("/admin/users?q=alice").text
    assert "Zugangsgruppe" in page
    assert GROUP_A in page


def test_several_access_groups_and_recheck(tmp_path: Path, fake: FakeAd) -> None:
    env = ad_env(tmp_path, AUTH_AD_REQUIRE_GROUP=GROUP_A + "," + GROUP_B)
    fake.by_name = {"Portal-Zugang": {SID_ALICE}, "Portal-Admins": set()}
    fake.unreadable = {"Portal-Admins"}
    with portal(env, fake) as client:
        # Eine nicht lesbare Gruppe stört nicht, solange eine andere passt.
        assert sign_in(client, "alice@firma.test", AD_PW).status_code == 303
        r = repo(env)
        assert next(x for x in r.user_rows() if x.username == "alice").ad_groups == (GROUP_A,)
        # Nachprüfung der Sitzung frischt die Gruppen auf.
        fake.unreadable = set()
        fake.by_name = {"Portal-Zugang": {SID_ALICE}, "Portal-Admins": {SID_ALICE}}
        fake.now += 400
        age_ad_check(env, 20)
        assert client.get("/account").status_code == 200
        assert next(x for x in r.user_rows() if x.username == "alice").ad_groups == (
            GROUP_A,
            GROUP_B,
        )


# --- „AD nicht erreichbar“ mit Schritt und Ursache (1.27.1) ------------------------------------


def test_unreachable_names_step_in_audit_and_log(
    client: TestClient, env: dict[str, str], fake: FakeAd, caplog: pytest.LogCaptureFixture
) -> None:
    fake.reachable = False
    with caplog.at_level("WARNING"):
        response = sign_in(client, "alice@firma.test", AD_PW)
    assert response.status_code == 401
    assert "Das AD ist gerade nicht erreichbar" in response.text
    assert "AD-Anmeldung: Anmeldung an firma.test:636: weg" in caplog.text
    rows = AuditLog(Database(Path(env["DATABASE_PATH"]))).entries(limit=5)
    login = next(r for r in rows if r.action == "Anmeldung")
    assert login.outcome == "AD: AD nicht erreichbar"
    assert login.target == "Anmeldung an firma.test:636: weg"
    assert AD_PW not in caplog.text


def test_unreadable_group_is_named(
    client: TestClient, env: dict[str, str], fake: FakeAd, caplog: pytest.LogCaptureFixture
) -> None:
    fake.unreadable = {"Portal-Zugang"}
    with caplog.at_level("WARNING"):
        sign_in(client, "alice@firma.test", AD_PW)
    assert "Zugangsgruppe firma.test" + chr(92) + "Portal-Zugang nicht lesbar" in caplog.text
    rows = AuditLog(Database(Path(env["DATABASE_PATH"]))).entries(limit=5)
    login = next(r for r in rows if r.action == "Anmeldung")
    assert login.target.startswith("Zugangsgruppe lesen: ")


def test_linking_ends_the_local_password_except_for_admins(tmp_path: Path, fake: FakeAd) -> None:
    """Seit 2.8.0: Sonst käme ein im AD gesperrtes Konto mit dem alten Passwort weiter herein."""
    from infraportal.security import verify_password

    env = ad_env(tmp_path)
    old = "ein-langes-lokales-passwort"
    with portal(env, fake) as client:
        r = repo(env)
        r.create_user("alice.portal", old, "user", apps=["firewall"])
        r.set_ad_account("alice.portal", "ALICE")
        assert sign_in(client, "alice@firma.test", AD_PW).status_code == 303
        assert r.check_login("alice.portal", old)[0] is None

    def stored(r, name: str) -> str:
        with r._db.connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE username = ?", (name,))
            return row.fetchone()[0]

    assert not verify_password(old, stored(r, "alice.portal"))


@pytest.mark.parametrize("verify", ["false", "true"])
def test_without_tls_check_to_the_ad_the_portal_warns(
    tmp_path: Path, verify: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Beim Start ins Log und in der Verwaltung (Allgemein, Anbindungen)."""
    from infraportal.host import PortalHost

    env = {
        **base_env(tmp_path),
        "AD_BIND_USER": "svc@firma.test",
        "AD_BIND_PASSWORD": "dienstkonto-passwort",
        "AD_TLS_VERIFY": verify,
    }
    host = PortalHost(env, start_scheduler=False)
    with (
        caplog.at_level(logging.WARNING, logger="infraportal"),
        TestClient(host, base_url="https://portal.example.test") as client,
    ):
        assert login(client, "admin", TEST_PASSWORD).status_code == 303
        pages = [
            client.get(url).text for url in ("/admin/settings", "/admin/settings?app=anbindungen")
        ]
        other = client.get("/admin/settings?app=sicherheit").text
    warned = verify == "false"
    assert ("AD_TLS_VERIFY=false" in caplog.text) is warned
    for page in pages:
        assert ('id="ad-tls-warnung"' in page) is warned
    assert 'id="ad-tls-warnung"' not in other
    if warned:
        assert "Die Zertifikatsprüfung zum AD ist aus (AD_TLS_VERIFY)" in pages[0]
        link = 'href="/admin/settings?app=anbindungen&amp;focus=AD_TLS_VERIFY#AD_TLS_VERIFY"'
        assert link in pages[0]


# --- AD antwortet nicht: Nachprüfung pausiert je Domäne (seit 3.71.0) -------------------------


class _Outage:
    """``lookup``, das zählt und wahlweise wie ein nicht erreichbares AD scheitert."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.down = True
        self.now = 1000.0

    def lookup(self, domain: str, search: str) -> tuple[AdIdentity, bool] | None:
        self.calls.append(domain)
        if self.down:
            raise DirectoryError("AD nicht erreichbar")
        return None


def _recheck(outage: _Outage) -> AdLogin:
    return AdLogin(
        AdLoginSettings(enabled=True, domains=("firma.test", "andere.test")),
        AdSettings(),
        directory=FakeAd(),  # type: ignore[arg-type]
        lookup=outage.lookup,
        clock=lambda: outage.now,
    )


def test_outage_is_asked_once_per_pause() -> None:
    """Bis 3.70.x fragte jede Anfrage jeder AD-Sitzung erneut und wartete bis zum Timeout."""
    outage = _Outage()
    ad = _recheck(outage)
    for _ in range(5):
        assert ad.allowed_groups(SID_ALICE, "firma.test") is None
    assert outage.calls == ["firma.test"]
    # Schreibweise der Domäne zählt nicht; eine andere Domäne wird eigens gefragt.
    assert ad.allowed_groups(SID_ALICE, "FIRMA.test") is None
    assert ad.allowed_groups(SID_ALICE, "andere.test") is None
    assert outage.calls == ["firma.test", "andere.test"]


def test_recheck_resumes_after_the_pause() -> None:
    outage = _Outage()
    ad = _recheck(outage)
    assert ad.allowed_groups(SID_ALICE, "firma.test") is None
    outage.now += RECHECK_PAUSE_SECONDS - 1
    assert ad.allowed_groups(SID_ALICE, "firma.test") is None
    assert len(outage.calls) == 1
    outage.now += 2
    outage.down = False
    # Das AD antwortet wieder: Konto nicht gefunden heißt kein Zugang mehr, nicht "weiter so".
    assert ad.allowed_groups(SID_ALICE, "firma.test") == ()
    assert len(outage.calls) == 2
    assert ad.allowed_groups(SID_ALICE, "firma.test") == ()
    assert len(outage.calls) == 3


def test_unusable_sid_does_not_pause_the_domain() -> None:
    """Sonst hielte ein Konto mit kaputter SID_ALICE die Nachprüfung aller anderen an."""
    outage = _Outage()
    outage.down = False
    ad = _recheck(outage)
    assert ad.allowed_groups("keine-sid", "firma.test") is None
    assert ad.allowed_groups(SID_ALICE, "firma.test") == ()
    assert outage.calls == ["firma.test"]
