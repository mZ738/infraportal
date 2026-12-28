"""Die vier Brücken zum Standardziel einer Person: Aufgaben, Dokumentation, Git, Zugriffstoken.

Hält je Brücke fest, an wen die Nachricht geht und was in ihr steht. Die Tests gelten vor wie
nach dem Zusammenlegen der Brücken (``web/default_target.py``): gleiche Empfänger, gleiche Texte,
gleiche Bedingungen.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from infraportal.config import Settings, load_settings
from infraportal.devopsreminder import Reminder, ReminderError
from infraportal.docs import notify as docs_notify
from infraportal.git import notify as git_notify
from infraportal.notifications.delivery import DeliveryError
from infraportal.notifications.store import UserReceiverStore
from infraportal.notifications.weekly import Digest, Line, Section
from infraportal.tasks import notify as tasks_notify
from infraportal.web.devops_reminder import reminder_sender
from infraportal.web.doc_bridge import doc_sender
from infraportal.web.git_bridge import git_sender
from infraportal.web.task_notifications import task_sender

from ..conftest import base_env

BASE = "https://portal.example.test"
FOOTER = "Benachrichtigungen ändern"


@dataclass(frozen=True)
class Receiver:
    name: str = "Mail"


class Receivers:
    """Standardziel nur für die Benutzer in ``known``."""

    def __init__(self, *known: int) -> None:
        self.known = set(known)
        self.asked: list[int] = []

    def default_for(self, user_id: int) -> Receiver | None:
        self.asked.append(user_id)
        return Receiver() if user_id in self.known else None

    def secrets(self, receiver: Receiver) -> tuple[str, str]:
        return "", ""


class Outbox:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, *args: Any) -> None:
        self.calls.append(args)


def refuse(*_: Any) -> None:
    raise DeliveryError("Mailserver nicht erreichbar (OSError)")


def store(receivers: Receivers) -> UserReceiverStore:
    return cast(UserReceiverStore, receivers)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings({**base_env(tmp_path), "BASE_URL": BASE})


def only_call(outbox: Outbox, receivers: Receivers) -> tuple[Digest, str, str]:
    """Genau ein Versand an das Standardziel, mit dessen Secrets; liefert den Rest."""
    ((receiver, secrets, digest, key, owner),) = outbox.calls
    assert receiver == Receiver()
    assert secrets == receivers.secrets
    return digest, key, owner


# --- Aufgaben ---------------------------------------------------------------------------------


def task_message() -> tasks_notify.Message:
    return tasks_notify.Message(
        kind=tasks_notify.KIND_ASSIGNED,
        key="2026-12-07",
        owner="bert",
        title="Aufgabe zugewiesen: Neu",
        intro="Anna Beispiel hat dir eine Aufgabe zugewiesen.",
        sections=(
            tasks_notify.Section(
                "Neu zugewiesen",
                (tasks_notify.Line("Neu, fällig heute", "/tasks/4"),),
                2,
            ),
        ),
        links=(tasks_notify.Line("Meine Aufgaben", "/tasks/mine"),),
    )


def test_aufgaben_empfaenger_und_text(settings: Settings) -> None:
    receivers, outbox = Receivers(5), Outbox()
    send = task_sender(settings, store(receivers), outbox)
    assert send(5, task_message()) is True
    assert receivers.asked == [5]
    digest, key, owner = only_call(outbox, receivers)
    assert (key, owner) == ("2026-12-07", "bert")
    assert digest == Digest(
        title="Aufgabe zugewiesen: Neu",
        intro="Anna Beispiel hat dir eine Aufgabe zugewiesen.",
        sections=(
            Section("aufgaben", "Neu zugewiesen", (Line("Neu, fällig heute", "/tasks/4"),), 2),
        ),
        base_url=BASE,
        links=(Line("Meine Aufgaben", "/tasks/mine"),),
        footer=FOOTER,
        kind=tasks_notify.KIND_ASSIGNED,
        period="day",
    )


def test_aufgaben_ohne_ziel_und_fehler(settings: Settings) -> None:
    receivers, outbox = Receivers(5), Outbox()
    assert task_sender(settings, store(receivers), outbox)(6, task_message()) is False
    assert outbox.calls == []
    with pytest.raises(tasks_notify.NotifyError, match="Mailserver nicht erreichbar") as caught:
        task_sender(settings, store(receivers), refuse)(5, task_message())
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


# --- Dokumentation und Git --------------------------------------------------------------------

NOTICE_BRIDGES = [
    pytest.param(doc_sender, docs_notify, "dokumentation", "Dokumentation", id="dokumentation"),
    pytest.param(git_sender, git_notify, "git", "Git", id="git"),
]


def notice_of(module: Any) -> Any:
    return module.Notice(
        kind=module.KIND_CHANGED,
        key="2026-12-08",
        title="Geändert: Wiederanlauf",
        intro="anna hat etwas geändert.",
        line="Wiederanlauf",
        link="/eintrag/7",
    )


@pytest.mark.parametrize(("sender", "module", "area", "heading"), NOTICE_BRIDGES)
def test_hinweis_empfaenger_und_text(
    settings: Settings, sender: Any, module: Any, area: str, heading: str
) -> None:
    receivers, outbox = Receivers(7), Outbox()
    send = sender(settings, store(receivers), outbox)
    assert send(7, notice_of(module)) is True
    assert receivers.asked == [7]
    digest, key, owner = only_call(outbox, receivers)
    assert (key, owner) == ("2026-12-08", "")
    assert digest == Digest(
        title="Geändert: Wiederanlauf",
        intro="anna hat etwas geändert.",
        sections=(Section(area, heading, (Line("Wiederanlauf", "/eintrag/7"),)),),
        base_url=BASE,
        footer=FOOTER,
        kind=module.KIND_CHANGED,
        period="day",
    )


@pytest.mark.parametrize(("sender", "module", "area", "heading"), NOTICE_BRIDGES)
def test_hinweis_ohne_ziel_und_fehler(
    settings: Settings, sender: Any, module: Any, area: str, heading: str
) -> None:
    receivers, outbox = Receivers(7), Outbox()
    assert sender(settings, store(receivers), outbox)(8, notice_of(module)) is False
    assert outbox.calls == []
    with pytest.raises(module.NotifyError, match="Mailserver nicht erreichbar") as caught:
        sender(settings, store(receivers), refuse)(7, notice_of(module))
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    ("module", "label"),
    [
        pytest.param(docs_notify, "Dokumentation", id="dokumentation"),
        pytest.param(git_notify, "Git", id="git"),
    ],
)
def test_hinweis_an_mehrere_ein_fehler_stoert_niemanden(
    module: Any, label: str, caplog: pytest.LogCaptureFixture
) -> None:
    notice = notice_of(module)
    got: list[int] = []

    def send(user_id: int, sent: Any) -> bool:
        assert sent is notice
        if user_id == 2:
            raise module.NotifyError("Mailserver antwortet mit 550")
        if user_id == 3:
            raise RuntimeError("geheim")
        got.append(user_id)
        return True

    module.deliver(None, [1, 2], notice)  # ohne Versand: nichts
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        module.deliver(send, [1, 2, 3, 4], notice)
    assert got == [1, 4]
    logged = [
        (record.name, record.levelname, record.getMessage())
        for record in caplog.records
        if record.name == module.__name__
    ]
    assert logged == [
        (
            module.__name__,
            "WARNING",
            f"{label}: Nachricht nicht zugestellt (Mailserver antwortet mit 550)",
        ),
        (module.__name__, "ERROR", f"{label}: Nachricht nicht zugestellt (RuntimeError)"),
    ]


# --- Zugriffstoken für Azure DevOps -----------------------------------------------------------


def reminder() -> Reminder:
    return Reminder(9, "erika", date(2027, 3, 28), "Token läuft ab", "Noch 3 Tage.", "2027-03-25")


def test_token_empfaenger_und_text(settings: Settings) -> None:
    receivers, outbox = Receivers(9), Outbox()
    assert reminder_sender(settings, store(receivers), outbox)(reminder()) is True
    assert receivers.asked == [9]
    digest, key, owner = only_call(outbox, receivers)
    assert (key, owner) == ("2027-03-25", "erika")
    assert digest == Digest(
        title="Token läuft ab",
        intro="Noch 3 Tage.",
        sections=(
            Section(
                "devops",
                "Azure DevOps",
                (Line("Neues Token im Konto eintragen", f"{BASE}/account#devops"),),
            ),
        ),
        base_url=BASE,
        footer=FOOTER,
        kind="portal.devops.token",
        period="day",
    )


def test_token_ohne_adresse_des_portals_ohne_link(tmp_path: Path) -> None:
    bare = load_settings(base_env(tmp_path))
    assert not bare.base_url
    receivers, outbox = Receivers(9), Outbox()
    assert reminder_sender(bare, store(receivers), outbox)(reminder()) is True
    digest, _, _ = only_call(outbox, receivers)
    assert digest.base_url == ""
    assert digest.sections[0].lines == (Line("Neues Token im Konto eintragen", ""),)


def test_token_ohne_ziel_und_fehler(settings: Settings) -> None:
    receivers, outbox = Receivers(), Outbox()
    assert reminder_sender(settings, store(receivers), outbox)(reminder()) is False
    assert outbox.calls == []
    with pytest.raises(ReminderError, match="Mailserver nicht erreichbar") as caught:
        reminder_sender(settings, store(Receivers(9)), refuse)(reminder())
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
