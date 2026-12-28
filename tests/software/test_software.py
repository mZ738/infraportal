"""Anwendung „Software“ (1.39.0): Versionen, Einlesen, Zuordnung, verfügbare Updates, Oberfläche.

Echte Installer liegen nicht im Repository. Die Tests ersetzen das Lesen einer Datei durch eine
Attrappe, die die Angaben aus dem Dateiinhalt nimmt (``art|version|upgradecode|name|hersteller``).
Mit ``INFRAPORTAL_TEST_INSTALLERS=<Ordner>`` liest ein Test zusätzlich echte Dateien.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.env import ConfigError
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.software import installer, versions
from infraportal.software.config import is_local, is_unc, load_software_settings
from infraportal.software.repository import (
    ORIGIN_ROOT,
    Installed,
    SoftwareRepository,
    name_prefix,
)
from infraportal.software.scanner import Scanner
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import TEST_PASSWORD, base_env, csrf_from, load_settings_api, login

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
OTHER = "ein-zweites-langes-passwort"
PUTTY_UPGRADE = "{C9EAA861-2B72-4FAF-9FEE-EEB1AD5FD15E}"
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


# --- Attrappe für das Lesen einer Installer-Datei -------------------------------------------


def fake_read(path: Path) -> installer.InstallerInfo:
    kind, version, upgrade, name, publisher = path.read_text(encoding="utf-8").split("|")
    if kind == "kaputt":
        raise installer.InstallerError("MSI nicht lesbar (Testfehler)")
    return installer.InstallerInfo(
        kind=kind,
        version=versions.parse(version),
        product_name=name,
        publisher=publisher,
        upgrade_code=installer.normalize_guid(upgrade),
    )


@pytest.fixture(autouse=True)
def fake_installers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(installer, "read", fake_read)


def put(folder: Path, name: str, content: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def share(tmp_path: Path) -> Path:
    root = tmp_path / "software"
    put(root / "putty", "putty-0.83.msi", f"msi|0.83.0.0|{PUTTY_UPGRADE}|PuTTY release 0.83|Simon")
    put(root / "putty", "putty-0.85.msi", f"msi|0.85.0.0|{PUTTY_UPGRADE}|PuTTY release 0.85|Simon")
    put(root / "notepad++", "npp.8.9.8.exe", "nsis|8.9.8.0||Notepad++|Don HO")
    put(root / "notepad++", "npp.8.9.9.1.exe", "nsis|8.9.9.1||Notepad++|Don HO")
    put(root / "notepad++", "liesmich.txt", "kein Installer")
    return root


def system_report(name: str, software: list[dict]) -> dict:
    return {
        "name": name,
        "fqdn": name,
        "os": {"family": "windows", "name": "Windows Server 2025", "version": "10.0.26100"},
        "addresses": [],
        "software": software,
    }


IIS_SOFTWARE = [
    {
        "name": "Notepad++ (64-bit x64)",
        "version": "8.9.8",
        "publisher": "Notepad++ Team",
        "key": "Notepad++",
    },
    {
        "name": "PuTTY release 0.83 (64-bit)",
        "version": "0.83.0.0",
        "publisher": "Simon Tatham",
        "key": "{ED41CD4E-33BB-400C-AB20-B09388DC83EF}",
        "upgrade_code": "C9EAA8612B724FAF9FEEEEB1AD5FD15E",
    },
]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN})


@pytest.fixture
def database(settings: Settings) -> Database:
    db = Database(settings.database_path)
    db.migrate()
    return db


def inventory(database: Database, name: str = "app01.firma.example", software=None) -> None:
    SystemRepository(database).store_report(
        parse_report(system_report(name, IIS_SOFTWARE if software is None else software)),
        now=NOW,
        history_days=365,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


# --- Versionen -------------------------------------------------------------------------


def test_versions_are_compared_as_four_numbers() -> None:
    assert versions.parse("8.9.8") == (8, 9, 8, 0)
    assert versions.parse("v2.56.1.windows.1") == (2, 56, 1, 0)
    assert versions.parse("26.06.00.0") == (26, 6, 0, 0)
    assert versions.parse("") is None
    assert versions.parse("unbekannt") is None
    assert versions.text((8, 9, 9, 1)) == "8.9.9.1"
    assert versions.text((0, 85, 0, 0)) == "0.85"
    # Die Registry kürzt Nullen; „8.9“ und „8.9.0.0“ sind gleich.
    assert not versions.is_newer((8, 9, 0, 0), versions.parse("8.9"), msi=False)
    assert versions.is_newer((8, 9, 9, 1), (8, 9, 9, 0), msi=False)
    # Windows Installer beachtet die vierte Stelle nicht.
    assert not versions.is_newer((1, 2, 3, 9), (1, 2, 3, 0), msi=True)


def test_guids_are_normalized() -> None:
    assert installer.normalize_guid("c9eaa8612b724faf9feeeeb1ad5fd15e") == PUTTY_UPGRADE
    assert installer.normalize_guid("{c9eaa861-2b72-4faf-9fee-eeb1ad5fd15e}") == PUTTY_UPGRADE
    assert installer.normalize_guid("Notepad++") == ""


def test_name_prefix_drops_the_version() -> None:
    assert name_prefix("PuTTY release 0.83 (64-bit)") == "PuTTY release"
    assert name_prefix("Notepad++ (64-bit x64)") == "Notepad++ (64-bit x64)"
    assert name_prefix("7-Zip 26.06 (x64)") == "7-Zip"


def test_paths_and_settings() -> None:
    assert is_unc(r"\\dateiserver.example.com\software\putty")
    assert not is_unc(r"\\dateiserver.example.com")
    assert is_local("/mnt/software")
    assert is_local(r"D:\Software")
    assert not is_local("software")
    assert not is_local(r"\\dateiserver.example.com\software")
    assert load_software_settings(
        {"SOFTWARE_ROOT": "//dateiserver.example.com/software/"}
    ).root == (r"\\dateiserver.example.com\software")
    with pytest.raises(ConfigError):
        load_software_settings({"SOFTWARE_ROOT": "software"})
    hidden = load_software_settings(
        {"SOFTWARE_SHARE_USER": "lesen", "SOFTWARE_SHARE_PASSWORD": "x"}
    )
    assert "x" not in repr(hidden)
    assert hidden.has_account


# --- Inventarisierung: Schlüssel und UpgradeCode ----------------------------------------


def test_report_keeps_key_and_upgrade_code(database: Database) -> None:
    inventory(database)
    entries = {e.name: e for e in SoftwareRepository(database).installed()}
    putty = entries["PuTTY release 0.83 (64-bit)"]
    assert putty.upgrade_code == PUTTY_UPGRADE
    assert putty.uninstall_key == "{ED41CD4E-33BB-400C-AB20-B09388DC83EF}"
    assert entries["Notepad++ (64-bit x64)"].uninstall_key == "Notepad++"


def test_migration_from_schema_23_keeps_software(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:23]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 23")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO system_software (system_id, name, version, publisher, installed)"
            " VALUES (4, 'Editor', '1.0', 'Firma A', '')"
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 24
    repository = SoftwareRepository(Database(path))
    [entry] = repository.installed()
    assert (entry.name, entry.uninstall_key, entry.upgrade_code) == ("Editor", "", "")
    assert repository.list_products() == []


# --- Einlesen ----------------------------------------------------------------------------


def test_scan_reads_installers_and_skips_unchanged(
    database: Database, settings: Settings, share: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = SoftwareRepository(database)
    product_id = repository.add_product("PuTTY", str(share / "putty"), now=NOW)
    scanner = Scanner(database, settings.software)
    product = scanner.run_one(product_id)
    assert product is not None
    assert product.scan_error == ""
    assert [f.file_name for f in product.files] == ["putty-0.83.msi", "putty-0.85.msi"]
    latest = product.latest
    assert latest is not None
    assert (latest.version, latest.kind, latest.upgrade_code) == ("0.85", "msi", PUTTY_UPGRADE)
    assert len(latest.sha256) == 64

    calls: list[Path] = []
    monkeypatch.setattr(installer, "read", lambda path: calls.append(path) or fake_read(path))
    scanner.run_one(product_id)
    assert calls == []  # unverändert: nicht erneut geladen
    put(share / "putty", "putty-0.86.msi", f"msi|0.86.0.0|{PUTTY_UPGRADE}|PuTTY|Simon")
    again = scanner.run_one(product_id)
    assert len(calls) == 1
    assert again is not None
    assert again.latest is not None
    assert again.latest.version == "0.86"


def test_scan_reports_unreadable_files_and_folders(
    database: Database, settings: Settings, tmp_path: Path
) -> None:
    repository = SoftwareRepository(database)
    put(tmp_path / "kaputt", "setup.msi", "kaputt||||")
    broken = repository.add_product("Kaputt", str(tmp_path / "kaputt"), now=NOW)
    missing = repository.add_product("Fehlt", str(tmp_path / "gibt-es-nicht"), now=NOW)
    scanner = Scanner(database, settings.software)
    product = scanner.run_one(broken)
    assert product is not None
    assert product.latest is None
    assert product.files[0].error == "MSI nicht lesbar (Testfehler)"
    gone = scanner.run_one(missing)
    assert gone is not None
    assert gone.scan_error.startswith("Ordner nicht lesbar")


def test_unc_folders_need_the_read_account(database: Database, settings: Settings) -> None:
    repository = SoftwareRepository(database)
    product_id = repository.add_product(
        "PuTTY", r"\\dateiserver.example.com\software\putty", now=NOW
    )
    product = Scanner(database, settings.software).run_one(product_id)
    assert product is not None
    assert "Lesekonto" in product.scan_error


def test_list_asks_for_the_read_account_only_with_unc_folders(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    database.migrate()
    SoftwareRepository(database).add_product(
        "PuTTY", "//dateiserver.example.com/software/putty", now=NOW
    )
    login(client)
    assert "Für Freigaben fehlt das Lesekonto" in client.get("/software/").text


def test_root_folder_adds_subfolders_and_keeps_removed_ones_hidden(
    tmp_path: Path, share: Path
) -> None:
    settings = load_settings_api({**base_env(tmp_path), "SOFTWARE_ROOT": str(share)})
    database = Database(settings.database_path)
    database.migrate()
    scanner = Scanner(database, settings.software)
    assert scanner.run()
    repository = SoftwareRepository(database)
    products = repository.list_products()
    assert sorted(p.name for p in products) == ["notepad++", "putty"]
    assert all(p.origin == ORIGIN_ROOT and p.scanned_at for p in products)
    putty = next(p for p in products if p.name == "putty")
    repository.delete_product(putty.id)
    scanner.run()
    assert [p.name for p in repository.list_products()] == ["notepad++"]
    # Von Hand wieder angelegt, kommt es zurück.
    assert repository.add_product("PuTTY", putty.folder, now=NOW) == putty.id


# --- Zuordnung und Updates --------------------------------------------------------------


def test_msi_is_assigned_by_upgrade_code_exe_needs_a_confirmed_rule(
    database: Database, settings: Settings, share: Path
) -> None:
    inventory(database)
    inventory(
        database,
        "web02.firma.example",
        [{"name": "Notepad++ (64-bit x64)", "version": "8.9.9.1", "publisher": "Notepad++ Team"}],
    )
    repository = SoftwareRepository(database)
    putty = repository.add_product("PuTTY", str(share / "putty"), now=NOW)
    npp = repository.add_product("Notepad++", str(share / "notepad++"), now=NOW)
    scanner = Scanner(database, settings.software)
    scanner.run_one(putty)
    scanner.run_one(npp)

    updates = repository.updates()
    assert [(u.product, u.system, u.installed, u.available) for u in updates] == [
        ("PuTTY", "app01.firma.example", "0.83.0.0", "0.85")
    ]
    product = repository.get_product(npp)
    assert product is not None
    assert not product.is_assigned
    proposals = repository.proposals(product)
    assert proposals[0].uninstall_key == "Notepad++"
    assert proposals[0].publisher == "Notepad++ Team"
    assert proposals[0].systems == 1  # web02 meldet keinen Schlüssel: eigener Vorschlag

    repository.set_rule(npp, key="", name="Notepad++", publisher="Notepad++ Team")
    updates = repository.updates()
    assert [(u.product, u.system, u.installed, u.available) for u in updates] == [
        ("Notepad++", "app01.firma.example", "8.9.8", "8.9.9.1"),
        ("PuTTY", "app01.firma.example", "0.83.0.0", "0.85"),
    ]
    product = repository.get_product(npp)
    assert product is not None
    states = {i.entry.system: i for i in repository.installations(product)}
    assert states["web02.firma.example"].update is False
    assert states["web02.firma.example"].available == "8.9.9.1"
    system_id = SystemRepository(database).find_by_name("app01.firma.example").id
    assert [u.product for u in repository.updates_for_system(system_id)] == ["Notepad++", "PuTTY"]

    repository.set_rule(npp, key="", name="", publisher="")
    assert [u.product for u in repository.updates()] == ["PuTTY"]


def test_rule_by_key_and_publisher_mismatch() -> None:
    from infraportal.software.repository import Product

    product = Product(
        1, "Notepad++", "/x", "manual", "", "Notepad++", "Notepad++ Team", True, NOW, None, ""
    )
    entry = Installed(1, "s", "Notepad++ (x64)", "8.9", "Fremd", "npp", "")
    assert not product.matches(entry)
    by_key = Product(1, "Notepad++", "/x", "manual", "npp", "", "", True, NOW, None, "")
    assert by_key.matches(entry)
    unconfirmed = Product(1, "Notepad++", "/x", "manual", "npp", "", "", False, NOW, None, "")
    assert not unconfirmed.matches(entry)


# --- Oberfläche --------------------------------------------------------------------------


def test_admin_adds_product_confirms_rule_and_sees_updates(
    client: TestClient, settings: Settings, share: Path
) -> None:
    inventory(Database(settings.database_path))
    login(client)
    home = client.get("/").text
    assert 'href="/software/"' in home
    empty = client.get("/software/")
    assert "Noch keine Produkte erfasst." in empty.text
    assert "Für Freigaben fehlt das Lesekonto" not in empty.text  # kein UNC-Ordner

    form = client.get("/software/products/new")
    bad = client.post(
        "/software/products/new",
        data={"name": "", "folder": "software", "csrf_token": csrf_from(form.text)},
    )
    assert bad.status_code == 400
    assert "<title>Fehler:" in bad.text
    assert 'aria-invalid="true"' in bad.text

    done = client.post(
        "/software/products/new",
        data={
            "name": "Notepad++",
            "folder": str(share / "notepad++"),
            "team": "Betrieb",
            "csrf_token": csrf_from(form.text),
        },
        follow_redirects=False,
    )
    assert done.status_code == 303
    detail = client.get(done.headers["location"])
    assert "Das Produkt wurde angelegt und eingelesen." in detail.text
    assert "npp.8.9.9.1.exe" in detail.text
    assert "liesmich.txt" not in detail.text
    assert "Zuordnung prüfen" in detail.text
    assert "Vorschläge aus dem Inventar" in detail.text

    rule = client.post(
        "/software/products/1/rule",
        data={
            "key": "Notepad++",
            "name": "Notepad++",
            "publisher": "Notepad++ Team",
            "csrf_token": csrf_from(detail.text),
        },
        follow_redirects=False,
    )
    assert rule.status_code == 303
    after = client.get("/software/products/1").text
    assert "Bestätigte Regel" in after
    assert "Vorschläge aus dem Inventar" not in after
    assert "Update auf 8.9.9.1" in after

    updates = client.get("/software/updates").text
    assert "app01.firma.example" in updates
    assert "8.9.9.1" in updates
    assert 'href="/systems/systems/1"' in updates
    system = client.get("/systems/systems/1").text
    assert "Verfügbare Updates" in system
    assert 'href="/software/products/1"' in system
    # Seit 2.5.0: Knopf neben der installierten Anwendung, der Server ist vorgewählt.
    assert "<th>Update</th>" in system
    row = system.split('<td data-label="Update"><a ')[1].split("</td>")[0]
    assert 'href="/software/products/1/install?system=1"' in row
    assert "Update auf 8.9.9.1" in row
    install = client.get("/software/products/1/install?system=1").text
    assert 'value="1" checked' in install

    entries = client.get("/admin/audit").text
    assert "Software-Zuordnung bestätigen" in entries


def test_read_only_users_read_but_do_not_change(
    client: TestClient, settings: Settings, share: Path
) -> None:
    database = Database(settings.database_path)
    database.migrate()
    SoftwareRepository(database).add_product("PuTTY", str(share / "putty"), now=NOW)
    Repository(database).create_user("mit", OTHER, ROLE_VIEWER, apps=["software"])
    login(client, "mit", OTHER)
    assert client.get("/software/").status_code == 200
    page = client.get("/software/products/1")
    assert page.status_code == 200
    assert "/software/products/1/delete" not in page.text
    assert client.get("/software/products/1/delete").status_code == 403
    assert client.get("/software/products/new").status_code == 403
    token = csrf_from(client.get("/account").text)
    assert client.post("/software/scan", data={"csrf_token": token}).status_code == 403
    assert (
        client.post("/software/products/1/delete", data={"csrf_token": token, "confirm": "1"})
    ).status_code == 403


def test_delete_needs_confirmation(client: TestClient, settings: Settings, share: Path) -> None:
    database = Database(settings.database_path)
    database.migrate()
    SoftwareRepository(database).add_product("PuTTY", str(share / "putty"), now=NOW)
    login(client, "admin", TEST_PASSWORD)
    # Seit 1.45.0 wie in den anderen Anwendungen: Knopf in der Kopfzeile, Bestätigungsseite.
    assert 'href="/software/products/1/delete"' in client.get("/software/products/1").text
    confirm = client.get("/software/products/1/delete")
    assert "Produkt löschen?" in confirm.text
    assert "Die Dateien im Ordner bleiben unberührt." in confirm.text
    assert client.post("/software/products/1/delete", data={"csrf_token": "x"}).status_code == 403
    done = client.post(
        "/software/products/1/delete",
        data={"csrf_token": csrf_from(confirm.text)},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/software/?msg=deleted"
    assert SoftwareRepository(database).list_products() == []


# --- Echte Installer (nur mit INFRAPORTAL_TEST_INSTALLERS) -----------------------------


@pytest.mark.skipif(
    not os.environ.get("INFRAPORTAL_TEST_INSTALLERS"), reason="ohne echte Installer"
)
def test_real_installers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    folder = Path(os.environ["INFRAPORTAL_TEST_INSTALLERS"])
    npp = installer.read(folder / "npp.8.9.9.1.Installer.x64.exe")
    assert (npp.kind, versions.text(npp.version), npp.product_name) == (
        "nsis",
        "8.9.9.1",
        "Notepad++",
    )
    putty = installer.read(folder / "putty-64bit-0.85-installer.msi")
    assert (putty.kind, versions.text(putty.version), putty.upgrade_code) == (
        "msi",
        "0.85",
        PUTTY_UPGRADE,
    )
    assert putty.publisher == "Simon Tatham"


def test_only_admins_choose_the_folder_of_a_product(
    client: TestClient, settings: Settings, share: Path
) -> None:
    """Seit 2.8.0: Das Portal meldet sich am Dateiserver des Ordners mit dem Lesekonto an."""
    database = Database(settings.database_path)
    database.migrate()
    SoftwareRepository(database).add_product("PuTTY", str(share / "putty"), now=NOW)
    Repository(database).create_user("schreibt", OTHER, ROLE_USER, apps=["software"])
    login(client, "schreibt", OTHER)
    assert "/software/products/new" not in client.get("/software/").text
    assert client.get("/software/products/new").status_code == 403
    token = csrf_from(client.get("/account").text)
    new = client.post(
        "/software/products/new",
        data={"csrf_token": token, "name": "Fremd", "folder": "\\\\fremd.example\\x\\y"},
    )
    assert new.status_code == 403
    form = client.get("/software/products/1/edit")
    assert form.status_code == 200
    assert "readonly" in form.text
    assert "Den Ordner ändert ein Admin." in form.text
    saved = client.post(
        "/software/products/1/edit",
        data={
            "csrf_token": token,
            "name": "PuTTY neu",
            "team": "Betrieb",
            "folder": "\\\\fremd.example\\x\\y",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    product = SoftwareRepository(database).get_product(1)
    assert (product.name, product.folder) == ("PuTTY neu", str(share / "putty"))


def test_product_page_has_tabs_and_keeps_its_anchors(
    client: TestClient, settings: Settings, share: Path
) -> None:
    """Kopf und Reiter; die Kennungen sind die bisherigen Sprungmarken."""
    database = Database(settings.database_path)
    database.migrate()
    inventory(database)
    repository = SoftwareRepository(database)
    repository.add_product("PuTTY", str(share / "putty"), now=NOW)
    repository.add_product("Notepad++", str(share / "notepad++"), now=NOW)
    login(client)
    token = csrf_from(client.get("/account").text)
    assert client.post("/software/scan", data={"csrf_token": token}).status_code in (200, 303)
    page = client.get("/software/products/1").text
    keys = ["installiert", "soll", "zuordnung", "dateien", "installation"]
    positions = [page.index(f'<a id="tab-{key}" href="#{key}"') for key in keys]
    assert positions == sorted(positions)
    for key in keys:
        assert page.count(f'id="{key}"') == 1
        assert f'<div class="tab-panel" id="{key}" data-tab-panel>' in page
    assert "/-/static/tabs.js" in page
    assert page.count("data-tab-selected") == 1
    # Nach dem Speichern ist der Reiter des Formulars offen, auch ohne Anker in der Adresse.
    for message, key in (("rule_reset", "zuordnung"), ("required", "soll"), ("scanned", "dateien")):
        again = client.get(f"/software/products/1?msg={message}").text
        assert f'href="#{key}" data-tab-selected' in again, message
    # Ohne Zuordnung steht unter „Installiert auf“ nichts: dann ist „Zuordnung“ offen.
    unassigned = client.get("/software/products/2").text
    assert 'href="#zuordnung" data-tab-selected' in unassigned
    client.post("/logout", data={"csrf_token": token})
    Repository(database).create_user("mit", OTHER, ROLE_VIEWER, apps=["software"])
    login(client, "mit", OTHER)
    viewer = client.get("/software/products/1").text
    assert 'id="tab-installation"' not in viewer
    assert 'id="installation"' not in viewer
