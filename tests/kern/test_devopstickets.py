"""Der gemeinsame Ablauf „Ticket in Azure DevOps anlegen“ (``devopstickets``).

Was die Anwendungen daraus machen, prüfen ihre eigenen Tests: tests/tickets, tests/certificates,
tests/firewall und tests/adcompare.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from infraportal.devopsaccounts import OwnTokenRequired
from infraportal.devopstickets import (
    FAILED,
    STATUS_FAILED,
    STATUS_NO_TOKEN,
    Reasons,
    TicketLog,
    TicketNotCreated,
    explain,
    number_list,
    personal_client,
    send,
)
from infraportal.env import ConfigError
from infraportal.integrations.azuredevops.client import AzureDevOpsError
from infraportal.integrations.azuredevops.target import TicketTarget, due_in


def _log() -> tuple[TicketLog, list[tuple[str, str]]]:
    written: list[tuple[str, str]] = []
    return TicketLog(lambda target, outcome: written.append((target, outcome))), written


def _raise(error: Exception) -> object:
    raise error


def test_without_an_own_token_the_status_is_403() -> None:
    with pytest.raises(TicketNotCreated) as caught:
        personal_client(lambda: _raise(OwnTokenRequired()))
    assert caught.value.status == STATUS_NO_TOKEN == 403
    assert caught.value.token_missing
    assert "eigenes Zugriffstoken" in str(caught.value)


def test_an_unreadable_token_is_a_failure_with_its_reason() -> None:
    with pytest.raises(TicketNotCreated) as caught:
        personal_client(lambda: _raise(AzureDevOpsError("Token nicht lesbar")))
    assert caught.value.status == STATUS_FAILED == 502
    assert not caught.value.token_missing
    assert str(caught.value) == "Token nicht lesbar"


def test_the_access_is_handed_on_unchanged() -> None:
    client = object()
    assert personal_client(lambda: client) is client
    assert personal_client(lambda: None) is None


def test_a_created_ticket_is_logged_with_its_number() -> None:
    log, written = _log()
    assert send(log, "unter #7: Titel", lambda: 4711) == 4711
    assert written == [("#4711 unter #7: Titel", "ok")]


def test_the_entry_after_success_may_say_more() -> None:
    log, written = _log()
    result = send(
        log,
        "kurz",
        lambda: {"id": 12},
        number=lambda found: found["id"],
        created="lang (Bilder: 2)",
    )
    assert result == {"id": 12}
    assert written == [("#12 lang (Bilder: 2)", "ok")]


@pytest.mark.parametrize(
    "error", [AzureDevOpsError("HTTP 400: Feld fehlt"), ConfigError("HTTP 400: Feld fehlt")]
)
def test_a_failure_is_logged_with_its_reason(error: Exception) -> None:
    log, written = _log()
    with pytest.raises(TicketNotCreated) as caught:
        send(log, "x" * 200, lambda: _raise(error))
    assert caught.value.status == 502
    assert str(caught.value) == "HTTP 400: Feld fehlt"
    # Das Ziel ist gekürzt, damit der Grund in die 200 Zeichen des Protokolls passt.
    assert written == [(f"{'x' * 80} (HTTP 400: Feld fehlt)", FAILED)]


def test_a_refusal_from_inside_is_not_logged_twice() -> None:
    log, written = _log()
    with pytest.raises(TicketNotCreated):
        send(log, "x", lambda: _raise(TicketNotCreated("schon vermerkt")))
    assert written == []


def test_other_errors_are_not_swallowed() -> None:
    log, written = _log()
    with pytest.raises(ZeroDivisionError):
        send(log, "x", lambda: 1 // 0)
    assert written == []


def test_numbers_are_listed_as_ranges() -> None:
    assert number_list([]) == ""
    assert number_list([7]) == "#7"
    assert number_list([303, 301, 302, 307, 301]) == "#301 bis #303, #307"
    long = number_list(range(1, 400, 2))
    assert len(long) <= 122
    assert long.endswith(" …")
    assert long.startswith("#1, #3, ")


def test_a_reason_is_kept_for_its_person_and_a_while() -> None:
    now = [100.0]
    reasons = Reasons(clock=lambda: now[0])
    key = reasons.put(5, "HTTP 400: Feld fehlt")
    assert reasons.get(5, key) == "HTTP 400: Feld fehlt"
    assert reasons.get(5, key) == "HTTP 400: Feld fehlt"  # ein neu geladenes Fenster zeigt ihn noch
    assert reasons.get(6, key) == ""
    assert reasons.get(5, "falsch") == ""
    assert reasons.get(5, "") == ""
    now[0] += Reasons.TTL_SECONDS + 1
    assert reasons.get(5, key) == ""


def test_reasons_do_not_pile_up() -> None:
    now = [0.0]
    reasons = Reasons(clock=lambda: now[0])
    first = reasons.put(1, "erster")
    keys = [reasons.put(1, f"Grund {index}") for index in range(Reasons.MAX_ENTRIES)]
    assert reasons.get(1, first) == ""
    assert reasons.get(1, keys[-1]) == f"Grund {Reasons.MAX_ENTRIES - 1}"
    now[0] += Reasons.TTL_SECONDS + 1
    reasons.put(1, "später")
    assert len(reasons._entries) == 1


def test_the_page_says_the_reason_or_where_it_is() -> None:
    assert explain(None, 1, "x") is None
    flash = ("error", "Das Ticket wurde nicht angelegt.")
    assert explain(flash, 1, "unbekannt") == (
        "error",
        "Das Ticket wurde nicht angelegt. Der Grund steht im Änderungsprotokoll.",
    )
    assert explain(flash, None, "") == explain(flash, 1, "unbekannt")


def test_a_target_builds_the_draft() -> None:
    target = TicketTarget(project="Betrieb", assigned_to="FIRMA\\netz", parent_id=77)
    draft = target.draft("Titel", "<p>Text</p>", date(2027, 1, 31))
    assert (draft.project, draft.assigned_to, draft.parent_id) == ("Betrieb", "FIRMA\\netz", 77)
    assert (draft.title, draft.description_html) == ("Titel", "<p>Text</p>")
    assert draft.due_date == date(2027, 1, 31)
    assert TicketTarget().draft("T", "", None).project == ""


def test_the_due_date_counts_in_the_portal_time_zone() -> None:
    # 23:30 UTC am 31.12. ist in Berlin schon der 1.1.: Die Frist beginnt dort.
    late = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    assert due_in(30, late, ZoneInfo("Europe/Berlin")) == date(2027, 1, 31)
    assert due_in(30, late, UTC) == date(2027, 1, 30)
    assert due_in(0, late, ZoneInfo("America/New_York")) == date(2026, 12, 31)
