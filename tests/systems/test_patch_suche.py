"""Seit 3.59.0: Patch-Suche über alle Server.

Je Server zwei Quellen aus der vollen Abfrage: die Bewertung des Clients des Configuration
Manager (``CCM_UpdateStatus``: installiert oder fehlt) und die Liste von Windows (``Get-HotFix``).
Die Suche nach einer KB-Nummer zeigt je Server: installiert, fehlt, nicht gefunden, keine Daten.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from infraportal.systems import inventory
from infraportal.systems.patchsearch import (
    SOURCE_HOTFIX,
    SOURCE_SCCM,
    STATUS_INSTALLED,
    STATUS_MISSING,
    STATUS_NO_DATA,
    STATUS_NOT_FOUND,
    Patch,
    article_of,
    server_status,
)
from infraportal.systems.report_parse import ReportError, parse_report

from ..conftest import login
from .conftest import AUTH, REPORT, report

SCAN = "2026-12-11T12:26:55Z"
TITLE = "2026-12 Kumulatives Update für Microsoft server operating system (KB5143580)"


def rated(article: str, status: str, title: str = TITLE) -> dict:
    return {"id": f"id-{article}-{status}", "article": article, "title": title, "status": status,
            "scanned": SCAN}  # fmt: skip


def server(name: str, **parts: object) -> dict:
    return report(name=name, fqdn=f"{name}.firma.example", **parts)


# --- Eingabe und Bewertung ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "article"),
    [
        ("KB5143580", "5143580"),
        ("kb 5143580", "5143580"),
        (" 5143580 ", "5143580"),
        ("Kumulatives Update", ""),
        ("KB51", ""),
        ("", ""),
    ],
)
def test_a_number_is_an_article(text: str, article: str) -> None:
    assert article_of(text) == article


def test_the_client_counts_before_the_list_of_windows() -> None:
    listed = Patch(SOURCE_HOTFIX, "5143580", "Security Update", True, installed_on="2026-12-11")
    found = Patch(SOURCE_SCCM, "5143580", TITLE, True)
    lacking = Patch(SOURCE_SCCM, "5143580", TITLE, False)
    both = {"sccm_reported": True, "hotfix_reported": True}
    assert server_status([found, listed], **both)[0] == STATUS_INSTALLED
    # Je Produkt ein Update zum selben Artikel: Fehlt eines, fehlt der Patch.
    assert server_status([found, lacking, listed], **both) == (STATUS_MISSING, lacking)
    assert server_status([listed], **both) == (STATUS_INSTALLED, listed)
    assert server_status([], **both) == (STATUS_NOT_FOUND, None)
    assert server_status([], sccm_reported=False, hotfix_reported=True)[0] == STATUS_NOT_FOUND
    assert server_status([], sccm_reported=False, hotfix_reported=False)[0] == STATUS_NO_DATA


# --- Meldung ------------------------------------------------------------------------------------


def test_report_carries_both_lists() -> None:
    plain = parse_report(report())
    assert plain.patches is None
    assert plain.hotfixes is None
    data = report(
        patches=[
            rated("5143580", "Installed"),
            rated("5007651", "Missing", "Update für Windows Security platform - KB5007651"),
            rated("5000000", "Unknown"),
        ],
        hotfixes=[
            {"id": "KB5143580", "description": "Security Update", "installed": "2026-12-11"},
            {"id": "kb5137282", "description": "Update", "installed": ""},
            {"id": "", "description": "leer"},
        ],
    )
    found = parse_report(data)
    assert found.patches is not None
    assert found.hotfixes is not None
    assert [(p.article, p.installed) for p in found.patches] == [
        ("5143580", True),
        ("5007651", False),
    ]
    assert found.patches[0].scanned_at == datetime(2026, 12, 11, 12, 26, 55, tzinfo=UTC)
    assert [(p.article, p.installed_on) for p in found.hotfixes] == [
        ("5143580", "2026-12-11"),
        ("5137282", ""),
    ]
    assert found.hotfixes[0].kb == "KB5143580"


@pytest.mark.parametrize(
    ("part", "value", "message"),
    [
        ("patches", "x", "patches: Liste erwartet"),
        ("patches", [{"article": "1", "status": "Missing", "scanned": "x"}], "scanned: Zeitpunkt"),
        ("hotfixes", [{"id": "KB1", "installed": "11.12.2026"}], "installed: Datum"),
    ],
)
def test_invalid_lists_are_rejected(part: str, value: object, message: str) -> None:
    with pytest.raises(ReportError, match=message):
        parse_report(report(**{part: value}))


# --- Suche --------------------------------------------------------------------------------------


@pytest.fixture
def filled(client: TestClient) -> TestClient:
    other = "Update für Windows Security platform - KB5007651 (Version 10.0.29700.1004)"
    servers = [
        # Client bewertet: installiert; Windows nennt das Datum nicht mit.
        server(
            "app01", patches=[rated("5143580", "Installed"), rated("5007651", "Missing", other)]
        ),
        # Client bewertet: fehlt, und der Patch ist bereitgestellt.
        server(
            "db01",
            patches=[rated("5143580", "Missing")],
            updates=[{"id": "u1", "article": "5143580", "name": TITLE, "state": "14"}],
        ),
        # Ohne Client: nur die Liste von Windows.
        server(
            "file01",
            hotfixes=[
                {"id": "KB5143580", "description": "Security Update", "installed": "2026-12-11"}
            ],
        ),
        # Meldet seine Patches, nennt diesen aber nicht.
        server("alt01", patches=[rated("5131079", "Installed", "2026-11 Kumulatives Update")]),
        # Meldet keine der beiden Listen.
        server("still01"),
    ]
    for data in servers:
        assert client.post(REPORT, json=data, headers=AUTH).status_code == 200
    login(client)
    return client


def row_of(page: str, name: str) -> str:
    return page.split(f"{name}.firma.example</a>")[1].split("</tr>")[0]


def test_search_by_number_shows_every_server(filled: TestClient) -> None:
    page = filled.get("/systems/patch-search", params={"q": "kb5143580"}).text
    assert "KB5143580" in page
    assert "Alle (5)" in page
    assert "Fehlt (1)" in page
    assert "Installiert (2)" in page
    assert "Nicht gefunden (1)" in page
    assert "Keine Daten (1)" in page
    assert '<span class="pill">fehlt</span>' in row_of(page, "db01")
    assert "bereitgestellt</a>, wartet auf Wartungsfenster" in row_of(page, "db01")
    assert "installiert" in row_of(page, "app01")
    assert "SCCM" in row_of(page, "app01")
    assert "2026-12-11" in row_of(page, "file01")
    assert "Windows" in row_of(page, "file01")
    assert "nicht gefunden" in row_of(page, "alt01")
    assert "keine Daten" in row_of(page, "still01")
    # Die fehlenden zuerst.
    assert page.index("db01.firma.example</a>") < page.index("app01.firma.example</a>")
    only = filled.get("/systems/patch-search", params={"q": "5143580", "status": "missing"}).text
    assert "db01.firma.example</a>" in only
    assert "app01.firma.example</a>" not in only


def test_search_by_text_lists_the_patches(filled: TestClient) -> None:
    page = filled.get("/systems/patch-search", params={"q": "Update"}).text
    assert "3 Patches passen" in page
    assert 'patch-search?q=KB5007651">KB5007651</a>' in page
    assert "Stand des Patches je Server" not in page
    # Genau ein Patch passt: Die Server dazu erscheinen gleich.
    single = filled.get("/systems/patch-search", params={"q": "Security platform"}).text
    assert "KB5007651" in single
    assert '<span class="pill">fehlt</span>' in row_of(single, "app01")
    nothing = filled.get("/systems/patch-search", params={"q": "gibt es nicht"}).text
    assert "Kein Server meldet einen Patch, der zur Suche passt." in nothing
    # Zeichen mit Bedeutung in LIKE finden nicht alles.
    assert "Kein Server meldet" in filled.get("/systems/patch-search", params={"q": "%"}).text


def test_without_a_query_the_page_lists_what_the_servers_report(filled: TestClient) -> None:
    page = filled.get("/systems/patch-search").text
    assert "Fehlt auf einem Server (2)" in page
    assert "Bereitgestellt (1)" in page
    assert "Alle gemeldeten (3)" in page
    assert 'patch-search?q=KB5143580">KB5143580</a>' in page
    assert 'patch-search?q=KB5007651">KB5007651</a>' in page
    # Überall installiert: nicht in der Vorgabe, aber unter „Alle gemeldeten“.
    assert "KB5131079" not in page
    row = page.split("KB5143580</a>")[1].split("</tr>")[0]
    assert '<span class="pill">1</span>' in row
    assert 'data-label="Bereitgestellt auf" class="num">1<' in row
    assert 'data-label="Installiert auf" class="num">2<' in row
    everything = filled.get("/systems/patch-search", params={"show": "all"}).text
    assert "KB5131079" in everything
    deployed = filled.get("/systems/patch-search", params={"show": "deployed"}).text
    assert "KB5143580" in deployed
    assert 'q=KB5007651"' not in deployed
    lines = filled.get("/systems/patch-search.csv").text.splitlines()
    assert lines[0].endswith("Bereitgestellt auf")
    assert len(lines) == 3
    assert len(filled.get("/systems/patch-search.csv?show=all").text.splitlines()) == 4


def test_export_follows_search_and_filter(filled: TestClient) -> None:
    answer = filled.get("/systems/patch-search.csv", params={"q": "KB5143580"})
    lines = answer.content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("Patch;Titel;Server;Build;Stand;Quelle;Installiert am")
    assert len(lines) == 6
    assert any("db01.firma.example" in line and ";fehlt;SCCM;" in line for line in lines)
    one = filled.get("/systems/patch-search.csv", params={"q": "KB5143580", "status": "missing"})
    assert len(one.content.decode("utf-8-sig").splitlines()) == 2


def test_server_page_names_what_the_scan_rates_missing(filled: TestClient) -> None:
    # app01 ist der erste gemeldete Server.
    detail = filled.get("/systems/systems/1").text
    assert "app01.firma.example" in detail
    assert "Vom Scan des Clients als fehlend bewertet (1)" in detail
    assert 'patch-search?q=KB5007651">KB5007651</a>' in detail


def test_toolbar_links_the_search(filled: TestClient) -> None:
    # Seit 3.70.0 führt der Knopf „Patches“ zum Reiter „Je Server“, die Suche ist der zweite.
    assert 'href="/systems/patches">Patches</a>' in filled.get("/systems/").text
    search = filled.get("/systems/patch-search").text
    assert "Patch suchen" in search
    assert '<a href="/systems/patch-search" aria-current="page">Je Patch</a>' in search


# --- Abfrageblock -------------------------------------------------------------------------------


def test_query_reads_rating_and_hotfix_list() -> None:
    script = inventory.SCRIPT
    assert (
        r'-Namespace "root\ccm\SoftwareUpdates\UpdatesStore" -ClassName CCM_UpdateStatus' in script
    )
    assert "patches   = $patches" in script
    assert "hotfixes  = $hotfixes" in script
    assert '$missing += "SCCM-Bewertung"' in script
