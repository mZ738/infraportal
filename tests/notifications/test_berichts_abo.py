"""Seit 3.68.0: Abo der Management-Summary je Person, wöchentlich oder monatlich.

E-Mail mit PDF-Anhang und Link, Teams und Webhook nur Ampel und
Link, Sachgebiet als Filter. Takt wie die Wochenübersicht, monatlich am Ersten.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from infraportal.config import REPORTS_APP, VULNERABILITIES_APP, load_settings
from infraportal.monitoring.receivers import KIND_EMAIL, KIND_TEAMS, KIND_WEBHOOK, ReceiverInput
from infraportal.notifications import report_abo
from infraportal.notifications.delivery import DeliveryError
from infraportal.notifications.report_abo import (
    CADENCE_MONTH,
    CADENCE_WEEK,
    AboError,
    ReportAboRunner,
    last_complete,
    teams_card,
    webhook_payload,
)
from infraportal.reports.summary import Summary

from ..conftest import base_env, csrf_from, login, make_client
from .test_benachrichtigungen_3440 import HOOK, Stores

# Montag, 7. Dezember 2026, 06:00 UTC = 07:00 in Berlin; Dienstag, 1. Dezember 2026 ebenso.
MONDAY_7 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
FIRST = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)


class Sent:
    def __init__(self, fail: int = 0) -> None:
        self.calls: list[tuple[int, Summary, str, bytes]] = []
        self.fail = fail

    def __call__(self, abo, found, link, document) -> None:  # type: ignore[no-untyped-def]
        if self.fail:
            self.fail -= 1
            raise DeliveryError("Gegenstelle antwortet mit HTTP 503")
        self.calls.append((abo.id, found, link, document))


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    return Stores(tmp_path)


def make_runner(stores: Stores, tmp_path: Path, sent: Sent | None = None) -> ReportAboRunner:
    settings = load_settings({**base_env(tmp_path), "BASE_URL": "https://portal.example.test"})
    return ReportAboRunner(
        stores.database, settings, user_receivers=stores.user_receivers, send=sent
    )


def hook(stores: Stores, user_id: int, kind: str = KIND_WEBHOOK, name: str = "Hook") -> int:
    return stores.user_receivers.add_for(
        user_id,
        ReceiverInput(
            name=name,
            kind=kind,
            address="leitung@firma.example" if kind == KIND_EMAIL else "",
            url="" if kind == KIND_EMAIL else HOOK,
            token="",
            min_severity="warning",
            enabled=True,
        ),
    )


def test_last_complete_period() -> None:
    assert last_complete(CADENCE_WEEK, date(2026, 12, 7)).key == "2026-W49"
    assert last_complete(CADENCE_WEEK, date(2027, 1, 4)).key == "2026-W53"
    assert last_complete(CADENCE_MONTH, date(2026, 12, 1)).key == "2026-11"
    assert last_complete(CADENCE_MONTH, date(2027, 1, 1)).key == "2026-12"
    assert not last_complete(CADENCE_MONTH, date(2026, 12, 1)).running


def test_store_checks_input(stores: Stores, tmp_path: Path) -> None:
    runner = make_runner(stores, tmp_path)
    anna = stores.user("anna", apps=(REPORTS_APP,))
    bert = stores.user("bert", apps=(REPORTS_APP,))
    own = hook(stores, anna)
    foreign = hook(stores, bert)
    with pytest.raises(AboError) as error:
        runner.abos.add(anna, foreign, CADENCE_WEEK, "", MONDAY_7)
    assert error.value.field == "receiver"
    with pytest.raises(AboError):
        runner.abos.add(anna, own, "taeglich", "", MONDAY_7)
    number = runner.abos.add(anna, own, CADENCE_MONTH, "  SG   A ", MONDAY_7)
    found = runner.abos.get_for(anna, number)
    assert found is not None
    assert (found.team, found.cadence_title, found.receiver_name) == ("SG A", "monatlich", "Hook")
    assert runner.abos.get_for(bert, number) is None
    assert not runner.abos.delete(bert, number)
    # Wird das Ziel gelöscht, gehen seine Abos mit.
    stores.user_receivers.delete_for(anna, own)
    assert runner.abos.for_user(anna) == []


def test_weekly_and_monthly_schedule(stores: Stores, tmp_path: Path) -> None:
    sent = Sent()
    runner = make_runner(stores, tmp_path, sent)
    anna = stores.user("anna", apps=(REPORTS_APP, VULNERABILITIES_APP))
    target = hook(stores, anna)
    weekly = runner.abos.add(anna, target, CADENCE_WEEK, "", MONDAY_7)
    monthly = runner.abos.add(anna, target, CADENCE_MONTH, "", MONDAY_7)
    # Vor der Uhrzeit nichts, am Montag ab 07:00 die Vorwoche.
    assert runner.run_due(MONDAY_7 - timedelta(minutes=1)) is None
    assert runner.run_due(MONDAY_7) == "1 gesendet, 0 gescheitert"
    abo_id, found, link, document = sent.calls[0]
    assert abo_id == weekly
    assert found.period.key == "2026-W49"
    assert link == "https://portal.example.test/reports/zusammenfassung?week=2026-W49"
    assert document.startswith(b"%PDF-1.4")
    # Nur Anwendungen, die Anna öffnen darf.
    assert [area.app for area in found.areas] == [VULNERABILITIES_APP]
    # Einmal je Woche, auch am Dienstag nichts mehr.
    assert runner.run_due(MONDAY_7 + timedelta(hours=3)) is None
    assert runner.run_due(MONDAY_7 + timedelta(days=1)) is None
    # Am Ersten der Vormonat.
    assert runner.run_due(FIRST) == "1 gesendet, 0 gescheitert"
    assert sent.calls[-1][0] == monthly
    assert sent.calls[-1][1].period.key == "2026-11"
    assert runner.abos.get_for(anna, monthly).last_period == "2026-11"  # type: ignore[union-attr]


def test_failure_is_retried_after_half_an_hour(stores: Stores, tmp_path: Path) -> None:
    sent = Sent(fail=1)
    runner = make_runner(stores, tmp_path, sent)
    anna = stores.user("anna", apps=(REPORTS_APP,))
    number = runner.abos.add(anna, hook(stores, anna), CADENCE_WEEK, "", MONDAY_7)
    assert runner.run_due(MONDAY_7) == "0 gesendet, 1 gescheitert"
    failed = runner.abos.get_for(anna, number)
    assert failed is not None
    assert (failed.last_ok, failed.last_period) == (False, "")
    assert failed.last_result == "Gegenstelle antwortet mit HTTP 503"
    assert runner.run_due(MONDAY_7 + timedelta(minutes=10)) is None
    assert runner.run_due(MONDAY_7 + timedelta(minutes=31)) == "1 gesendet, 0 gescheitert"


def test_without_access_to_reports_nothing_goes_out(stores: Stores, tmp_path: Path) -> None:
    sent = Sent()
    runner = make_runner(stores, tmp_path, sent)
    anna = stores.user("anna", apps=(VULNERABILITIES_APP,))
    number = runner.abos.add(anna, hook(stores, anna), CADENCE_WEEK, "", MONDAY_7)
    assert runner.run_due(MONDAY_7) == "0 gesendet, 1 gescheitert"
    assert sent.calls == []
    assert runner.abos.get_for(anna, number).last_result == "kein Zugriff auf die Berichte"  # type: ignore[union-attr]


def test_restricted_owner_sees_only_own_teams(stores: Stores, tmp_path: Path) -> None:
    sent = Sent()
    runner = make_runner(stores, tmp_path, sent)
    anna = stores.user("anna", apps=(REPORTS_APP,))
    stores.users.set_teams("anna", ("SG-A",), restricted=True)
    owner = runner.owner(anna)
    assert owner is not None
    assert owner.teams == ("SG-A",)
    target = hook(stores, anna)
    number = runner.abos.add(anna, target, CADENCE_WEEK, "SG-B", MONDAY_7)
    abo = runner.abos.get_for(anna, number)
    assert abo is not None
    ok, _ = runner.send_now(abo, MONDAY_7)
    assert ok
    # Ein fremdes Sachgebiet fällt weg; die Einschränkung gilt trotzdem.
    assert sent.calls[-1][1].team == ""
    # „Jetzt senden“ berührt den Takt nicht.
    assert runner.abos.get_for(anna, number).last_period == ""  # type: ignore[union-attr]


def test_messages_per_kind(stores: Stores, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = make_runner(stores, tmp_path)
    anna = stores.user("anna", apps=(REPORTS_APP, VULNERABILITIES_APP))
    mails: list[tuple[str, str, list[tuple[str, bytes]]]] = []
    posts: list[tuple[str, object, str]] = []
    monkeypatch.setattr(
        report_abo,
        "send_email",
        lambda smtp, to, subject, text, html, attachments=(): mails.append(
            (subject, html, list(attachments))
        ),
    )
    monkeypatch.setattr(
        report_abo, "post_json", lambda url, payload, token="": posts.append((url, payload, token))
    )
    for kind in (KIND_EMAIL, KIND_TEAMS, KIND_WEBHOOK):
        target = hook(stores, anna, kind, name=kind)
        abo = runner.abos.get_for(anna, runner.abos.add(anna, target, CADENCE_MONTH, "", FIRST))
        assert abo is not None
        ok, result = runner.send_now(abo, FIRST)
        assert ok, result
    subject, html, attachments = mails[0]
    assert (
        subject == "Management-Summary Infrastruktur-Portal: November 2026"
        or subject.startswith("Management-Summary ")
    )
    assert attachments[0][0] == "management-summary-2026-11.pdf"
    assert attachments[0][1].startswith(b"%PDF")
    assert "zusammenfassung?month=2026-11" in html
    teams, webhook = posts[0][1], posts[1][1]
    card = teams["attachments"][0]["content"]  # type: ignore[index]
    assert card["actions"][0]["url"].endswith("/reports/zusammenfassung?month=2026-11")
    facts = card["body"][1]["facts"]
    assert facts[0]["title"] == "Gesamt"
    assert [f["title"] for f in facts[1:]] == ["Schwachstellen"]
    # Teams und Webhook: nur Ampel und Link, keine Sätze.
    assert "Fund" not in str(teams)
    assert webhook["type"] == "portal.report"  # type: ignore[index]
    assert webhook["period"] == "2026-11"  # type: ignore[index]
    assert webhook["areas"] == [  # type: ignore[index]
        {"area": VULNERABILITIES_APP, "title": "Schwachstellen", "light": "ok"}
    ]
    assert "Fund" not in str(webhook)
    found = runner.content(abo, runner.owner(anna), last_complete(CADENCE_MONTH, date(2026, 12, 1)))  # type: ignore[arg-type]
    assert teams_card(found, "T", "")["attachments"][0]["content"].get("actions") is None  # type: ignore[index]
    assert webhook_payload(found, "T", "")["link"] == ""


def test_account_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_client(load_settings(base_env(tmp_path))) as client:
        login(client)
        page = client.get("/account/notifications")
        assert 'id="berichte"' in page.text
        assert (
            'Zum Abonnieren zuerst im Reiter <a href="#ziele">Ziele</a> ein eigenes Ziel anlegen.'
            in page.text
        )
        token = csrf_from(page.text)
        response = client.post(
            "/account/notifications/receivers/new",
            data={
                "csrf_token": token,
                "name": "Hook",
                "kind": KIND_WEBHOOK,
                "url": HOOK,
                "enabled": "1",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        page = client.get("/account/notifications")
        token = csrf_from(page.text)
        receiver = page.text.split('name="receiver">', 1)[1].split('value="', 1)[1].split('"', 1)[0]
        bad = client.post(
            "/account/notifications/reports/new",
            data={
                "csrf_token": token,
                "cadence": CADENCE_WEEK,
                "team": "Gibt-es-nicht",
                "receiver": receiver,
            },
        )
        assert bad.status_code == 400
        assert "Bitte ein Sachgebiet aus der Liste wählen." in bad.text
        added = client.post(
            "/account/notifications/reports/new",
            data={"csrf_token": token, "cadence": CADENCE_MONTH, "team": "", "receiver": receiver},
            follow_redirects=False,
        )
        assert added.headers["location"].endswith("?msg=notif_report_added#berichte")
        page = client.get("/account/notifications").text
        assert "monatlich" in page
        assert "noch keiner" in page
        # Das Formular zum Abonnieren steht seit dem einheitlichen Seitenaufbau über der Liste.
        [number] = set(re.findall(r"/account/notifications/reports/(\d+)/", page))
        monkeypatch.setattr(
            ReportAboRunner, "_deliver", lambda self, abo, found, link, document: None
        )
        sent = client.post(
            f"/account/notifications/reports/{number}/send",
            data={"csrf_token": token},
            follow_redirects=False,
        )
        assert sent.headers["location"].endswith("msg=notif_report_sent#berichte")
        page = client.get("/account/notifications").text
        assert "Jetzt gesendet:" in page
        off = client.post(
            f"/account/notifications/reports/{number}/enabled",
            data={"csrf_token": token},
            follow_redirects=False,
        )
        assert off.headers["location"].endswith("msg=notif_report_off#berichte")
        gone = client.post(
            f"/account/notifications/reports/{number}/delete",
            data={"csrf_token": token},
            follow_redirects=False,
        )
        assert gone.headers["location"].endswith("msg=notif_report_deleted#berichte")
        assert (
            client.post(
                f"/account/notifications/reports/{number}/send", data={"csrf_token": token}
            ).status_code
            == 404
        )
