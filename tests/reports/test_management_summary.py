"""Seit 3.68.0: Management-Summary (Ampel je Bereich, Trend, Sätze nach Regeln) und ihr PDF.

Ampeln je Bereich, Trend, Regel-Sätze, kein KI-Text; Abo je
Person wöchentlich oder monatlich mit PDF und Link; Sachgebietsfilter auch im Abo.
"""

from __future__ import annotations

import re
import zlib
from datetime import date, timedelta

from fastapi.testclient import TestClient

from infraportal.config import (
    CERTIFICATES_APP,
    FIREWALL_APP,
    MONITORING_APP,
    SYSTEMS_APP,
    TICKETBOARD_APP,
    VULNERABILITIES_APP,
    Settings,
)
from infraportal.db import Database, utc_now
from infraportal.reports import pdf, summary
from infraportal.reports.period import month_period, week_period
from infraportal.reports.summary import ACT, NONE, OK, WATCH
from infraportal.systems import maturity

from ..conftest import login
from .test_berichte import client, insert, settings  # noqa: F401 - Fixtures

ALL = {
    app: (title, f"/{app}/")
    for app, title in (
        (VULNERABILITIES_APP, "Schwachstellen"),
        (CERTIFICATES_APP, "Zertifikate"),
        (MONITORING_APP, "Monitoring"),
        (SYSTEMS_APP, "Server / Systeme"),
        (TICKETBOARD_APP, "Ticket-Übersicht"),
        (FIREWALL_APP, "Firewall"),
    )
}


def today_of(settings: Settings) -> date:  # noqa: F811
    return utc_now().astimezone(settings.display_timezone).date()


def pdf_text(body: bytes) -> bytes:
    """Alle Inhaltsströme des PDF entpackt."""
    return b"".join(
        zlib.decompress(stream) for stream in re.findall(rb"stream\n(.*?)\nendstream", body, re.S)
    )


def test_thresholds_match_the_systems_app() -> None:
    assert (summary.MATURITY_GOOD, summary.MATURITY_FAIR) == (maturity.GOOD, maturity.FAIR)


def test_lights_follow_the_rules(client: TestClient, settings: Settings) -> None:  # noqa: F811
    database = Database(settings.database_path)
    today = today_of(settings)
    period = month_period(today.strftime("%Y-%m"), today)
    assert period is not None
    found = summary.build(database, period, ALL)
    areas = {area.app: area for area in found.areas}
    # Ein kritischer und ein hoher Fund offen (der dritte ist im Zeitraum behoben).
    vulns = areas[VULNERABILITIES_APP]
    assert (vulns.light, vulns.value) == (ACT, "2")
    # Die Zahl steht nie nackt da: Seite, PDF und Nachricht zeigen sie mit Bezeichnung.
    assert vulns.figure == "2 kritisch/hoch"
    assert vulns.sentences[0] == "1 kritischer Fund und 1 hoher offen am Monatsende."
    # 1430 von 1440 Messungen: 99,31 % liegt zwischen 99 und 99,9.
    available = areas[MONITORING_APP]
    assert (available.light, available.value) == (WATCH, "99,31 %")
    assert available.figure == "99,31 % verfügbar"
    assert areas[SYSTEMS_APP].figure.endswith(" % im Durchschnitt")
    assert areas[TICKETBOARD_APP].figure.endswith(" liegengeblieben")
    assert areas[CERTIFICATES_APP].figure == ""
    assert available.sentences[0] == "99,31 % über 1 Server, ohne Wartungszeiten."
    assert "Am niedrigsten: web01 mit 99,31 %." in available.sentences
    # Reifegrad am letzten Tag: 60 + Tag des Monats.
    value = 60 + today.day
    expected = OK if value >= 90 else WATCH if value >= 70 else ACT
    assert areas[SYSTEMS_APP].light == expected
    assert "2 Server sind schwach (unter 70 %)." in areas[SYSTEMS_APP].sentences
    # Zwei Tickets mit überschrittenem Termin.
    assert areas[TICKETBOARD_APP].light == ACT
    assert "2 Tickets haben den Termin überschritten." in areas[TICKETBOARD_APP].sentences
    # Ohne Zertifikate und ohne Portprüfung: keine Daten, zählt nicht zur Gesamtampel.
    assert areas[CERTIFICATES_APP].light == NONE
    assert areas[FIREWALL_APP].light == NONE
    assert found.light == ACT
    assert found.light_title == "Handeln"
    assert found.headline.startswith("3 Bereiche zum Handeln" if expected == ACT else "2 Bereiche")
    assert found.headline.endswith("2 ohne Daten.")
    # Reihenfolge wie die Regeln, nur erlaubte Anwendungen.
    assert [area.app for area in found.areas] == [app for app, _, _ in summary.RULES]
    only = summary.build(database, period, {CERTIFICATES_APP: ALL[CERTIFICATES_APP]})
    assert [area.app for area in only.areas] == [CERTIFICATES_APP]
    assert only.light == NONE


def test_certificates_firewall_and_team_filter(client: TestClient, settings: Settings) -> None:  # noqa: F811
    database = Database(settings.database_path)
    today = today_of(settings)
    week = week_period(f"{today.isocalendar()[0]}-W{today.isocalendar()[1]:02d}", today)
    assert week is not None
    after = week.last + timedelta(days=1)
    with database.transaction() as conn:
        insert(
            conn,
            "certificates",
            subject="alt",
            team="SG-A",
            not_after="2020-01-01",
            fingerprint_sha256="a" * 64,
        )
        insert(
            conn,
            "certificates",
            subject="bald",
            fingerprint_sha256="b" * 64,
            team="SG-B",
            not_after=(after + timedelta(days=5)).isoformat(),
        )
        insert(
            conn,
            "certificates",
            subject="gut",
            team="SG-B",
            not_after="2099-01-01",
            fingerprint_sha256="c" * 64,
        )
        system = conn.execute("SELECT id FROM systems WHERE name = 'web01'").fetchone()[0]
        server = insert(
            conn,
            "servers",
            name="web01",
            team="SG-A",
            system_id=system,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
        address = insert(
            conn, "server_addresses", server_id=server, position=0, ip_address="10.0.0.1"
        )
        for port, result in ((443, "closed"), (8443, "open")):
            rule = insert(
                conn,
                "firewall_rules",
                server_id=server,
                address_id=address,
                server_role="source",
                peer="10.0.0.2",
                protocol="tcp",
                ports=str(port),
                port_first=port,
                created_at="2026-01-01T00:00:00Z",
                updated_at="2026-01-01T00:00:00Z",
            )
            insert(
                conn,
                "firewall_rule_checks",
                rule_id=rule,
                signature="x",
                result=result,
                checked_at="2026-01-01T00:00:00Z",
            )
    everything = {area.app: area for area in summary.build(database, week, ALL).areas}
    assert everything[CERTIFICATES_APP].light == ACT
    assert everything[CERTIFICATES_APP].sentences == (
        "1 Zertifikat ist abgelaufen am Ende der Woche.",
        "1 läuft in den 30 Tagen danach ab.",
    )
    assert everything[CERTIFICATES_APP].figure == "1 abgelaufen"
    assert everything[FIREWALL_APP].light == WATCH
    assert everything[FIREWALL_APP].figure == "1 Regel mit geschlossenem Port"
    assert everything[FIREWALL_APP].sentences[0] == "Bei 1 Regel ist ein Port geschlossen."
    assert summary.team_choices(database) == ["SG-A", "SG-B"]

    b = summary.build(database, week, ALL, "SG-B")
    areas = {area.app: area for area in b.areas}
    # Sachgebiet B: kein Server, also keine Funde, keine Verfügbarkeit, keine Regeln.
    assert areas[VULNERABILITIES_APP].light == OK
    assert areas[MONITORING_APP].light == NONE
    assert areas[FIREWALL_APP].light == NONE
    assert areas[CERTIFICATES_APP].light == WATCH
    # Auch die Null sagt, was sie zählt.
    assert areas[CERTIFICATES_APP].figure == "0 abgelaufen"
    # Für das Sachgebiet ist noch kein Reifegrad festgehalten; Tickets haben kein Sachgebiet.
    assert areas[SYSTEMS_APP].light == NONE
    assert TICKETBOARD_APP not in areas
    assert b.notes == (
        "Ohne Sachgebiet gibt es Tickets: Azure DevOps kennt kein Sachgebiet, die Zahlen gelten"
        " für alle zusammen.",
    )
    a = {area.app: area for area in summary.build(database, week, ALL, "SG-A").areas}
    assert a[VULNERABILITIES_APP].light == ACT
    assert a[MONITORING_APP].light == WATCH


def test_the_page_and_the_pdf(client: TestClient, settings: Settings) -> None:  # noqa: F811
    assert client.get("/reports/zusammenfassung", follow_redirects=False).status_code == 303
    login(client)
    page = client.get("/reports/zusammenfassung")
    assert page.status_code == 200
    text = page.text
    assert "<h1>Management-Summary " in text
    assert "Gesamt</span> Handeln" in text
    assert "1 kritischer Fund und 1 hoher offen am Monatsende." in text
    assert "So wird bewertet" in text
    assert '<span class="summary-value">2 kritisch/hoch</span>' in text
    assert 'href="/account/notifications#berichte"' in text
    assert 'aria-current="page">Management-Summary</a>' in text
    # Ein unbekanntes Sachgebiet gilt nicht.
    other = client.get("/reports/zusammenfassung?sachgebiet=Fremd").text
    assert "Sachgebiet Fremd" not in other

    document = client.get("/reports/zusammenfassung.pdf")
    assert document.status_code == 200
    assert document.headers["content-type"] == "application/pdf"
    body = document.content
    assert body.startswith(b"%PDF-1.4")
    assert body.rstrip().endswith(b"%%EOF")
    content = pdf_text(body)
    assert b"Management-Summary" in content
    assert "Verfügbarkeit: Beobachten · 99,31 % verfügbar".encode("cp1252") in content
    assert b"Schwachstellen: Handeln (" not in content
    assert b"Gesamt: Handeln" in content
    # Die Adressen der xref-Tabelle stimmen.
    xref = int(body.rsplit(b"startxref\n", 1)[1].split(b"\n", 1)[0])
    assert body[xref : xref + 4] == b"xref"
    for number, offset in enumerate(re.findall(rb"(\d{10}) 00000 n", body), start=1):
        assert body[int(offset) :].startswith(b"%d 0 obj" % number)


def test_pdf_text_is_escaped_and_long_lines_wrap() -> None:
    today = date(2026, 12, 17)
    period = month_period("2026-11", today)
    assert period is not None
    found = summary.Summary(
        period,
        "SG (A)",
        (
            summary.Area(
                VULNERABILITIES_APP,
                "Schwachstellen",
                "/x/",
                ACT,
                "3",
                ("Ein sehr langer Satz " * 12,),
            ),
        ),
    )
    body = pdf.render(found, portal_title="Portal \\ Test", link="https://p.example/x", created="x")
    content = pdf_text(body)
    assert b"Sachgebiet SG \\(A\\)" in content
    assert b"Portal \\\\ Test" in content
    # Umbrochen auf mehrere Zeilen, kein Wort geht verloren.
    words = b" ".join(re.findall(rb"\(([^)]*Satz[^)]*|Ein sehr[^)]*)\) Tj", content))
    assert words.split().count(b"Satz") == 12
    assert len(re.findall(rb"\([^)]*Satz[^)]*\) Tj", content)) >= 2
    assert b"/URI (https://p.example/x)" in body
