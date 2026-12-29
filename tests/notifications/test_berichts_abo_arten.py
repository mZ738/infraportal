"""Abos der Berichte Übersicht, Schwachstellen und Tickets: Kernzahlen und Link, ohne PDF."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from infraportal.config import (
    FIREWALL_APP,
    REPORTS_APP,
    SYSTEMS_APP,
    TICKETBOARD_APP,
    VULNERABILITIES_APP,
    load_settings,
)
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.monitoring.receivers import KIND_EMAIL, KIND_TEAMS, KIND_WEBHOOK
from infraportal.notifications import report_abo, report_messages
from infraportal.notifications.report_abo import CADENCE_MONTH, AboError, ReportAboRunner
from infraportal.reports.keyfigures import Block, KeyFigures
from infraportal.reports.kinds import KINDS, OVERVIEW, SUMMARY, TICKETS, VULN
from infraportal.reports.overview import Figure
from infraportal.reports.period import month_period
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.suggestions import SuggestionStore

from ..conftest import base_env, csrf_from, login, make_client
from ..reports.test_berichte import insert
from .test_benachrichtigungen_3440 import HOOK, Stores
from .test_berichts_abo import FIRST, Sent, hook, make_runner

APPS = (REPORTS_APP, VULNERABILITIES_APP, TICKETBOARD_APP, SYSTEMS_APP)


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    stores = Stores(tmp_path)
    with stores.database.transaction() as conn:
        insert(conn, "vuln_plugins", plugin_id=1, name="Beispiel", severity=4)
        for number, (name, team) in enumerate((("app", "Betrieb"), ("db", "Basis")), start=1):
            system = insert(conn, "systems", name=name, fqdn=f"{name}.example.org")
            insert(conn, "servers", name=name, team=team, system_id=system)
            host = insert(conn, "vuln_hosts", key=name, name=name, system_id=system)
            for _ in range(number):
                insert(
                    conn,
                    "vuln_findings",
                    host_id=host,
                    plugin_id=1,
                    port=_,
                    severity=4,
                    state="open",
                    first_seen="2026-11-05T00:00:00Z",
                )
        for day, count in (("2026-11-01", 5), ("2026-11-30", 3)):
            insert(conn, "vuln_daily", day=day, severity=4, automatic=0, open_count=count)
            insert(conn, "vuln_changes", day=day, severity=4, new_count=1, closed_count=2)
            insert(
                conn,
                "board_state_counts",
                day=day,
                project="Projekt A",
                state="Aktiv",
                category="InProgress",
                count=count,
            )
    return stores


def subscribe(stores: Stores, runner: ReportAboRunner, user: int, report: str, team: str = ""):  # type: ignore[no-untyped-def]
    number = runner.abos.add(user, hook(stores, user), CADENCE_MONTH, team, FIRST, report)
    found = runner.abos.get_for(user, number)
    assert found is not None
    return found


def figures(found: KeyFigures) -> dict[tuple[str, str], str]:
    return {(b.title, f.label): f"{f.value} | {f.note}" for b in found.blocks for f in b.figures}


def test_each_kind_sends_its_figures_and_link(stores: Stores, tmp_path: Path) -> None:
    sent = Sent()
    runner = make_runner(stores, tmp_path, sent)
    anna = stores.user("anna", apps=APPS)
    for report, path in (
        (VULN, "schwachstellen?month=2026-11"),
        (TICKETS, "tickets?month=2026-11"),
        (OVERVIEW, "?month=2026-11"),
    ):
        abo = subscribe(stores, runner, anna, report)
        assert runner.run_due(FIRST) == "1 gesendet, 0 gescheitert"
        number, found, link, document = sent.calls[-1]
        assert number == abo.id
        assert link == f"https://portal.example.test/reports/{path}"
        assert document == b""
        assert isinstance(found, KeyFigures)
        last = runner.abos.get_for(anna, abo.id)
        assert last is not None
        assert (last.last_result, last.last_period) == ("November 2026 gesendet", "2026-11")
        stores.user_receivers.delete_for(anna, abo.receiver_id)
    vulns, tickets, overview = (call[1] for call in sent.calls)
    assert (
        figures(vulns)[("Offene Funde am Monatsende", "Kritisch")] == "3 | −2, 2 neu, 4 geschlossen"  # noqa: RUF001 - das Minuszeichen der Berichte
    )
    assert figures(tickets)[("Projekt A", "Offen am Monatsende")] == "3 | −2"  # noqa: RUF001
    titles = {block.title for block in overview.blocks}
    # Nur, was Anna öffnen darf.
    assert "Schwachstellen" in titles
    assert not titles & {"Firewall-Management", "Zertifikatsinventar"}


def test_team_filter_and_restriction(stores: Stores, tmp_path: Path) -> None:
    sent = Sent()
    runner = make_runner(stores, tmp_path, sent)
    anna = stores.user("anna", apps=APPS)
    abo = subscribe(stores, runner, anna, VULN, "Betrieb")
    assert runner.send_now(abo, FIRST)[0]
    _, found, link, _ = sent.calls[-1]
    assert link.endswith("/reports/schwachstellen?month=2026-11&team=Betrieb")
    label = ("Offene Funde am Monatsende", "Kritisch")
    assert figures(found)[label] == "1 | 1 erstmals gesehen, 0 behoben"
    # Eingeschränkt auf ein anderes Team: Der fremde Filter fällt weg, die Einschränkung gilt.
    stores.users.set_teams("anna", ("Basis",), restricted=True)
    assert runner.send_now(abo, FIRST)[0]
    _, found, link, _ = sent.calls[-1]
    assert found.team == ""
    assert "team=" not in link
    assert figures(found)[label].startswith("2 | ")
    # Mit Teamfilter stehen in der Übersicht keine Ticketzahlen aller Teams.
    stores.user_receivers.delete_for(anna, abo.receiver_id)
    overview = subscribe(stores, runner, anna, OVERVIEW, "Basis")
    assert runner.send_now(overview, FIRST)[0]
    found = sent.calls[-1][1]
    assert found.team == "Basis"
    assert any("Tickets haben kein" in note for note in found.notes)
    assert "liegengeblieben" not in str(found)


def test_a_lost_right_stops_the_message(stores: Stores, tmp_path: Path) -> None:
    sent = Sent()
    runner = make_runner(stores, tmp_path, sent)
    anna = stores.user("anna", apps=(REPORTS_APP,))
    for report, title in ((VULN, "Schwachstellenbericht"), (TICKETS, "Ticketbericht")):
        abo = subscribe(stores, runner, anna, report)
        assert runner.send_now(abo, FIRST) == (False, f"kein Zugriff auf den {title}")
        stores.user_receivers.delete_for(anna, abo.receiver_id)
    assert sent.calls == []


def test_tickets_know_no_team(stores: Stores, tmp_path: Path) -> None:
    runner = make_runner(stores, tmp_path)
    anna = stores.user("anna", apps=APPS)
    target = hook(stores, anna)
    with pytest.raises(AboError) as error:
        runner.abos.add(anna, target, CADENCE_MONTH, "Betrieb", FIRST, TICKETS)
    assert error.value.field == "team"
    with pytest.raises(AboError) as error:
        runner.abos.add(anna, target, CADENCE_MONTH, "", FIRST, "unbekannt")
    assert error.value.field == "report"


def test_the_filter_follows_a_renamed_team(stores: Stores, tmp_path: Path) -> None:
    runner = make_runner(stores, tmp_path)
    anna = stores.user("anna", apps=APPS)
    abo = subscribe(stores, runner, anna, VULN, "Betrieb")
    SuggestionStore(stores.database, (FIREWALL_APP,)).rename(
        "team", "Betrieb", "Plattform", apply_to_records=True
    )
    assert runner.abos.get_for(anna, abo.id).team == "Plattform"  # type: ignore[union-attr]


def test_messages_carry_figures_and_escape_html(
    stores: Stores, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = make_runner(stores, tmp_path)
    anna = stores.user("anna", apps=APPS)
    mails: list[tuple[str, str, str, list[object]]] = []
    posts: list[dict[str, object]] = []
    monkeypatch.setattr(
        report_abo,
        "send_email",
        lambda smtp, to, subject, text, html, attachments=(): mails.append(
            (subject, text, html, list(attachments))
        ),
    )
    monkeypatch.setattr(report_abo, "post_json", lambda url, body, token="": posts.append(body))
    for kind in (KIND_EMAIL, KIND_TEAMS, KIND_WEBHOOK):
        target = hook(stores, anna, kind, name=kind)
        number = runner.abos.add(anna, target, CADENCE_MONTH, "", FIRST, VULN)
        ok, result = runner.send_now(runner.abos.get_for(anna, number), FIRST)  # type: ignore[arg-type]
        assert ok, result
    subject, text, html, attachments = mails[0]
    assert subject.startswith("Schwachstellenbericht ")
    assert subject.endswith(": November 2026")
    assert "  - Kritisch: 3 (" in text
    assert "<li>Kritisch: <strong>3</strong>" in html
    assert attachments == []
    card, webhook = posts
    assert card["type"] == "message"
    assert "'title': 'Kritisch', 'value': '3 (" in str(card)
    assert (webhook["report"], webhook["period"]) == (VULN, "2026-11")
    assert webhook["blocks"][0]["figures"][0]["value"] == "3"  # type: ignore[index]

    period = month_period("2026-11", datetime(2026, 12, 1, tzinfo=UTC).date())
    assert period is not None
    many = tuple(Block(f"<b>{n}</b>", (Figure("<i>", "1", "&"),)) for n in range(40))
    found = KeyFigures(KINDS[TICKETS], period, "", many)
    markup = report_messages.html_body(found, "<T>", "")
    assert "<b>" not in markup
    assert "&lt;i&gt;" in markup
    assert "10 weitere Abschnitte im Portal." in str(report_messages.teams_card(found, "T", ""))


def test_the_form_offers_what_the_account_may_open(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        users = Repository(Database(settings.database_path))
        password = "Ein-anderes-Passwort-2026!"
        users.create_user("anna", password, ROLE_VIEWER, apps=[REPORTS_APP, TICKETBOARD_APP])
        assert login(client, "anna", password).status_code == 303
        token = csrf_from(client.get("/account/notifications").text)
        client.post(
            "/account/notifications/receivers/new",
            data={
                "csrf_token": token,
                "name": "H",
                "kind": KIND_WEBHOOK,
                "url": HOOK,
                "enabled": "1",
            },
        )
        page = client.get("/account/notifications").text
        form = page.split('action="/account/notifications/reports/new"', 1)[1].split("</form>")[0]
        assert f'<option value="{TICKETS}">Ticketbericht (ohne Sachgebiet)</option>' in form
        assert f'value="{VULN}"' not in form
        receiver = form.split('name="receiver">', 1)[1].split('value="', 1)[1].split('"', 1)[0]
        data = {"csrf_token": token, "cadence": CADENCE_MONTH, "team": "", "receiver": receiver}
        bad = client.post("/account/notifications/reports/new", data={**data, "report": VULN})
        assert bad.status_code == 400
        assert "Bitte einen Bericht aus der Liste wählen." in bad.text
        client.post("/account/notifications/reports/new", data={**data, "report": TICKETS})
        page = client.get("/account/notifications").text
        assert '<td data-label="Bericht">Ticketbericht</td>' in page
        with Database(settings.database_path).connect() as conn:
            entry = conn.execute(
                "SELECT target FROM audit_log WHERE action LIKE '%Bericht abonnieren%'"
            ).fetchone()
        assert "Ticketbericht, monatlich" in entry["target"]


def test_the_migration_keeps_subscriptions(stores: Stores, tmp_path: Path) -> None:
    """Bestehende Abos bleiben Abos der Management-Summary, mit ihrem Takt und letzten Versand."""
    runner = make_runner(stores, tmp_path)
    anna = stores.user("anna", apps=(REPORTS_APP,))
    target = hook(stores, anna)
    number = runner.abos.add(anna, target, CADENCE_MONTH, "Betrieb", FIRST)
    runner.abos.record(number, period="2026-10", ok=True, result="gesendet", now=FIRST)
    before = runner.abos.get_for(anna, number)
    script = next(s for s in _MIGRATIONS if "report_subscriptions_new" in s)
    old = next(s for s in _MIGRATIONS if "report_subscriptions (" in s)
    with closing(sqlite3.connect(stores.database.path)) as conn, conn:
        conn.execute("ALTER TABLE report_subscriptions RENAME TO alt")
        conn.execute("DROP INDEX idx_report_subscriptions_user")
        for statement in _split_statements(old):
            conn.execute(statement)
        columns = "id, user_id, user_receiver_id, cadence, team, enabled, created_at, last_period, last_attempt_at, last_ok, last_result"  # noqa: E501
        conn.execute(f"INSERT INTO report_subscriptions ({columns}) SELECT {columns} FROM alt")  # noqa: S608
        conn.execute("DROP TABLE alt")
        for _ in range(2):  # wiederholbar
            for statement in _split_statements(script):
                conn.execute(statement)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    after = runner.abos.get_for(anna, number)
    assert after == before
    assert after is not None
    assert after.report == SUMMARY
    # Mit dem Ziel gehen weiter auch die Abos.
    stores.user_receivers.delete_for(anna, target)
    assert runner.abos.for_user(anna) == []
