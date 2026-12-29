"""Lizenzen und Zugänge: „Wo läuft dieses Konto?“ und Konten in keinem Zugang."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.licenses.accounts import (
    Account,
    AccountUse,
    Inventory,
    credential_account,
    parse_account,
    unassigned,
    uses_of,
)
from infraportal.licenses.models import (
    CRED_SERVICE,
    CRED_TOKEN,
    Credential,
    CredentialInput,
    SystemRef,
)
from infraportal.licenses.repository import LicenseRepository
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository

from ..conftest import base_env, login, make_client, only_apps

OTHER = "Ein-anderes-Passwort-2026!"
MOMENT = datetime(2026, 12, 1, tzinfo=UTC)


def use(account: str, server: int = 1, name: str = "Dienst A") -> AccountUse:
    names = frozenset({f"srv{server}", f"srv{server}.example.org"})
    return AccountUse(server, f"srv{server}", names, "Dienst", name, name, "läuft", account, MOMENT)


def credential(name: str, number: int = 1, servers: tuple[int, ...] = (), **changes) -> Credential:
    return Credential(
        **{
            "id": number,
            "name": name,
            "kind": CRED_SERVICE,
            "service": "",
            "owner": "",
            "expires_on": date(2027, 1, 1),
            "source": "manual",
            "source_key": "",
            "detail": "",
            "disabled": False,
            "missing": False,
            "last_seen_at": None,
            "note": "",
            "warn_days": None,
            "critical_days": None,
            "created_at": MOMENT,
            "updated_at": MOMENT,
            "systems": tuple(SystemRef(n, f"srv{n}") for n in servers),
            **changes,
        }
    )


# --- Schreibweisen ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "LocalSystem",
        "SYSTEM",
        "Lokales System",
        "NT AUTHORITY\\NetworkService",
        "NT-AUTORITÄT\\Netzwerkdienst",
        "NT-AUTORITÄT\\SYSTEM",
        "NT SERVICE\\MSSQLSERVER",
        "IIS APPPOOL\\Beispiel",
        "Lokaler Dienst",
        "Netzwerkdienst",
        "S-1-5-18",
        "VORDEFINIERT\\Administratoren",
    ],
)
def test_builtin_accounts_do_not_count(raw: str) -> None:
    assert parse_account(raw) is None


def test_spellings_are_taken_apart() -> None:
    assert parse_account("BEISPIEL\\Svc_Backup") == Account("beispiel", "svc_backup")
    assert parse_account("svc_backup@Beispiel.example.org.") == Account(
        "beispiel.example.org", "svc_backup"
    )
    assert parse_account(".\\svc") == Account(".", "svc")
    assert parse_account("svc") == Account("", "svc")


def test_only_names_that_look_like_accounts() -> None:
    assert credential_account(credential("Dienstkonto Sicherung")) is None
    assert credential_account(credential("svc_backup")) == Account("", "svc_backup")


@pytest.mark.parametrize(
    ("name", "account", "sure"),
    [
        ("BEISPIEL\\svc", "beispiel\\SVC", True),
        ("BEISPIEL\\svc", "svc@beispiel.example.org", True),
        ("svc@beispiel.example.org", "BEISPIEL\\svc", True),
        # NetBIOS-Name und voller Name dürfen verschieden lauten.
        ("ANDERS\\svc", "svc@beispiel.example.org", False),
        ("svc", "BEISPIEL\\svc", False),
        ("BEISPIEL\\svc", "FREMD\\svc", None),
        ("BEISPIEL\\svc", ".\\svc", None),
        ("svc", ".\\svc", False),
        ("SRV1\\svc", ".\\svc", True),
        ("SRV2\\svc", ".\\svc", None),
        ("BEISPIEL\\svc", "BEISPIEL\\svc2", None),
    ],
)
def test_same_account_in_different_spellings(name: str, account: str, sure: bool | None) -> None:
    found = uses_of(credential(name), Inventory((use(account),)))
    assert [match.sure for match in found] == ([] if sure is None else [sure])


def test_local_accounts_are_kept_apart_by_server() -> None:
    inventory = Inventory((use(".\\svc", 1), use("SRV2\\svc", 2), use("svc", 3)))
    # Mit verknüpftem Server gilt der Zugang nur dort.
    found = uses_of(credential(".\\svc", servers=(1,)), inventory)
    assert [(m.use.server, m.sure) for m in found] == [("srv1", True)]
    rows = unassigned(inventory, [], [])
    assert [(row.account, row.local_on) for row in rows] == [
        ("svc", ""),
        (".\\svc", "srv1"),
        ("SRV2\\svc", "srv2"),
    ]


def test_unassigned_counts_hidden_credentials_without_naming_them() -> None:
    inventory = Inventory((use("BEISPIEL\\a"), use("BEISPIEL\\b"), use("BEISPIEL\\c")))
    known = credential("BEISPIEL\\a", 1)
    hidden = credential("b", 2)
    seen = credential("c", 3)
    rows = unassigned(inventory, [known, hidden, seen], [known, seen])
    assert [(row.account, [item.id for item in row.maybe]) for row in rows] == [
        ("BEISPIEL\\b", []),
        ("BEISPIEL\\c", [3]),
    ]


# --- Seiten -------------------------------------------------------------------------------------


def fill(database: Database) -> None:
    stamp = "2026-12-01T10:00:00Z"
    with database.transaction() as conn:
        for number, team, tasks in ((1, "Betrieb", 1), (2, "Netz", 0)):
            conn.execute(
                "INSERT INTO systems (id, name, fqdn, os_family, report_count, tasks_reported,"
                " first_report_at, last_report_at) VALUES (?, ?, '', 'windows', 1, ?, ?, ?)",
                (number, f"srv{number}", tasks, stamp, stamp),
            )
            conn.execute(
                "INSERT INTO servers (name, system_id, team, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (f"srv{number}", number, team, stamp, stamp),
            )
            conn.executemany(
                "INSERT INTO system_services (system_id, name, display_name, status, start_type,"
                " account) VALUES (?, ?, ?, 'Running', 'Auto', ?)",
                [
                    (number, "bak", "Sicherung", "BEISPIEL\\svc_backup"),
                    (number, "spool", "Druck", "LocalSystem"),
                    (number, "eigen", f"Eigener Dienst {number}", f"BEISPIEL\\svc_neu{number}"),
                ],
            )
        conn.execute(
            "INSERT INTO system_tasks (system_id, path, enabled, state, account)"
            " VALUES (1, '\\Nachts', 0, 'Disabled', 'svc_backup@beispiel.example.org')"
        )


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[tuple[TestClient, Database, int]]:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    fill(database)
    item = LicenseRepository(database).save_credential(
        CredentialInput(name="BEISPIEL\\svc_backup", kind=CRED_SERVICE, team="Betrieb")
    )
    users = Repository(database)
    users.create_user("nutzt", OTHER, ROLE_USER, apps=["licenses", "systems"])
    users.create_user("liest", OTHER, ROLE_VIEWER, apps=["licenses", "systems"])
    users.create_user("ohne", OTHER, ROLE_USER, apps=["licenses"])
    users.create_user("netz", OTHER, ROLE_USER, apps=["licenses", "systems"])
    users.set_teams("netz", ("Netz",), restricted=True)
    with make_client(settings) as client:
        yield client, database, getattr(item, "id", item)


def sign_in(client: TestClient, name: str) -> None:
    client.cookies.clear()
    assert login(client, name, OTHER).status_code == 303


def test_credential_shows_where_the_account_runs(portal) -> None:
    client, _, number = portal
    for name in ("nutzt", "liest"):
        sign_in(client, name)
        section = client.get(f"/licenses/credentials/{number}").text.split('id="konto"')[1]
        section = section.split("</section>")[0]
        assert "Wo läuft dieses Konto?" in section
        assert section.count('data-label="Name">Sicherung<') == 2
        assert r">\Nachts<" in section
        assert "ausgeschaltet" in section
        assert "01.12.2026" in section
        assert "Druck" not in section
        # Was die Abfrage nicht sieht, steht dabei.
        assert "nur mit Administratorrechten" in section
        assert "Auf 1 von 2 Windows-Servern fehlen sie: srv2" in section
        assert "Skripten und Konfigurationsdateien" in section


def test_other_kinds_have_no_section(portal) -> None:
    client, database, _ = portal
    LicenseRepository(database).save_credential(
        CredentialInput(name="svc_backup", kind=CRED_TOKEN, team="Betrieb")
    )
    sign_in(client, "nutzt")
    assert 'id="konto"' not in client.get("/licenses/credentials/2").text


def test_accounts_without_credential(portal) -> None:
    client, database, _ = portal
    sign_in(client, "liest")
    page = client.get("/licenses/konten").text
    assert "svc_neu1" in page
    assert "svc_neu2" in page
    assert "svc_backup" not in page
    assert "LocalSystem</" not in page
    assert "Zugang anlegen" not in page
    assert "Kein Konto passt" in client.get("/licenses/konten?q=gibtsnicht").text
    export = client.get("/licenses/konten.csv?q=srv1")
    assert export.status_code == 200
    assert "svc_neu1" in export.text
    assert "svc_neu2" not in export.text
    with database.connect() as conn:
        row = conn.execute("SELECT action, target FROM audit_log ORDER BY id DESC").fetchone()
    assert tuple(row) == ("Konten ohne Zugang exportieren", "1 Konten")
    sign_in(client, "nutzt")
    assert "Zugang anlegen" in client.get("/licenses/konten").text
    form = client.get("/licenses/credentials/new?konto=BEISPIEL%5Csvc_neu1&server=srv1").text
    assert r'value="BEISPIEL\svc_neu1"' in form
    assert 'value="srv1"' in form


def test_needs_the_systems_application(portal, tmp_path: Path) -> None:
    client, _, number = portal
    sign_in(client, "ohne")
    assert client.get("/licenses/konten").status_code == 404
    assert client.get("/licenses/konten.csv").status_code == 404
    page = client.get(f"/licenses/credentials/{number}").text
    assert 'id="konto"' not in page
    assert "/licenses/konten" not in page
    settings = load_settings({**base_env(tmp_path), **only_apps("licenses")})
    with make_client(settings) as alone:
        assert login(alone, "nutzt", OTHER).status_code == 303
        assert alone.get("/licenses/konten").status_code == 404


def test_team_restriction_on_both_sides(portal) -> None:
    client, _, number = portal
    sign_in(client, "netz")
    # Fremder Zugang: nicht zu öffnen; sein Konto gilt trotzdem als bekannt.
    assert client.get(f"/licenses/credentials/{number}").status_code == 404
    page = client.get("/licenses/konten").text
    assert "svc_neu2" in page
    assert "svc_neu1" not in page
    assert "srv1" not in page
    assert "svc_backup" not in page
    assert "Gezeigt werden nur Server deiner" in page
