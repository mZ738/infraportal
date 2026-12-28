"""Seit 3.46.0: „Sachgebiet fehlt“ ordnet auch Server, Zertifikate, Lizenzen, Pools und Zugänge
zu, mit Kopf-Haken „Alle“ und der Wahl „alle Einträge des Abschnitts“."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infraportal import teamgaps
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.licenses.models import CredentialInput, LicenseInput, PoolInput
from infraportal.licenses.repository import LicenseRepository

from ..conftest import base_env, csrf_from, login, make_client

STAMP = "2026-12-07T00:00:00Z"
CERT_COLUMNS = (
    "fingerprint_sha256, subject, issuer, serial_number, not_before, not_after,"
    " subject_alt_names_json, key_description, signature_algorithm, key_usage_json,"
    " extended_key_usage_json, is_ca, is_self_signed, pem, created_at, updated_at, label, archived"
)


def seed(database: Database) -> dict[str, int]:
    """Server, Zertifikate (eins archiviert), Lizenzen, Pools und Zugänge ohne Sachgebiet."""
    licenses = LicenseRepository(database)
    pool_free = licenses.save_pool(PoolInput(name="Pool frei"))
    pool_other = licenses.save_pool(PoolInput(name="Pool anders", team="Anders"))
    numbers = {
        "frei": licenses.save_license(LicenseInput(product="Frei")),
        "im-freien-pool": licenses.save_license(LicenseInput(product="Im freien Pool")),
        "im-anderen-pool": licenses.save_license(LicenseInput(product="Im anderen Pool")),
        "pool-frei": pool_free,
        "pool-anders": pool_other,
        "zugang": licenses.save_credential(CredentialInput(name="Token A")),
    }
    with database.transaction() as conn:
        conn.execute(
            "UPDATE licenses SET pool_id = ? WHERE id = ?", (pool_free, numbers["im-freien-pool"])
        )
        conn.execute(
            "UPDATE licenses SET pool_id = ? WHERE id = ?", (pool_other, numbers["im-anderen-pool"])
        )
        for number, name in enumerate(("app01", "app02", "db01"), start=1):
            conn.execute(
                "INSERT INTO servers (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (number, name, STAMP, STAMP),
            )
        for number, (label, archived) in enumerate((("web", 0), ("alt", 1)), start=1):
            conn.execute(
                f"INSERT INTO certificates (id, {CERT_COLUMNS}) VALUES"  # noqa: S608
                " (?, ?, 'CN=x', 'CN=y', ?, ?, ?, '[]', 'EC', 'sha256', '[]', '[]', 0, 0, 'pem',"
                " ?, ?, ?, ?)",
                (number, f"fp{number}", f"s{number}", STAMP, STAMP, STAMP, STAMP, label, archived),
            )
    return numbers


@pytest.fixture
def admin(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        database = Database(settings.database_path)
        database.migrate()
        numbers = seed(database)
        assert login(client).status_code == 303
        yield client, settings, numbers


def teams(settings, table: str, column: str = "name") -> dict[str, str]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return dict(conn.execute(f"SELECT {column}, team FROM {table}").fetchall())  # noqa: S608


def post(client, **data: str):
    token = csrf_from(client.get("/admin/team").text)
    return client.post(
        "/admin/team/zuordnen", data={"csrf_token": token, **data}, follow_redirects=False
    )


def test_new_sections_have_checkboxes_and_select_all(admin) -> None:
    client, _, _ = admin
    page = client.get("/admin/team").text
    for key in ("servers", "certificates", "licenses", "pools", "credentials"):
        assert f'data-select-all="{key}"' in page
        assert f'data-select="{key}"' in page
    assert "select-all.js" in page
    # Weniger Einträge als angezeigt: keine Wahl „alle Einträge“ nötig.
    assert 'name="all"' not in page


def test_client_nets_are_no_gap(admin) -> None:
    """Client-Netze haben kein Sachgebiet (für alle sichtbar): nicht gelistet, nie zugeordnet."""
    client, settings, _ = admin
    with closing(sqlite3.connect(settings.database_path)) as conn, conn:
        conn.execute(
            "INSERT INTO servers (id, name, kind, created_at, updated_at)"
            " VALUES (9, 'VPN-Pool Aussen', 'client_net', ?, ?)",
            (STAMP, STAMP),
        )
    page = client.get("/admin/team").text
    assert "app01" in page
    assert "VPN-Pool Aussen" not in page
    assert post(client, section="servers", all="1", team="Betrieb").status_code == 303
    # Gezielt gewählt: nichts zuzuordnen, die Seite kommt mit Fehler zurück.
    assert post(client, section="servers", **{"id-9": "9"}, team="Betrieb").status_code != 303
    assert teams(settings, "servers")["VPN-Pool Aussen"] == ""
    assert teams(settings, "servers")["app01"] == "Betrieb"


def test_servers_and_certificates(admin) -> None:
    client, settings, _ = admin
    answer = post(client, section="servers", **{"id-1": "1", "id-3": "3"}, team="Betrieb")
    assert answer.status_code == 303
    # Die Weiterleitung den Abschnitt: sein Reiter bleibt vorn.
    assert answer.headers["location"].endswith("msg=teams_assigned&section=servers")
    assert teams(settings, "servers") == {"app01": "Betrieb", "app02": "", "db01": "Betrieb"}
    # Archivierte Zertifikate bleiben aus, auch mit „alle“.
    assert post(client, section="certificates", all="1", team="Betrieb").status_code == 303
    assert teams(settings, "certificates", "label") == {"web": "Betrieb", "alt": ""}
    with closing(sqlite3.connect(settings.database_path)) as conn:
        (target,) = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Sachgebiet zuordnen' ORDER BY id DESC"
        ).fetchone()
    assert target == "Betrieb (1): web"


def test_all_takes_entries_beyond_the_page(admin, monkeypatch: pytest.MonkeyPatch) -> None:
    client, settings, _ = admin
    monkeypatch.setattr(teamgaps, "MAX_ROWS", 2)
    page = client.get("/admin/team").text
    assert "Alle 3 Einträge dieses Abschnitts ohne Sachgebiet, auch die 1 nicht angezeigten" in page
    assert post(client, section="servers", all="1", team="Betrieb").status_code == 303
    assert set(teams(settings, "servers").values()) == {"Betrieb"}


def test_licenses_must_fit_their_pool(admin) -> None:
    client, settings, numbers = admin
    answer = post(
        client,
        section="licenses",
        all="1",
        team="Betrieb",
    )
    assert answer.headers["location"].endswith("msg=teams_assigned_skipped&section=licenses")
    assert teams(settings, "licenses", "product") == {
        "Frei": "Betrieb",
        "Im freien Pool": "Betrieb",
        "Im anderen Pool": "",
    }
    # Nur der unpassende gewählt: Fehler am Feld, nichts geändert.
    refused = post(
        client,
        section="licenses",
        **{f"id-{numbers['im-anderen-pool']}": str(numbers["im-anderen-pool"])},
        team="Betrieb",
    )
    assert refused.status_code == 400
    assert "Lizenz in einem Pool mit anderem Sachgebiet" in refused.text


def test_pool_passes_its_team_to_licenses(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    numbers = seed(database)
    result = teamgaps.assign(database, "pools", [numbers["pool-frei"]], "Betrieb")
    assert result.names == ("Pool frei",)
    item = LicenseRepository(database).license(numbers["im-freien-pool"])
    assert item is not None
    assert item.team == "Betrieb"
    # Eine Lizenz mit anderem Sachgebiet hält ihren Pool zurück.
    with database.transaction() as conn:
        conn.execute("UPDATE license_pools SET team = '' WHERE id = ?", (numbers["pool-frei"],))
        conn.execute(
            "UPDATE licenses SET team = 'Anders' WHERE id = ?", (numbers["im-freien-pool"],)
        )
    blocked = teamgaps.assign(database, "pools", [numbers["pool-frei"]], "Betrieb")
    assert (blocked.names, blocked.skipped) == ((), 1)
    assert "anderen Sachgebiets" in blocked.reason


def test_credentials(admin) -> None:
    client, settings, numbers = admin
    answer = post(client, section="credentials", **{f"id-{numbers['zugang']}": "x"}, team="Betrieb")
    # Kennung nicht als Zahl: nichts gewählt.
    assert answer.status_code == 400
    answer = post(
        client,
        section="credentials",
        **{f"id-{numbers['zugang']}": str(numbers["zugang"])},
        team="Betrieb",
    )
    assert answer.status_code == 303
    assert teams(settings, "credentials") == {"Token A": "Betrieb"}


def test_sections_are_tabs_with_counts_and_keep_their_anchors(admin) -> None:
    """Je Abschnitt ein Reiter statt eines Kastens je Abschnitt."""
    client, _, _ = admin
    page = client.get("/admin/team").text
    keys = ["servers", "certificates", "licenses", "pools", "credentials"]
    positions = [page.index(f'<a id="tab-{key}" href="#{key}"') for key in keys]
    assert positions == sorted(positions)
    for key in keys:
        # Die Kennung des Reiters ist die bisherige Sprungmarke des Abschnitts.
        assert page.count(f'id="{key}"') == 1
        assert f'<div class="tab-panel" id="{key}" data-tab-panel>' in page
    assert 'href="#servers" data-tab-selected>Server <span class="tab-count">' in page
    assert page.count("data-tab-selected") == 1
    assert "/-/static/tabs.js" in page
    # Feld und Knopf stehen in einer Leiste, die am unteren Fensterrand sichtbar bleibt.
    bar = page.index('<div class="inline-form form-bar bar-line" id="servers-ids">')
    assert bar < page.index('id="servers-team"') < page.index("Zuordnen</button>", bar)
    assert page.count('class="inline-form form-bar bar-line"') == len(keys)
    # Bis 720 px ist die Leiste einzeilig: Die Beschriftung bleibt im Label (für Screenreader),
    # sichtbar steht dann der Platzhalter im Feld.
    hidden = '<span class="bar-label">Sachgebiet für die ausgewählten</span>'
    assert '<label for="servers-team">' + hidden in page
    field = page[page.index('<input type="text" id="servers-team"') :]
    assert 'placeholder="Sachgebiet"' in field[: field.index(">")]
    # Nach dem Zuordnen und bei einem Fehler steht der Abschnitt vorn, in dem gearbeitet wurde.
    again = client.get("/admin/team?msg=teams_assigned&section=licenses").text
    assert 'href="#licenses" data-tab-selected' in again
    bad = post(client, section="certificates", team="Betrieb")
    assert bad.status_code == 400
    assert 'href="#certificates" data-tab-selected' in bad.text
    # Die Meldung am Feld steht außerhalb der verborgenen Beschriftung, also auch schmal sichtbar.
    hidden = '<span class="bar-label">Sachgebiet für die ausgewählten</span>'
    assert hidden + '<span class="field-error" id="certificates-ids-error">' in bad.text
    assert bad.text.count("data-tab-selected") == 1
