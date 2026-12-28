"""Seit 4.3.0: Ablaufdatum des eigenen Zugriffstokens für Azure DevOps und die Erinnerung daran."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.devopsaccounts import expiry_text, stage_for
from infraportal.devopsreminder import DevopsReminder, Reminder, ReminderError
from infraportal.monitoring.receivers import ReceiverInput
from infraportal.notifications.delivery import DeliveryError
from infraportal.notifications.store import UserReceiverStore
from infraportal.repository import ROLE_USER, Repository
from infraportal.secretstore import SecretBox
from infraportal.web.devops_reminder import reminder_sender

from .test_special import OWN, azure, client, settings  # noqa: F401
from .test_tickets import OTHER, as_user

BERLIN = ZoneInfo("Europe/Berlin")
EXPIRY = date(2027, 3, 31)


def stored(settings: Settings) -> tuple[str | None, int | None]:  # noqa: F811
    with Database(settings.database_path).connect() as conn:
        row = conn.execute("SELECT expires_on, reminded FROM user_devops_tokens").fetchone()
    return row["expires_on"], row["reminded"]


def save(client: TestClient, token: str, **data: str) -> str:  # noqa: F811
    answer = client.post(
        "/account/devops", data={"csrf_token": token, **data}, follow_redirects=False
    )
    return answer.headers["location"].split("msg=")[1].split("#")[0]


def german(day: date) -> str:
    return f"{day:%d.%m.%Y}"


# --- Konto und Hinweis --------------------------------------------------------------------------


def test_day_is_stored_with_the_token_and_changed_without_it(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    today = datetime.now(settings.display_timezone).date()
    far, near = today + timedelta(days=90), today + timedelta(days=10)
    assert 'name="day_only"' not in client.get("/account").text
    assert save(client, token, day_only="1", expires_on=german(far)) == "devops_invalid"

    assert save(client, token, pat=OWN, expires_on=german(far)) == "devops_saved"
    assert stored(settings) == (far.isoformat(), None)
    assert f"gültig bis {german(far)}" in client.get("/account").text
    assert "läuft in" not in client.get("/").text

    assert save(client, token, day_only="1", expires_on=german(near)) == "devops_day_saved"
    # Wer 10 Tage vorher einträgt, bekommt die Stufe 14 nicht mehr.
    assert stored(settings) == (near.isoformat(), 14)
    text = f"läuft in 10 Tagen ab ({german(near)})"
    assert text in client.get("/").text
    assert text in client.get("/tickets/").text

    # Ein neues Token übernimmt das alte Datum nicht.
    assert save(client, token, pat=OWN, expires_on="") == "devops_saved"
    assert stored(settings) == (None, None)
    assert "ohne Ablaufdatum" in client.get("/account").text
    with Database(settings.database_path).connect() as conn:
        log = [row["action"] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Azure-DevOps-Token: Ablauf ändern" in log


@pytest.mark.parametrize("value", ["bald", "31.02.2027", "01.01.2020"])
def test_bad_day_changes_nothing(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    value: str,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert save(client, token, pat=OWN, expires_on=value) == "devops_day"
    assert "Kein eigenes Zugriffstoken" in client.get("/tickets/").text


def test_other_users_do_not_see_the_notice(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    today = datetime.now(settings.display_timezone).date()
    save(client, token, pat=OWN, expires_on=german(today))
    assert "läuft heute ab" in client.get("/").text
    client.cookies.clear()
    as_user(client, settings, "max", ROLE_USER, pat=False)
    assert "läuft heute ab" not in client.get("/").text


# --- Erinnerung ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "stage"), [(15, None), (14, 14), (4, 14), (3, 3), (1, 3), (0, 0), (-5, 0)]
)
def test_stage(days: int, stage: int | None) -> None:
    assert stage_for(days) == stage


def test_expiry_text() -> None:
    texts = [expiry_text(EXPIRY, EXPIRY - timedelta(days=n)) for n in (3, 1, 0, -1)]
    assert texts == [
        "läuft in 3 Tagen ab (31.03.2027)",
        "läuft morgen ab (31.03.2027)",
        "läuft heute ab (31.03.2027)",
        "ist am 31.03.2027 abgelaufen",
    ]


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    repository = Repository(database)
    for name in ("erika", "max"):
        repository.create_user(name, OTHER, ROLE_USER)
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO user_devops_tokens (user_id, secret, url, updated_at, expires_on)"
            " SELECT id, 'x', 'u', '2027-01-01T00:00:00Z', ? FROM users",
            (EXPIRY.isoformat(),),
        )
    return database


def at(days: int, hour: int = 9) -> datetime:
    day = EXPIRY - timedelta(days=days)
    return datetime(day.year, day.month, day.day, hour, tzinfo=BERLIN).astimezone(UTC)


def test_each_stage_is_sent_once(database: Database) -> None:
    sent: list[Reminder] = []
    job = DevopsReminder(database, BERLIN, lambda r: sent.append(r) is None)
    assert job.run_due(at(15)) == (0, 0)
    assert job.run_due(at(14, hour=7)) == (0, 0)  # vor 8 Uhr Ortszeit
    assert job.run_due(at(14)) == (2, 0)
    assert job.run_due(at(14, hour=10)) == (0, 0)
    assert job.run_due(at(13)) == (0, 0)
    assert job.run_due(at(2)) == (2, 0)  # am Tag 3 war das Portal aus
    assert job.run_due(at(0)) == (2, 0)
    assert job.run_due(at(-1)) == (0, 0)
    assert [r.username for r in sent] == ["erika", "max"] * 3
    assert "läuft in 2 Tagen ab" in sent[2].title
    with database.connect() as conn:
        assert conn.execute(
            "SELECT 1 FROM job_runs WHERE job = 'devops_reminder' AND ok = 1"
        ).fetchone()


def test_disabled_users_missing_targets_and_failures_stay_open(database: Database) -> None:
    with database.transaction() as conn:
        conn.execute("UPDATE users SET disabled_at = '2027-01-01' WHERE username = 'max'")
    asked: list[str] = []

    def failing(reminder: Reminder) -> bool:
        asked.append(reminder.username)
        raise ReminderError("Ziel antwortet nicht")

    assert DevopsReminder(database, BERLIN, failing).run_due(at(3)) == (0, 1)
    assert DevopsReminder(database, BERLIN, lambda _r: False).run_due(at(3)) == (0, 0)
    assert DevopsReminder(database, BERLIN, lambda _r: True).run_due(at(3)) == (1, 0)
    assert asked == ["erika"]


def test_day_changed_while_sending_is_not_marked(database: Database) -> None:
    def changing(reminder: Reminder) -> bool:
        with database.transaction() as conn:
            conn.execute("UPDATE user_devops_tokens SET expires_on = '2028-01-01'")
        return True

    DevopsReminder(database, BERLIN, changing).run_due(at(3))
    with database.connect() as conn:
        rows = conn.execute("SELECT reminded FROM user_devops_tokens").fetchall()
    assert [row["reminded"] for row in rows] == [None, None]


def test_sender_uses_the_default_target(
    settings: Settings,  # noqa: F811
    database: Database,
    tmp_path: Path,
) -> None:
    box = SecretBox(tmp_path / "portal.key")
    store = UserReceiverStore(database, lambda: box)
    calls: list[tuple] = []
    reminder = Reminder(1, "erika", EXPIRY, "Titel", "Text", "2027-03-28")
    send = reminder_sender(settings, store, lambda *args: calls.append(args))
    assert send(reminder) is False
    receiver = store.add_for(1, ReceiverInput("Mail", "email", address="a@firma.example"))
    store.set_default(1, receiver)
    assert send(reminder) is True
    digest = calls[0][2]
    assert (digest.title, digest.kind, calls[0][3]) == (
        "Titel",
        "portal.devops.token",
        "2027-03-28",
    )

    def refuse(*_args: object) -> None:
        raise DeliveryError("nicht erreichbar")

    with pytest.raises(ReminderError, match="nicht erreichbar"):
        reminder_sender(settings, store, refuse)(reminder)
