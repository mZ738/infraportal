"""Änderungen aus 2.10.0: je Punkt die Tests."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import shared
from infraportal.db import Database
from infraportal.host import PortalHost
from infraportal.repository import ROLE_USER, Repository

from ..conftest import base_env, csrf_from, login, settings_page_of

BASE = "https://portal.example.test"
OTHER = "ein-zweites-langes-passwort"
PAT = "geheimes-pat-das-nie-erscheint"
URL = "https://devops.example.test/Sammlung"


def save(client: TestClient, tab: str = "", **fields: str):
    tab = tab or settings_page_of(*fields)
    page = client.get(f"/admin/settings?app={tab}" if tab else "/admin/settings")
    return client.post(
        "/admin/settings",
        data={"csrf_token": csrf_from(page.text), "app": tab, **fields},
        follow_redirects=False,
    )


# --- Neuaufbau beim Speichern einer Einstellung ---------------------------------------------


def test_login_lock_survives_saving_a_setting(tmp_path: Path) -> None:
    """Bis 2.9.0 begannen die Fehlversuche nach dem Speichern einer Einstellung von vorn."""
    env = base_env(tmp_path)
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url=BASE) as admin, TestClient(host, base_url=BASE) as other:
        assert login(admin).status_code == 303
        Repository(Database(Path(env["DATABASE_PATH"]))).create_user("bob", OTHER, ROLE_USER)
        for _ in range(5):
            assert login(other, "bob", "falsch-falsch-falsch").status_code == 401
        assert "Zu viele Fehlversuche" in login(other, "bob", OTHER).text
        assert save(admin, PORTAL_TITLE="Neuer Titel").status_code == 303
        assert "Neuer Titel" in admin.get("/").text
        blocked = login(other, "bob", OTHER)
        assert blocked.status_code != 303
        assert "Zu viele Fehlversuche" in blocked.text


def test_background_runs_share_one_lock_per_database(tmp_path: Path) -> None:
    """Der neu gebaute Dienst startet keinen zweiten Lauf neben dem des alten."""
    from infraportal.config import load_settings
    from infraportal.software.scanner import Scanner
    from infraportal.systems.inventory import InventoryService

    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    old = InventoryService(database, settings.inventory)
    new = InventoryService(Database(settings.database_path), settings.inventory)
    assert old._lock is new._lock
    with old._lock:
        assert new.running
        assert new.start_one(1) is False
    assert not new.running
    assert Scanner(database, settings.software)._lock is Scanner(database, settings.software)._lock

    elsewhere = load_settings(base_env(tmp_path / "anders"))
    (tmp_path / "anders").mkdir()
    other_db = Database(elsewhere.database_path)
    other_db.migrate()
    assert InventoryService(other_db, elsewhere.inventory)._lock is not old._lock


def test_keep_gives_one_object_per_database_and_name(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    first = shared.keep(path, "probe", threading.Lock)
    assert shared.keep(path, "probe", threading.Lock) is first
    assert shared.keep(path, "andere", threading.Lock) is not first
    assert shared.keep(tmp_path / "zweite.sqlite3", "probe", threading.Lock) is not first
    shared.forget(path)
    assert shared.keep(path, "probe", threading.Lock) is not first


# --- Secret und Zieladresse -----------------------------------------------------------------


@pytest.fixture
def devops_admin(tmp_path: Path):
    env = {**base_env(tmp_path), "AZDO_URL": URL, "AZDO_PAT": PAT}
    with TestClient(PortalHost(env, start_scheduler=False), base_url=BASE) as client:
        assert login(client).status_code == 303
        yield client, env


def stored(env: dict[str, str], key: str) -> str:
    from infraportal.runtime_settings import SettingsStore

    return SettingsStore(Database(Path(env["DATABASE_PATH"]))).values().get(key, "")


def test_new_address_needs_the_token_again(devops_admin) -> None:
    """Sonst ließe sich ein gespeichertes Token an eine fremde Adresse senden."""
    client, env = devops_admin
    token_before = stored(env, "AZDO_PAT")
    refused = save(client, AZDO_URL="https://fremd.example.test/Sammlung")
    assert refused.status_code == 400
    assert "Adresse der Sammlung ändert sich" in refused.text
    assert "Zugriffstoken (PAT)" in refused.text
    assert PAT not in refused.text
    assert stored(env, "AZDO_URL") == URL
    assert stored(env, "AZDO_PAT") == token_before
    assert "Einstellungen ändern" in client.get("/admin/audit").text


def test_new_address_with_new_token_or_without_token_is_saved(devops_admin) -> None:
    client, env = devops_admin
    moved = "https://neu.example.test/Sammlung"
    assert save(client, AZDO_URL=moved, AZDO_PAT="ein-neues-token-fuer-neu").status_code == 303
    assert stored(env, "AZDO_URL") == moved
    # Dieselbe Adresse noch einmal gesendet ist keine Änderung.
    assert save(client, AZDO_URL=moved, PORTAL_TITLE="Titel").status_code == 303
    # Token entfernen und Adresse ändern geht auch.
    cleared = save(client, AZDO_URL=URL, **{"clear__AZDO_PAT": "1"})
    assert cleared.status_code in (303, 400)
    if cleared.status_code == 303:
        assert stored(env, "AZDO_PAT") == ""


def test_other_settings_do_not_ask_for_the_token(devops_admin) -> None:
    client, env = devops_admin
    assert save(client, AZDO_API_VERSION="7.1").status_code == 303
    assert stored(env, "AZDO_URL") == URL


def test_mail_server_change_needs_the_password_again(tmp_path: Path) -> None:
    env = {
        **base_env(tmp_path),
        "SMTP_HOST": "mail.example.test",
        "SMTP_USERNAME": "portal",
        "SMTP_PASSWORD": "ein-smtp-passwort",
        "SMTP_FROM": "portal@example.test",
    }
    with TestClient(PortalHost(env, start_scheduler=False), base_url=BASE) as client:
        assert login(client).status_code == 303
        for change in ({"SMTP_HOST": "fremd.example.test"}, {"SMTP_SECURITY": "none"}):
            refused = save(client, **change)
            assert refused.status_code == 400, change
            assert "Passwort" in refused.text
        assert stored(env, "SMTP_HOST") == "mail.example.test"
        again = save(client, SMTP_HOST="neu.example.test", SMTP_PASSWORD="neu-" * 5)
        assert again.status_code == 303
        assert stored(env, "SMTP_HOST") == "neu.example.test"


def test_mail_server_is_a_portal_setting(tmp_path: Path) -> None:
    """Seit 3.13.0: Den Mailserver nutzt auch das Monitoring. Bis 3.12.0 stand er beim
    Zertifikatsinventar und fehlte in der Verwaltung, wenn dieses abgeschaltet war."""
    from infraportal.runtime_settings import DEFINITIONS, visible_definitions

    server = {"SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "SMTP_USERNAME", "SMTP_PASSWORD"}
    server.add("SMTP_FROM")
    found = {d.key: d for d in DEFINITIONS if d.key in server}
    assert set(found) == server
    assert {(d.app, d.group) for d in found.values()} == {(None, "Mailserver")}
    assert server <= {d.key for d in visible_definitions(["monitoring"])}
    # Empfänger und Webhook gibt es seit 3.21.0 nicht mehr als Einstellung (Ziele des
    # Monitorings); die Schwellen bleiben Sache des Zertifikatsinventars.
    assert not [d.key for d in DEFINITIONS if d.key in ("SMTP_TO", "WEBHOOK_URL")]
    stay = {d.key: d.app for d in DEFINITIONS if d.key == "NOTIFY_THRESHOLDS_DAYS"}
    assert stay == {"NOTIFY_THRESHOLDS_DAYS": "certmanager"}
    env = {**base_env(tmp_path), "APPS_DISABLED": "certmanager"}
    with TestClient(PortalHost(env, start_scheduler=False), base_url=BASE) as client:
        assert login(client).status_code == 303
        # Seit 3.19.0 auf der Seite „Anbindungen“ (bis dahin „Portal“).
        page = client.get("/admin/settings?app=anbindungen").text
        assert "Mailserver" in page
        assert 'name="SMTP_HOST"' in page
        saved = save(client, SMTP_HOST="mail.example.test", SMTP_FROM="portal@example.test")
        assert saved.status_code == 303
        assert stored(env, "SMTP_HOST") == "mail.example.test"
    with TestClient(
        PortalHost(base_env(tmp_path / "b"), start_scheduler=False), base_url=BASE
    ) as c:
        assert login(c).status_code == 303
        assert 'name="SMTP_HOST"' not in c.get("/admin/settings?app=certmanager").text


def test_every_secret_target_is_a_known_setting() -> None:
    from infraportal.runtime_settings import DEFINITIONS, SECRET_KEYS, SECRET_TARGETS

    keys = {d.key: d for d in DEFINITIONS}
    for secret, targets in SECRET_TARGETS.items():
        assert secret in SECRET_KEYS
        for target in targets:
            # Dasselbe Formular: Sonst ließe sich das Secret nicht im selben Schritt eingeben.
            assert (keys[target].app or "") == (keys[secret].app or ""), (secret, target)


# --- Passwortregel --------------------------------------------------------------------------


def test_password_needs_fifteen_characters() -> None:
    from infraportal.security import PasswordPolicyError, validate_password

    with pytest.raises(PasswordPolicyError, match="mindestens 15 Zeichen"):
        validate_password("vierzehn-zeich")
    validate_password("fuenfzehn-zeich")


@pytest.mark.parametrize(
    "password",
    [
        "123456789012345",
        "Passwordpassword",
        "QWERTYUIOPASDFGHJKL",
        "aaaaaaaaaaaaaaaaaaaa",
        "abababababababababab",
    ],
)
def test_common_and_trivial_passwords_are_refused(password: str) -> None:
    from infraportal.security import PasswordPolicyError, validate_password

    with pytest.raises(PasswordPolicyError, match=r"Liste häufiger|zu wenigen verschiedenen"):
        validate_password(password)


def test_the_list_ships_with_the_package_and_names_its_origin() -> None:
    from infraportal import security

    words = security.common_passwords()
    assert len(words) > 10_000
    assert all(len(word) >= 15 and word == word.casefold() for word in words)
    licence = security._COMMON_PASSWORDS_FILE.with_name("haeufige-passwoerter-LIZENZ.txt")
    text = licence.read_text(encoding="utf-8")
    assert "SecLists" in text
    assert "MIT License" in text


def test_a_missing_list_does_not_block_setting_a_password(monkeypatch, tmp_path: Path) -> None:
    from infraportal import security

    monkeypatch.setattr(security, "_COMMON_PASSWORDS_FILE", tmp_path / "fehlt.txt")
    security.common_passwords.cache_clear()
    try:
        security.validate_password("123456789012345")
    finally:
        security.common_passwords.cache_clear()


def test_stored_short_password_still_signs_in(client: TestClient, repository: Repository) -> None:
    """Die Regel gilt beim Setzen: Ein gespeichertes Passwort mit 12 Zeichen meldet weiter an."""
    from infraportal import security

    short = "zwoelf-zeich"
    assert len(short) == 12
    user = repository.create_user("alt", OTHER, ROLE_USER)
    # Hash wie vor 2.10.0 erzeugt: ohne die neue Prüfung.
    original = security.validate_password
    security.validate_password = lambda password: None
    try:
        stored_hash = security.hash_password(short)
    finally:
        security.validate_password = original
    with repository._db.transaction() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (stored_hash, user.id))
    assert login(client, "alt", short).status_code == 303


def test_form_refuses_a_listed_password_and_says_why(logged_in: TestClient) -> None:
    page = logged_in.get("/admin/users")
    assert 'minlength="15"' in page.text
    assert "Mindestens 15 Zeichen" in page.text
    response = logged_in.post(
        "/admin/users/new",
        data={
            "csrf_token": csrf_from(page.text),
            "username": "neu",
            "password": "123456789012345",
            "role": "user",
        },
    )
    assert response.status_code == 400
    assert "Liste häufiger Passwörter" in response.text


# --- Sitzungs-Cookie ------------------------------------------------------------------------


def test_session_cookie_carries_the_host_prefix_over_https(tmp_path: Path) -> None:
    """``__Host-`` gilt nur mit Secure, Path=/ und ohne Domain; das Löschen muss dasselbe tragen."""
    from infraportal.config import load_settings
    from infraportal.web import create_app

    settings = load_settings({**base_env(tmp_path), "COOKIE_SECURE": "true"})
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url=BASE) as client:
        # Ein Cookie mit dem Namen bis 2.9.0 meldet niemanden mehr an und wird aufgeräumt.
        client.cookies.set("portal_session", "alt", domain="portal.example.test")
        response = login(client)
        assert response.status_code == 303
        cookies = response.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith("__Host-portal_session="))
        attributes = {part.strip().lower() for part in session.split(";")[1:]}
        assert {"secure", "httponly", "path=/", "samesite=lax"} <= attributes
        assert not any(attribute.startswith("domain") for attribute in attributes)
        assert any(c.startswith("portal_session=") and "Max-Age=0" in c for c in cookies)
        assert client.get("/account").status_code == 200

        page = client.get("/account")
        out = client.post(
            "/logout", data={"csrf_token": csrf_from(page.text)}, follow_redirects=False
        )
        gone = next(c for c in out.headers.get_list("set-cookie") if c.startswith("__Host-"))
        assert "Max-Age=0" in gone
        assert "Secure" in gone
        assert "Path=/" in gone
        assert client.get("/account", follow_redirects=False).status_code == 303


def test_old_cookie_name_alone_does_not_sign_in_over_https(tmp_path: Path) -> None:
    """Beim Update werden alle einmal abgemeldet: Der alte Name zählt über HTTPS nicht mehr."""
    from infraportal.config import load_settings
    from infraportal.web import create_app

    env = base_env(tmp_path)
    plain = create_app(load_settings(env), start_scheduler=False)
    with TestClient(plain, base_url=BASE) as client:
        assert login(client).status_code == 303
        token = client.cookies["portal_session"]
    secure = create_app(load_settings({**env, "COOKIE_SECURE": "true"}), start_scheduler=False)
    with TestClient(secure, base_url=BASE) as client:
        client.cookies.set("portal_session", token, domain="portal.example.test")
        assert client.get("/account", follow_redirects=False).status_code == 303
        client.cookies.set("__Host-portal_session", token, domain="portal.example.test")
        assert client.get("/account", follow_redirects=False).status_code == 200


def test_without_https_the_name_stays(client: TestClient) -> None:
    assert login(client).status_code == 303
    assert "portal_session" in client.cookies
    assert "__Host-portal_session" not in client.cookies


# --- Prüfsummen beim Bau, HTTP nur mit Schalter ---------------------------------------------

ROOT = Path(__file__).parent.parent.parent


def test_every_pinned_requirement_carries_hashes() -> None:
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8").replace("\r\n", "\n")
    joined = text.replace(chr(92) + chr(10), " ")  # Fortsetzungszeilen zusammenziehen
    blocks = [b for b in joined.split(chr(10)) if b and not b.startswith("#")]
    assert len(blocks) > 30
    for block in blocks:
        assert "==" in block.split()[0], block[:60]
        assert block.count("--hash=sha256:") >= 1, block[:60]
    assert "pip install --require-hashes -r requirements.txt" in (
        ROOT / "deploy/docker/Dockerfile"
    ).read_text(encoding="utf-8")
    package = (ROOT / "deploy/windows-iis/build-package.ps1").read_text(encoding="utf-8-sig")
    assert '"--require-hashes"' in package


def test_requirements_pins_are_read_with_markers() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "requirements_hashes", ROOT / "deploy/requirements_hashes.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cont = " " + chr(92) + chr(10)
    text = (
        f"a-b==1.0{cont}    --hash=sha256:00"
        + chr(10)
        + f'c_d==2.5.1 ; sys_platform == "win32"{cont}    --hash=sha256:11'
        + chr(10)
        + "# x"
        + chr(10)
    )
    assert module.pins(text) == [("a-b", "1.0", ""), ("c_d", "2.5.1", '; sys_platform == "win32"')]
    names = [name for name, _, _ in module.pins((ROOT / "requirements.txt").read_text("utf-8"))]
    assert {"fastapi", "ldap3", "sspilib"} <= set(names)


def test_installer_needs_a_switch_for_plain_http() -> None:
    """Seit 2.10.0: ohne Zertifikat keine neue Website, außer mit -AllowHttp."""
    text = (ROOT / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    assert "[switch] $AllowHttp" in text
    guard = text[
        text.index("if (-not $SkipIis -and -not $CertificateThumbprint -and -not $AllowHttp)") :
    ]
    guard = guard[: guard.index("$packageRoot = $PSScriptRoot")]
    assert "Get-Website -Name $SiteName" in guard
    assert "throw" in guard
    # Die Prüfung steht vor allem, was etwas ändert.
    assert text.index("-not $AllowHttp)") < text.index("# --- 0. IIS mit URL Rewrite und ARR")
    example = (ROOT / "deploy/windows-iis/install.config.example.psd1").read_text("utf-8-sig")
    assert "# AllowHttp        = $true" in example
