"""Einheitlicher Seitenaufbau: Pflegeliste und
Dokumentseite der Dokumentation mit Reitern aus ``_tabs.html``.

Anlass: Dopplungen vermeiden und wie in den anderen Anwendungen aufbauen. Die
Dokumentseite hatte rechts fünf Kästen,
die Pflegeliste neun Abschnitte untereinander. Bisherige Sprungmarken müssen weiter treffen.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.db import utc_now
from infraportal.docs.repository import DocRepository
from infraportal.docs.web import app as docs_app
from infraportal.tasks.models import TaskInput
from infraportal.tasks.repository import TaskRepository

from .test_dokumente import DOC, World, as_user
from .test_dokumente import world as world

# Der Tag des Portals (DISPLAY_TIMEZONE), nicht der des Rechners: Um Mitternacht sind das zwei.
TODAY = datetime.now(ZoneInfo("Europe/Berlin")).date()
PAST = TODAY - timedelta(days=3)
FAR = TODAY + timedelta(days=200)
PDF_PAGE = "/docs/view/Betrieb/Notfall/Stromlaufplan.pdf"
CARE_TABS = ["zuzuordnen", "pruefung", "antraege", "meldungen", "dateien", "maschinenlesbar"]
OLD_ANCHORS = (
    "zuzuordnen", "ueberfaellig", "bald", "antraege", "meldungen", "fehlend", "verweise",
    "maschinenlesbar", "care-unassigned", "care-overdue", "care-soon", "care-changes",
    "care-reports", "care-missing", "care-broken", "care-machine",
)  # fmt: skip


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def tabs(page: str) -> list[str]:
    return re.findall(r'<a id="tab-([a-z-]+)"', page)


def counts(page: str) -> dict[str, int]:
    pattern = r'<a id="tab-([a-z-]+)"[^>]*>[^<]*<span class="tab-count">(\d+)</span>'
    found = re.findall(pattern, page)
    return {key: int(number) for key, number in found}


def front(page: str) -> str:
    return page.partition(" data-tab-selected")[0].rpartition('id="tab-')[2].partition('"')[0]


def panel(page: str, key: str) -> str:
    return page.partition(f'id="{key}" data-tab-panel')[2].partition("data-tab-panel")[0]


def unique_ids(page: str) -> None:
    ids = Counter(re.findall(r'\bid="([^"]+)"', page))
    assert [key for key, count in ids.items() if count > 1] == []


def user_id(w: World, name: str) -> int:
    with w.database.connect() as conn:
        return conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0]


# --- Pflegeliste ----------------------------------------------------------------------------


def test_care_list_has_tabs_with_counters_and_keeps_its_anchors(
    world: tuple[TestClient, World],
) -> None:
    client, _ = world
    as_user(client, "anna")
    page = client.get("/docs/care").text
    assert tabs(page) == CARE_TABS  # ohne eingerichteten Export fehlt dessen Reiter
    assert "/-/static/tabs.js" in page
    for key in CARE_TABS:
        assert f'id="{key}" data-tab-panel' in page
    # Jede bisherige Sprungmarke gibt es noch, und sie liegt in einem Reiter.
    body = page.partition('class="page-tabs"')[2]
    for anchor in OLD_ANCHORS:
        assert f'id="{anchor}"' in body, anchor
    assert 'id="ueberfaellig"' in panel(page, "pruefung")
    assert 'id="bald"' in panel(page, "pruefung")
    assert 'id="fehlend"' in panel(page, "dateien")
    assert 'id="verweise"' in panel(page, "dateien")
    unique_ids(page)
    # Leere Bereiche erkennt man am Zähler 0; vorn steht der erste mit Einträgen.
    assert counts(page) == {
        "zuzuordnen": 3, "pruefung": 0, "antraege": 0, "meldungen": 0, "dateien": 0,
        "maschinenlesbar": 1,
    }  # fmt: skip
    assert front(page) == "zuzuordnen"
    # Kopf nach dem Baustein, die Wahl des Sachgebiets über den Reitern.
    head = page.partition('class="page-tabs"')[0]
    assert '<div class="page-head"><h1>Pflegeliste</h1></div>' in head
    assert 'class="care-teams"' in head
    # Schmal werden die Tabellen zu Karten; jede Zelle trägt dafür ihre Beschriftung.
    rows = panel(page, "zuzuordnen").partition("<tbody>")[2].partition("</tbody>")[0]
    assert rows.count("<td data-label=") == rows.count("<td") == 9
    # Ohne Skript sind es Sprungmarken: keine Reiter-Rollen im HTML.
    for absent in ('role="tab"', 'role="tablist"', 'role="tabpanel"', "aria-selected"):
        assert absent not in page, absent


def test_care_list_opens_the_first_tab_that_has_entries(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    client.get("/docs/care")
    docs = DocRepository(w.database)
    anna = user_id(w, "anna")
    ids = {doc.path: doc.id for doc in docs.of_team("Betrieb") + docs.of_team("Netz")}
    docs.assign(list(ids.values()), anna, FAR, utc_now())
    page = client.get("/docs/care").text
    assert counts(page)["zuzuordnen"] == 0
    assert front(page) == "maschinenlesbar"  # nur das kaputte PDF fällt noch auf
    docs.assign([ids["Netz/Firewall.md"]], anna, PAST, utc_now())
    docs.assign([ids["Betrieb/Notfall/Wiederanlauf.md"]], anna, TODAY, utc_now())
    page = client.get("/docs/care").text
    assert counts(page)["pruefung"] == 2  # eine überfällig, eine in den nächsten 30 Tagen
    assert front(page) == "pruefung"
    due = panel(page, "pruefung")
    assert due.index("Firewall</a>") < due.index('id="bald"') < due.index("Wiederanlauf</a>")
    # Die Wahl des Sachgebiets gilt für alle Reiter.
    only = client.get("/docs/care", params={"team": "Betrieb"}).text
    assert (counts(only)["pruefung"], counts(only)["maschinenlesbar"]) == (1, 1)
    assert "Firewall</a>" not in only.partition('class="page-tabs"')[2]


def test_no_document_is_listed_twice_for_the_same_reason(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    client.get("/docs/care")
    docs = DocRepository(w.database)
    anna = user_id(w, "anna")
    firewall = next(doc for doc in docs.of_team("Netz"))
    docs.assign([firewall.id], anna, PAST, utc_now())
    (w.root / "Netz" / "Firewall.md").write_bytes(b"# Firewall\n\nSiehe #docs/999.\n")
    page = client.get("/docs/care").text
    # Überfällig und Verweis ins Leere stehen in ihren Listen, nicht noch einmal als Hinweis
    # der Prüfung „Für Maschinen“; ohne Zuordnung steht ein Dokument nur unter „Zuordnen“.
    assert "Firewall</a>" in panel(page, "pruefung")
    assert "Firewall</a>" in panel(page, "dateien")
    assert "Firewall</a>" not in panel(page, "maschinenlesbar")
    assert "Firewall</a>" not in panel(page, "zuzuordnen")
    assert "Wiederanlauf</a>" in panel(page, "zuzuordnen")
    assert "Wiederanlauf</a>" not in panel(page, "maschinenlesbar")
    assert "Stromlaufplan.pdf</a>" in panel(page, "maschinenlesbar")


def test_restricted_users_get_their_own_counters(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "anna")
    client.get("/docs/care")
    as_user(client, "carla")  # auf Netz eingeschränkt
    page = client.get("/docs/care").text
    assert counts(page) == {
        "zuzuordnen": 1, "pruefung": 0, "antraege": 0, "meldungen": 0, "dateien": 0,
        "maschinenlesbar": 0,
    }  # fmt: skip
    assert "Stromlaufplan" not in page
    assert "Wiederanlauf" not in page
    as_user(client, "bert")  # auf Betrieb eingeschränkt
    page = client.get("/docs/care").text
    assert (counts(page)["zuzuordnen"], counts(page)["maschinenlesbar"]) == (2, 1)
    assert "Firewall</a>" not in page


def test_overview_links_every_number_to_its_tab(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    client.get("/docs/")
    docs = DocRepository(w.database)
    doc = docs.by_path("Netz/Firewall.md")
    assert doc is not None
    docs.assign([doc.id], user_id(w, "anna"), PAST, utc_now())
    client.post(f"/docs/report/{doc.id}", data={"csrf_token": token, "text": "Regel 3 fehlt"})
    page = client.get("/docs/").text
    line = page.partition('">Pflegeliste</a>')[2].partition("</p>")[0]
    for wanted in (
        '<a href="/docs/care#zuzuordnen">2 noch zuzuordnen</a>',
        '<a href="/docs/care#ueberfaellig">1 überfällig</a>',
        '<a href="/docs/care#meldungen">1 gemeldeter Fehler</a>',
        '<a href="/docs/care#maschinenlesbar">1 von 3 für Maschinen schlecht lesbar</a>',
    ):
        assert wanted in line, wanted
    assert "#antraege" not in line  # kein offener Antrag: keine Zahl


# --- Dokumentseite --------------------------------------------------------------------------


def test_document_page_has_a_head_with_marks_and_tabs_below(
    world: tuple[TestClient, World],
) -> None:
    client, _ = world
    as_user(client, "anna")
    page = client.get(DOC).text
    assert tabs(page) == ["dokument", "angaben", "verweise", "rueckmeldung"]
    assert front(page) == "dokument"
    assert "/-/static/tabs.js" in page
    unique_ids(page)
    assert "docs-side" not in page  # die rechte Spalte mit fünf Kästen gibt es nicht mehr
    head = page.partition('class="card doc doc-head"')[2].partition('class="page-tabs"')[0]
    # Im Kopf: Titel, Marken, die drei Knöpfe.
    assert "<h1>Wiederanlauf</h1>" in head
    assert 'class="pill doc-status-' in head
    assert "Für Maschinen: gut</span>" in head
    for button in ("Bearbeiten", "Verlauf", "Herunterladen"):
        assert f">{button}</a>" in head, button
    # Jeder Bereich trägt genau das Seine.
    assert '<div class="md">' in panel(page, "dokument")
    facts = panel(page, "angaben")
    for wanted in ("Prüfung</h2>", "Angaben</h2>", "Schlagwörter</h3>", "Prüfen oder ändern"):
        assert wanted in facts, wanted
    assert 'action="/docs/vote/' not in facts
    feedback = panel(page, "rueckmeldung")
    for wanted in ('action="/docs/vote/', "Fehler melden", ">Beobachten</button>"):
        assert wanted in feedback, wanted
    assert "Aufgaben, die hierauf verweisen" in panel(page, "verweise")
    # Die Marken stehen nur im Kopf, die Angaben nur in ihrem Reiter.
    assert page.count('class="pill doc-status-') == 1
    assert page.count("doc-machine-") == 1
    assert page.count("für Verweise, bleibt beim Umbenennen") == 1


def test_word_and_pdf_pages_are_built_the_same_and_images_have_no_tabs(
    world: tuple[TestClient, World],
) -> None:
    client, _ = world
    as_user(client, "anna")
    page = client.get(PDF_PAGE).text
    assert tabs(page) == ["dokument", "angaben", "verweise", "rueckmeldung"]
    unique_ids(page)
    head = page.partition('class="card doc doc-head"')[2].partition('class="page-tabs"')[0]
    assert ">Herunterladen</a>" in head
    assert "Für Maschinen: nicht lesbar</a>" in head
    assert "Größe</dt>" in panel(page, "angaben")
    image = client.get("/docs/view/Betrieb/Notfall/Schaltschrank.png").text
    assert tabs(image) == []
    assert "data-tab-panel" not in image
    assert 'id="erkannter-text"' in image


def test_statements_are_made_once(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    page = client.get(DOC).text
    # Nicht zugeordnet: „noch niemand“ und „kein Datum“ sagen es; der Satz dazu ist entfallen.
    assert page.count("noch niemand") == 1
    assert page.count("kein Datum") == 1
    assert "Ohne zuständige Person und Datum steht das Dokument" not in page
    docs = DocRepository(w.database)
    doc = docs.by_path("Betrieb/Notfall/Wiederanlauf.md")
    assert doc is not None
    docs.assign([doc.id], user_id(w, "anna"), PAST, utc_now())
    page = client.get(DOC).text
    # Überfällig: einmal, als Marke im Kopf, mit Sprung zur Prüfung.
    assert page.count("überfällig") == 1
    assert (
        '<a class="pill doc-overdue" href="#pruefung"><span aria-hidden="true">⚠ </span>'
        "Prüfung überfällig</a>"
    ) in page
    assert 'id="pruefung"' in panel(page, "angaben")
    care = client.get("/docs/care").text
    assert "sie stehen als Anmerkung am Dokument" not in care
    assert "Was hier steht, kann ein Programm schlecht auswerten" not in care


def test_the_tab_of_a_form_is_open_after_saving(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    client.get("/docs/")
    doc = DocRepository(w.database).by_path("Betrieb/Notfall/Wiederanlauf.md")
    assert doc is not None
    voted = client.post(f"/docs/vote/{doc.id}", data={"csrf_token": token, "helpful": "1"})
    # Die Weiterleitung nennt keinen Anker: Die Meldung oben bleibt sichtbar, der Reiter des
    # Formulars ist trotzdem offen (data-tab-selected).
    assert "#" not in str(voted.url)
    assert front(voted.text) == "rueckmeldung"
    assert "Danke für die Rückmeldung." in voted.text
    tagged = client.post(f"/docs/tags/{doc.id}", data={"csrf_token": token, "tags": "Notfall"})
    assert front(tagged.text) == "angaben"
    assert front(client.get("/docs/care?team=Betrieb&msg=review-bad").text) == "zuzuordnen"


def test_reference_tab_counts_and_feedback_tab_counts_reports(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    client.get("/docs/")
    doc = DocRepository(w.database).by_path("Betrieb/Notfall/Wiederanlauf.md")
    assert doc is not None
    assert counts(client.get(DOC).text) == {"verweise": 0, "rueckmeldung": 0}
    TaskRepository(w.database).create(
        TaskInput(title="Üben", description=f"Nach #docs/{doc.id}", team="Betrieb"),
        actor="admin",
        now=utc_now(),
    )
    (w.root / "Betrieb" / "Notfall" / "Übung.md").write_bytes(
        f"Ablauf steht in #docs/{doc.id}.\n".encode()
    )
    client.post(f"/docs/report/{doc.id}", data={"csrf_token": token, "text": "Schritt 2"})
    page = client.get(DOC).text
    assert counts(page) == {"verweise": 2, "rueckmeldung": 1}
    links = panel(page, "verweise")
    assert 'id="aufgaben-verweise"' in links
    assert 'id="dokument-verweise"' in links
    other = client.get("/docs/view/Betrieb/Notfall/%C3%9Cbung.md").text
    assert "Verweise in diesem Dokument" in panel(other, "verweise")
    assert counts(other)["verweise"] == 1
