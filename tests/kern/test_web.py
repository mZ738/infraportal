"""Anmeldung, Startseite und Sicherheitsheader des Portals."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import ConfigError, Settings, load_settings
from infraportal.db import Database
from infraportal.repository import Repository

from ..conftest import TEST_PASSWORD, base_env, csrf_from, login, make_client


def test_healthz(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.text == "ok"


def test_home_requires_login(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_and_home(client: TestClient) -> None:
    response = login(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert "portal_session=" in cookie
    assert "HttpOnly" in cookie
    assert "Path=/" in cookie
    assert "samesite=lax" in cookie.lower()

    home = client.get("/")
    assert home.status_code == 200
    assert '<a href="/" class="portal-home" aria-current="page">' in home.text
    # Seit 3.16.0 im Aufklappmenü der Gruppe, mit Symbol vor dem Titel.
    assert re.search(r'<a href="/certmanager/"><svg .*?</svg>Zertifikatsinventar</a>', home.text)
    assert '<a class="tile" href="/firewall/">' in home.text
    assert "Zertifikate und Ablaufdaten" in home.text
    assert 'user-label">: admin</span></a>' in home.text


def test_wrong_password(client: TestClient) -> None:
    response = login(client, password="falsch-falsch-falsch")
    assert response.status_code == 401
    assert "Benutzername oder Passwort ist falsch." in response.text
    assert "portal_session" not in client.cookies


def test_login_requires_csrf(client: TestClient) -> None:
    client.get("/login")
    response = client.post(
        "/login", data={"username": "admin", "password": TEST_PASSWORD, "csrf_token": "falsch"}
    )
    assert response.status_code == 403


def test_login_throttle(client: TestClient) -> None:
    for _ in range(5):
        assert login(client, password="falsch-falsch-falsch").status_code == 401
    blocked = login(client)
    assert blocked.status_code == 401
    assert "Zu viele Fehlversuche" in blocked.text


def test_account_pace_slows_down_but_never_locks() -> None:
    """Nach den freien Versuchen einer je Abstand, keine harte Sperre."""
    from infraportal.security import AccountPace

    now = [0.0]
    pace = AccountPace(free=2, interval_seconds=10, window_seconds=100, clock=lambda: now[0])
    assert pace.try_acquire("anna")
    assert pace.try_acquire("anna")
    assert not pace.try_acquire("anna")
    assert pace.try_acquire("bernd")  # je Konto
    now[0] = 10.0
    assert pace.try_acquire("anna")  # nach dem Abstand wieder dran
    assert not pace.try_acquire("anna")
    pace.release("anna")  # Erfolg nimmt nur den letzten Versuch zurück, nicht alle
    assert pace.try_acquire("anna")
    assert not pace.try_acquire("anna")
    now[0] = 200.0
    assert pace.try_acquire("anna")
    assert pace.try_acquire("anna")  # nach dem Zeitfenster wieder frei


def test_login_is_paced_per_account_across_addresses(settings: Settings) -> None:
    """Zehn Fehlversuche von zehn Adressen bremsen das Konto auch für die elfte."""
    from infraportal.web.app import create_app

    app = create_app(settings, start_scheduler=False)
    base = "https://portal.example.test"
    with TestClient(app, base_url=base):
        for number in range(10):
            attacker = TestClient(app, base_url=base, client=(f"192.0.2.{number + 1}", 50000))
            failed = login(attacker, password="falsch-falsch-falsch")
            assert failed.status_code == 401
            assert "Benutzername oder Passwort ist falsch." in failed.text
        owner = TestClient(app, base_url=base, client=("198.51.100.7", 50000))
        paced = login(owner)
        assert paced.status_code == 401
        assert "Bitte in einigen Sekunden erneut versuchen." in paced.text
        # Ein anderes Konto bleibt unberührt.
        Repository(Database(settings.database_path)).create_user("bea", TEST_PASSWORD)
        assert login(owner, "bea").status_code == 303


def test_login_redirects_to_next(client: TestClient) -> None:
    response = login(client, next="/firewall/servers/3?msg=x")
    assert response.headers["location"] == "/firewall/servers/3?msg=x"


def test_login_ignores_foreign_next(client: TestClient) -> None:
    for target in ("//evil.example/", "https://evil.example/", "/\\evil", "/logout"):
        client.cookies.clear()
        response = login(client, next=target)
        assert response.headers["location"] == "/", target


def test_login_page_redirects_when_logged_in(logged_in: TestClient) -> None:
    response = logged_in.get("/login?next=/firewall/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/firewall/"


def test_logout(logged_in: TestClient) -> None:
    home = logged_in.get("/")
    assert logged_in.post("/logout", data={"csrf_token": "falsch"}).status_code == 403
    response = logged_in.post(
        "/logout", data={"csrf_token": csrf_from(home.text)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login?msg=logged_out"
    assert "Du wurdest abgemeldet." in logged_in.get("/login?msg=logged_out").text
    # Sitzung ist auch serverseitig beendet
    assert logged_in.get("/firewall/", follow_redirects=False).status_code == 303


def test_session_ends_after_password_change(logged_in: TestClient, repository: Repository) -> None:
    repository.set_password("admin", "ein-ganz-neues-passwort")
    assert logged_in.get("/", follow_redirects=False).status_code == 303


def test_deleted_user_loses_access(logged_in: TestClient, repository: Repository) -> None:
    repository.delete_user("admin")
    assert logged_in.get("/firewall/", follow_redirects=False).status_code == 303


def test_security_headers_on_portal_pages(client: TestClient) -> None:
    response = client.get("/login")
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def test_static_files(client: TestClient) -> None:
    response = client.get("/-/static/base.css")
    assert response.status_code == 200
    assert ".portalbar" in response.text


def test_unknown_path(logged_in: TestClient) -> None:
    response = logged_in.get("/unbekannt")
    assert response.status_code == 404
    assert "Nicht gefunden" in response.text


def test_hsts_only_with_secure_cookies(settings: Settings) -> None:
    with make_client(replace(settings, cookie_secure=True)) as client:
        assert client.get("/login").headers["strict-transport-security"] == "max-age=31536000"
    with make_client(settings) as client:  # Testeinstellung: COOKIE_SECURE=false
        assert "strict-transport-security" not in client.get("/login").headers


def test_static_files_are_cacheable(client: TestClient) -> None:
    response = client.get("/-/static/base.css")
    assert response.headers.get("cache-control") != "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_login_rotates_session(client: TestClient, repository: Repository) -> None:
    assert login(client).status_code == 303
    first = client.cookies["portal_session"]
    client.cookies.clear()
    csrf = csrf_from(client.get("/login").text)
    # Anmeldung mit mitgebrachter Sitzung (z. B. untergeschoben): sie endet.
    client.cookies.set("portal_session", first, domain="portal.example.test")
    response = client.post(
        "/login",
        data={"username": "admin", "password": TEST_PASSWORD, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert response.status_code == 303
    second = response.cookies["portal_session"]
    assert second != first
    assert repository.get_session(first) is None
    assert repository.get_session(second) is not None


def test_successful_logins_are_not_throttled(client: TestClient) -> None:
    for _ in range(8):
        client.cookies.clear()
        assert login(client).status_code == 303


def test_login_throttle_counts_before_check(client: TestClient) -> None:
    for _ in range(5):
        assert login(client, password="falsch-falsch-falsch").status_code == 401
    # Auch das richtige Passwort wird nicht mehr geprüft.
    blocked = login(client)
    assert "Zu viele Fehlversuche" in blocked.text
    assert "portal_session" not in client.cookies


def test_warns_once_about_untrusted_proxy(
    client: TestClient, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("infraportal.web.common._untrusted_proxy_warned", False)
    with caplog.at_level("WARNING", logger="infraportal.web"):
        for _ in range(2):
            page = client.get("/login")
            client.post(
                "/login",
                data={"username": "admin", "password": "x", "csrf_token": csrf_from(page.text)},
                headers={"X-Forwarded-For": "203.0.113.7"},
            )
    warnings = [r for r in caplog.records if "wird ignoriert" in r.getMessage()]
    assert len(warnings) == 1


def test_expired_session_is_invalid(repository: Repository) -> None:
    user = repository.create_user("ops", "ein-langes-passwort")
    token, _ = repository.create_session(user, timedelta(seconds=-1))
    assert repository.get_session(token) is None


# --- Name und Version auf der Anmeldeseite (seit 3.1.0) ----------------------------------------


def test_login_page_names_the_portal_but_not_the_version(client: TestClient) -> None:
    from infraportal import __version__

    page = client.get("/login").text
    assert "<h1>Anmelden</h1>" in page
    assert '<footer class="portal-footer"><a href="/info/licenses">Lizenzen</a></footer>' in page
    assert 'href="/info"' not in page
    assert __version__ not in page
    assert "Version" not in page.split("<main", 1)[1]


def test_about_page_is_open_and_empty_by_default(client: TestClient) -> None:
    from infraportal import __version__

    page = client.get("/about")
    assert page.status_code == 200
    assert "Es sind keine Hinweise hinterlegt." in page.text
    assert __version__ not in page.text
    assert 'href="/about"' not in client.get("/login").text


def test_about_page_shows_what_an_admin_stored(tmp_path: Path) -> None:
    from infraportal import __version__

    env = {
        **base_env(tmp_path),
        "PORTAL_ENVIRONMENT": "Test",
        "LOGIN_CONTACT": "IT-Betrieb, Tel. 1234",
        "LOGIN_NOTICE": "Nur für <b>berechtigte</b> Personen.",
    }
    with make_client(load_settings(env)) as client:
        login = client.get("/login").text
        assert (
            '<footer class="portal-footer">Umgebung: Test · <a href="/info/licenses">Lizenzen</a>'
            ' · <a href="/about">Hinweise</a></footer>' in login
        )
        assert "IT-Betrieb" not in login
        page = client.get("/about").text
        assert "IT-Betrieb, Tel. 1234" in page
        assert "Nur für &lt;b&gt;berechtigte&lt;/b&gt; Personen." in page
        assert "<td>Test</td>" in page
        assert __version__ not in page
        assert "Zur Anmeldung" in page


def test_about_texts_are_limited(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="PORTAL_ENVIRONMENT"):
        load_settings({**base_env(tmp_path), "PORTAL_ENVIRONMENT": "x" * 31})


def test_login_page_shows_the_version_only_when_switched_on(tmp_path: Path) -> None:
    from infraportal import __version__

    env = {**base_env(tmp_path), "LOGIN_SHOW_VERSION": "true", "PORTAL_TITLE": "Portal Betrieb"}
    with make_client(load_settings(env)) as client:
        page = client.get("/login").text
        assert (
            f'<footer class="portal-footer">Portal Betrieb · Version {__version__} · '
            '<a href="/info/licenses">Lizenzen</a></footer>' in page
        )
        # Die Kennung der statischen Dateien bleibt ein Hash, auch mit Schalter.
        assert f"?v={__version__}" not in page
        failed = client.post(
            "/login",
            data={
                "username": "admin",
                "password": "falsch",
                "csrf_token": csrf_from(page),
            },
        )
        assert f"Portal Betrieb · Version {__version__} · <a" in failed.text
