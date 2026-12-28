"""Seit 3.46.0: Sammelbearbeitung in Lizenzen, Pools und Zugängen (bulkedit.py, Stufe 2)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infraportal import bulkedit
from infraportal.bulkedit import MODE_ADD, MODE_REMOVE, MODE_REPLACE, BulkField, Change
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.fielderrors import FormError
from infraportal.licenses.models import CredentialInput, LicenseInput, PoolInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository

from ..conftest import base_env, csrf_from, login, make_client

OTHER = "Ein-anderes-Passwort-2026!"
TENANTS = BulkField("tenants", "Mandant", multi=True)
TEAM = BulkField("team", "Sachgebiet", required=True, team=True)


# -- Baustein -------------------------------------------------------------------------------


def test_modes_for_fields_with_several_values() -> None:
    assert Change(TENANTS, MODE_ADD, "B, c").apply("a, b") == "a, b, c"
    assert Change(TENANTS, MODE_REMOVE, "A").apply("a, b") == "b"
    assert Change(TENANTS, MODE_REPLACE, "x").apply("a, b") == "x"
    assert Change(TEAM, MODE_REPLACE, "Netz").apply("Team A") == "Netz"


def test_parse_checks_field_and_value() -> None:
    fields = (TEAM, TENANTS)
    with pytest.raises(FormError) as missing:
        bulkedit.parse({"field": "gibtsnicht"}, fields)
    assert "field" in missing.value.errors
    with pytest.raises(FormError) as empty:
        bulkedit.parse({"field": "team", "value": " "}, fields)
    assert "Pflicht" in empty.value.errors["value"]
    with pytest.raises(FormError):
        bulkedit.parse({"field": "tenants", "mode": MODE_ADD, "value": ""}, fields)
    cleared = bulkedit.parse({"field": "tenants", "mode": MODE_REPLACE, "value": ""}, fields)
    assert cleared.value == ""
    single = bulkedit.parse({"field": "team", "mode": MODE_ADD, "value": " Netz  Ost "}, fields)
    assert (single.mode, single.value) == (MODE_REPLACE, "Netz Ost")
    tidy = bulkedit.parse({"field": "tenants", "mode": "x", "value": "a,, A ,b"}, fields)
    assert (tidy.mode, tidy.value) == (MODE_ADD, "a, b")


def test_preview_and_audit_text() -> None:
    change = Change(TEAM, MODE_REPLACE, "Netz")
    result = bulkedit.preview(
        change,
        [
            bulkedit.Item(1, "Eins", "Team A"),
            bulkedit.Item(2, "Zwei", "Netz"),
            bulkedit.Item(3, "Drei", "Team A", "im Pool"),
        ],
    )
    assert [row.id for row in result.changed] == [1]
    assert [row.id for row in result.skipped] == [3]
    assert result.unchanged == 1
    assert bulkedit.audit_target(result) == "Sachgebiet: Netz (1): Eins; 1 übersprungen"


# -- Seiten ---------------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        database = Database(settings.database_path)
        licenses = LicenseRepository(database)
        pool = licenses.save_pool(PoolInput(name="Kontingent", team="Team A"))
        ids = {
            "Editor": licenses.save_license(LicenseInput("Editor", team="Team A", tenants="A")),
            "Archiv": licenses.save_license(LicenseInput("Archiv", team="Team A")),
            "Pooled": licenses.save_license(LicenseInput("Pooled", team="Team A", pool_id=pool)),
            "Netzlizenz": licenses.save_license(LicenseInput("Netzlizenz", team="Netz")),
        }
        creds = {
            name: licenses.save_credential(CredentialInput(name, team="Team A"))
            for name in ("Token A", "Token B")
        }
        assert login(client).status_code == 303
        yield client, settings, licenses, ids, pool, creds


def column(settings, table: str, column: str) -> dict[str, object]:
    key = "product" if table == "licenses" else "name"
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return dict(conn.execute(f"SELECT {key}, {column} FROM {table}").fetchall())  # noqa: S608


def audit(settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE '%Sammeländerung'"
        ).fetchall()


def bulk(client, path: str, ids, **data: str):
    token = csrf_from(client.get(f"/licenses/{path}").text)
    form: dict[str, object] = {"csrf_token": token, **data}
    if ids:
        form["id"] = [str(number) for number in ids]
    return client.post(f"/licenses/{path}/bulk", data=form, follow_redirects=False)


def confirm(client, path: str, ids, **data: str):
    preview = bulk(client, path, ids, **data)
    assert preview.status_code == 200, preview.text
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    return bulk(client, path, ids, **data, step="apply", signature=signature)


def test_lists_have_checkboxes_and_bar(app) -> None:
    client, *_ = app
    for path in ("licenses", "pools", "credentials"):
        page = client.get(f"/licenses/{path}").text
        assert 'id="bulk"' in page
        assert 'data-select-all="rows"' in page
        assert 'name="id"' in page
        assert "/-/static/bulk-edit.js" in page
        # Seit 3.47.1: Leiste erst mit dem ersten Haken, das Merkmal dafür muss in der Seite
        # stehen und vor den übrigen Skripten ohne defer geladen werden.
        assert 'data-bulk-bar="rows"' in page
        ready = page.index("/-/static/bulk-ready.js")
        assert ready < page.index("/-/static/select-all.js")
        assert "defer" not in page[ready : page.index("</script>", ready)]


def test_viewer_has_no_bar_and_may_not_post(app) -> None:
    client, settings, _licenses, ids, *_ = app
    Repository(Database(settings.database_path)).create_user(
        "leser", OTHER, ROLE_VIEWER, must_change_password=False
    )
    client.cookies.clear()
    assert login(client, "leser", OTHER).status_code == 303
    page = client.get("/licenses/licenses").text
    assert 'id="bulk"' not in page
    token = csrf_from(page)
    answer = client.post(
        "/licenses/licenses/bulk",
        data={"csrf_token": token, "id": str(ids["Editor"]), "field": "team", "value": "Netz"},
    )
    assert answer.status_code == 403


def test_preview_does_not_write_and_confirm_does(app) -> None:
    client, settings, _licenses, ids, *_ = app
    chosen = [ids["Editor"], ids["Archiv"], ids["Pooled"]]
    preview = bulk(client, "licenses", chosen, field="team", value="Netz")
    assert preview.status_code == 200
    assert "<strong>2</strong> ändern sich" in preview.text
    assert "im Pool „Kontingent“ mit Sachgebiet „Team A“" in preview.text
    assert column(settings, "licenses", "team")["Editor"] == "Team A"
    done = confirm(client, "licenses", chosen, field="team", value="Netz")
    assert done.status_code == 303
    assert done.headers["location"] == "/licenses/licenses?msg=bulk_saved"
    teams = column(settings, "licenses", "team")
    assert (teams["Editor"], teams["Archiv"], teams["Pooled"]) == ("Netz", "Netz", "Team A")
    assert audit(settings) == [
        ("Lizenzen: Sammeländerung", "Sachgebiet: Netz (2): Archiv, Editor; 1 übersprungen")
    ]


def test_confirm_only_what_was_previewed(app) -> None:
    client, settings, _licenses, ids, *_ = app
    answer = bulk(
        client,
        "licenses",
        [ids["Editor"]],
        field="team",
        value="Netz",
        step="apply",
        signature="falsch",
    )
    assert answer.status_code == 200
    assert "Bestätigen: 1 ändern" in answer.text
    assert column(settings, "licenses", "team")["Editor"] == "Team A"


def test_tenants_add_and_remove(app) -> None:
    client, settings, _licenses, ids, *_ = app
    chosen = [ids["Editor"], ids["Archiv"]]
    confirm(client, "licenses", chosen, field="tenants", mode="add", value="B")
    tenants = column(settings, "licenses", "tenants")
    assert (tenants["Editor"], tenants["Archiv"]) == ("A, B", "B")
    confirm(client, "licenses", chosen, field="tenants", mode="remove", value="a")
    tenants = column(settings, "licenses", "tenants")
    assert (tenants["Editor"], tenants["Archiv"]) == ("B", "B")


def test_pool_by_name_must_fit_the_team(app) -> None:
    client, settings, _licenses, ids, pool, _creds = app
    unknown = bulk(client, "licenses", [ids["Editor"]], field="pool", value="Gibt es nicht")
    assert unknown.status_code == 400
    assert "Pool „Gibt es nicht“ gibt es nicht" in unknown.text
    chosen = [ids["Editor"], ids["Netzlizenz"]]
    confirm(client, "licenses", chosen, field="pool", value="kontingent")
    pools = column(settings, "licenses", "pool_id")
    assert (pools["Editor"], pools["Netzlizenz"]) == (pool, None)
    confirm(client, "licenses", [ids["Editor"], ids["Pooled"]], field="pool", value="")
    pools = column(settings, "licenses", "pool_id")
    assert (pools["Editor"], pools["Pooled"]) == (None, None)


def test_all_hits_of_the_filter(app) -> None:
    client, settings, *_ = app
    token = csrf_from(client.get("/licenses/licenses?q=iv").text)
    form = {"csrf_token": token, "all": "1", "f_q": "iv", "field": "responsible", "value": "Ute"}
    preview = client.post("/licenses/licenses/bulk", data=form)
    assert "1 Eintrag ausgewählt (alle Treffer des Filters)" in preview.text
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    done = client.post(
        "/licenses/licenses/bulk",
        data={**form, "step": "apply", "signature": signature},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/licenses/licenses?q=iv&msg=bulk_saved"
    responsible = column(settings, "licenses", "responsible")
    assert responsible == {"Editor": "", "Archiv": "Ute", "Pooled": "", "Netzlizenz": ""}


def test_nothing_chosen(app) -> None:
    client, *_ = app
    answer = bulk(client, "licenses", [], field="team", value="Netz")
    assert answer.status_code == 400
    assert "Keine Einträge ausgewählt" in answer.text


def test_pool_team_passes_to_members_without_team(app) -> None:
    client, settings, licenses, ids, pool, _creds = app
    with licenses.database.transaction() as conn:
        conn.execute("UPDATE licenses SET team = '' WHERE id = ?", (ids["Pooled"],))
    confirm(client, "pools", [pool], field="team", value="Netz")
    assert column(settings, "license_pools", "team") == {"Kontingent": "Netz"}
    assert column(settings, "licenses", "team")["Pooled"] == "Netz"


def test_pool_with_members_of_another_team_is_skipped(app) -> None:
    client, settings, _licenses, _ids, pool, _creds = app
    preview = bulk(client, "pools", [pool], field="team", value="Netz")
    assert "Lizenzen mit anderem Sachgebiet: Pooled" in preview.text
    assert "Bestätigen" not in preview.text
    assert column(settings, "license_pools", "team") == {"Kontingent": "Team A"}


def test_credentials_owner(app) -> None:
    client, settings, _licenses, _ids, _pool, creds = app
    confirm(client, "credentials", creds.values(), field="owner", value="Team Ost")
    assert column(settings, "credentials", "owner") == {
        "Token A": "Team Ost",
        "Token B": "Team Ost",
    }
    assert audit(settings) == [
        ("Zugänge: Sammeländerung", "Besitzer: Team Ost (2): Token A, Token B")
    ]


def test_restricted_user_only_own_team_and_entries(app) -> None:
    client, settings, _licenses, ids, *_ = app
    repository = Repository(Database(settings.database_path))
    repository.create_user("nutzer", OTHER, ROLE_USER, must_change_password=False)
    repository.set_teams("nutzer", ("Team A",), restricted=True)
    client.cookies.clear()
    assert login(client, "nutzer", OTHER).status_code == 303
    foreign = bulk(client, "licenses", [ids["Editor"]], field="team", value="Netz")
    assert foreign.status_code == 400
    assert "nicht freigegeben" in foreign.text
    hidden = bulk(client, "licenses", [ids["Netzlizenz"]], field="responsible", value="Ute")
    assert "Keine Einträge ausgewählt" in hidden.text
    confirm(
        client, "licenses", [ids["Editor"], ids["Netzlizenz"]], field="responsible", value="Ute"
    )
    responsible = column(settings, "licenses", "responsible")
    assert (responsible["Editor"], responsible["Netzlizenz"]) == ("Ute", "")
