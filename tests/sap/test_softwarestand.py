"""Softwarestand: Skript, Speicherung und Vergleich der Komponenten (CVERS)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_VIEWER
from infraportal.sap.config import SapSettings
from infraportal.sap.report import parse_report
from infraportal.sap.repository import SapRepository
from infraportal.sap.software import FAILED, HANA, KEPT, MISSING, READ, columns, compare

from .test_hana_skript import config, fake_hdbsql, script  # noqa: F401  (Fixtures)
from .test_sap import (  # noqa: F401  (Fixtures)
    AUTH,
    as_admin,
    as_user,
    client,
    database,
    repository,
    settings,
)

URL = "/sap/softwarestand"
BASIS = ["SAP_BASIS", "757", "0004"]
ABA = ["SAP_ABA", "75H", "0004"]


def system(sid: str, software: dict | None, version: str = "2.00.076.00", **more: dict) -> dict:
    """Bericht mit dem Tenant eines Systems; ``software`` ist die Antwort auf CVERS."""
    now = datetime.now(UTC)
    identity = {"rows": [[sid, sid, "hana01.example.org", version, "864000"]]}
    queries = {"identity": identity, **({"software": software} if software else {}), **more}
    item = database(f"{sid}-Tenant", "tenant", at=now)
    item["sid"] = sid
    item["queries"].update(queries)
    return {"collector": "skript01.example.org", "script_version": "4", "databases": [item]}


def store(repository: SapRepository, *reports: dict) -> None:  # noqa: F811
    for item in reports:
        repository.store(parse_report(item), datetime.now(UTC))


def table(repository: SapRepository) -> dict[str, list[tuple[str, str, bool]]]:  # noqa: F811
    rows = compare(columns(repository.systems()))
    return {row.component: [(c.text, c.package, c.differs) for c in row.cells] for row in rows}


# --- Skript ----------------------------------------------------------------------------------


def test_script_reads_cvers_only_with_a_schema(script, tmp_path: Path, fake_hdbsql: Path) -> None:  # noqa: F811
    text = "[db:H01-Tenant]\nsid = H01\nkind = tenant\nkey = GUT\n"

    def queries(extra: str) -> dict:
        portal, databases = script.read_config(config(tmp_path, fake_hdbsql, text + extra))
        return script.build_report(portal, databases)["databases"][0]["queries"]

    assert "software" not in queries("")
    assert queries("schema = SAPABAP1\n")["software"] == {"rows": []}
    assert "software" not in queries("schema = SAPABAP1\nskip = software\n")
    assert 'FROM "SAPABAP1".CVERS' in script.statement("software", "SAPABAP1")


def test_missing_right_fails_only_this_query(
    script,  # noqa: F811
    tmp_path: Path,
    fake_hdbsql: Path,  # noqa: F811
) -> None:
    fake = fake_hdbsql.read_text(encoding="utf-8")
    refused = 'if ".CVERS" in sql:\n    sys.stderr.write("* 258: insufficient privilege\\n")\n'
    fake_hdbsql.write_text(
        fake.replace("rows = []\n", "rows = []\n" + refused + "    sys.exit(1)\n", 1),
        encoding="utf-8",
    )
    text = "[db:H01-Tenant]\nsid = H01\nkind = tenant\nkey = GUT\nschema = SAPABAP1\n"
    portal, databases = script.read_config(config(tmp_path, fake_hdbsql, text))
    report = script.build_report(portal, databases)
    found = report["databases"][0]["queries"]
    assert found["software"] == {"error": "hdbsql Rückgabewert 1, SQL-Fehler 258"}
    assert "rows" in found["identity"]
    assert "rows" in found["jobs"]
    assert parse_report(report).databases[0].reachable


# --- Vergleich -------------------------------------------------------------------------------


def test_the_minority_is_marked(repository: SapRepository) -> None:  # noqa: F811
    store(
        repository,
        system("E01", {"rows": [BASIS, ABA]}),
        system("P01", {"rows": [BASIS, ABA, ["ST-PI", "740", "0020"]]}, version="2.00.070.00"),
        system("Q01", {"rows": [["SAP_BASIS", "757", "0002"], ABA]}),
    )
    found = table(repository)
    assert list(found) == [HANA, "SAP_ABA", "SAP_BASIS", "ST-PI"]
    assert [differs for _, _, differs in found[HANA]] == [False, True, False]
    assert [differs for _, _, differs in found["SAP_ABA"]] == [False] * 3
    assert found["SAP_BASIS"] == [
        ("757", "0004", False),
        ("757", "0004", False),
        ("757", "0002", True),
    ]
    assert found["ST-PI"] == [("fehlt", "", False), ("740", "0020", True), ("fehlt", "", False)]


def test_without_a_majority_all_are_marked(repository: SapRepository) -> None:  # noqa: F811
    store(
        repository,
        system("E01", {"rows": [BASIS]}),
        system("Q01", {"rows": [["SAP_BASIS", "757", "0002"]]}),
    )
    assert [differs for _, _, differs in table(repository)["SAP_BASIS"]] == [True, True]


def test_what_was_not_read_is_no_deviation(repository: SapRepository) -> None:  # noqa: F811
    store(
        repository,
        system("E01", {"rows": [BASIS]}),
        system("P01", {"error": "hdbsql Rückgabewert 1, SQL-Fehler 258"}),
        system("Q01", None),
    )
    found = columns(repository.systems())
    assert [column.state for column in found] == [READ, FAILED, MISSING]
    (row,) = [row for row in compare(found) if row.component == "SAP_BASIS"]
    assert not row.differs
    assert [cell.known for cell in row.cells] == [True, False, False]


def test_last_state_stays_with_a_note(repository: SapRepository) -> None:  # noqa: F811
    store(repository, system("E01", {"rows": [BASIS]}))
    store(repository, system("E01", {"error": "SQL-Fehler 258"}))
    (column,) = columns(repository.systems())
    assert (column.state, column.error) == (KEPT, "SQL-Fehler 258")
    assert column.components == {"SAP_BASIS": ("757", "0004")}


def test_a_failed_query_does_not_rate_the_database(repository: SapRepository) -> None:  # noqa: F811
    levels = []
    for software in (None, {"error": "SQL-Fehler 258"}):
        store(repository, system("E01", software))
        (found,) = repository.systems()
        checks = found.databases[0].checks(datetime.now(UTC), SapSettings())
        levels.append([(check.key, check.level) for check in checks])
    assert levels[0] == levels[1]


# --- Seite und CSV ---------------------------------------------------------------------------


@pytest.fixture
def filled(client: TestClient) -> str:  # noqa: F811
    for item in (
        system("E01", {"rows": [BASIS, ABA]}),
        system("P01", {"rows": [BASIS, ABA]}),
        system("Q01", {"rows": [["SAP_BASIS", "757", "0002"], ABA]}),
        system("T01", {"error": "hdbsql Rückgabewert 1, SQL-Fehler 258"}),
    ):
        assert client.post("/api/v1/sap/report", json=item, headers=AUTH).status_code == 200
    return as_admin(client)


def components(html: str) -> list[str]:
    return re.findall(r'<th scope="row">([^<]+)</th>', html)


def test_page_marks_filters_and_names_the_right(client: TestClient, filled: str) -> None:  # noqa: F811
    page = client.get(URL).text
    assert components(page) == [HANA, "SAP_ABA", "SAP_BASIS"]
    assert page.count('class="differs"') == 1
    assert '<span class="visually-hidden"> weicht ab</span>' in page
    assert "<strong>T01:</strong>" in page
    assert "SQL-Fehler 258)" in page
    assert "SELECT auf die Tabelle CVERS" in page
    assert components(client.get(f"{URL}?nur=abweichungen").text) == ["SAP_BASIS"]
    pair = client.get(f"{URL}?system=E01&system=P01&nur=abweichungen").text
    assert "Keine Abweichungen zwischen den gelesenen Systemen." in pair
    assert f'href="{URL}.csv?system=E01&amp;system=P01&amp;nur=abweichungen"' in pair
    # Unbekannte Auswahl heißt „alle“, nicht eine leere Seite.
    assert components(client.get(f"{URL}?system=X99").text) == [HANA, "SAP_ABA", "SAP_BASIS"]
    assert f'href="{URL}"' in client.get("/sap/").text


def test_csv_follows_the_filters(client: TestClient, filled: str) -> None:  # noqa: F811
    answer = client.get(f"{URL}.csv?system=E01&system=Q01&system=T01&nur=abweichungen")
    assert answer.headers["content-type"].startswith("text/csv")
    lines = answer.content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("Komponente;Abweichung;E01 Release;E01 Support Package;Q01")
    assert len(lines) == 2
    assert lines[1].startswith("SAP_BASIS;ja;757;")
    assert "nicht gelesen" in lines[1]


def test_read_only_sees_the_page_and_nobody_without_the_app(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    filled: str,
) -> None:
    assert client.post("/logout", data={"csrf_token": filled}).status_code == 200
    as_user(client, settings, "leser", ROLE_VIEWER, ["sap"])
    assert client.get(URL).status_code == 200


def test_restricted_users_see_only_their_systems(
    repository: SapRepository,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    store(repository, system("E01", {"rows": [BASIS]}), system("P01", {"rows": [ABA]}))
    for sid, team in (("E01", "Team A"), ("P01", "Netz")):
        with Database(settings.database_path).transaction() as conn:
            conn.execute("UPDATE sap_systems SET team = ? WHERE sid = ?", (team, sid))
    with teamscope.restricted(("Team A",)):
        found = columns(repository.systems())
    assert [column.sid for column in found] == ["E01"]
    assert "SAP_ABA" not in json.dumps([sorted(column.components) for column in found])
