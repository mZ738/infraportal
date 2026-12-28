"""Sieben Routen arbeiten nicht mehr im Event-Loop.

Die Routen sind ``async def``, weil sie das Formular selbst lesen. Bis 3.70.x lasen sie danach
die Datenbank und renderten die Seite direkt im Event-Loop; solange wartete jede andere Anfrage.
Geprüft wird an den zwei Stellen, an denen diese Arbeit entsteht: an der Verbindung zur
Datenbank und am Rendern einer Vorlage. Beides darf während der Anfrage nur in einem
Worker-Thread laufen.
"""

from __future__ import annotations

import asyncio
import sqlite3
import traceback
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import infraportal
from infraportal.automic.client import parse_run
from infraportal.automic.repository import AutomicRepository
from infraportal.config import KNOWN_APPS, Settings, load_settings
from infraportal.db import Database, utc_now
from infraportal.host import PortalHost
from infraportal.web import create_app

from ..automic.fake import TOKEN, URL, FakeAutomic, row
from ..conftest import background_done, base_env, csrf_from, login, make_client
from ..ticketboard.test_ticket_uebersicht import BASE, DUE, PRIO, FakeBoard

SRC = Path(infraportal.__file__).parent
ROUTE_FILES = (
    "automic/web/",
    "ticketboard/web/",
    "web/admin_apps.py",
)
"""Pfade unter ``src/infraportal``; ein Eintrag mit ``/`` am Ende steht für ein Paket."""
STARTABLE = "JOBS.BEISPIEL.TAEGLICH"


@dataclass
class Seen:
    """Was die Routen während einer Anfrage getan haben, getrennt nach Ort."""

    loop: list[str] = field(default_factory=list)
    """Datenbank oder Vorlage im Thread der Event-Loop: jeder Eintrag ist ein Fund."""
    thread: list[str] = field(default_factory=list)
    """Dasselbe im Worker-Thread: der Beleg, dass die Arbeit überhaupt stattfand."""


def _in_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _chain() -> list[str]:
    """Die Funktionen der umgebauten Module in der Aufrufkette, außen zuerst.

    Der Neuaufbau des Portals nach dem Speichern der Anwendungen (``PortalHost.reload``) zählt
    nicht: Er gehört nicht zu diesem Umbau und läuft weiter dort, wo er bisher lief.
    """
    frames = traceback.extract_stack()
    if any(Path(f.filename).name == "host.py" and f.name == "reload" for f in frames):
        return []
    return [f"{where}:{frame.name}" for frame in frames if (where := _route_file(frame.filename))]


def _route_file(filename: str) -> str:
    """Der Pfad unter ``src/infraportal``, wenn die Datei zu ``ROUTE_FILES`` gehört, sonst leer."""
    try:
        where = Path(filename).relative_to(SRC).as_posix()
    except ValueError:
        return ""
    return where if where.startswith(ROUTE_FILES) else ""


@contextmanager
def watched(monkeypatch: pytest.MonkeyPatch) -> Iterator[Seen]:
    """Zeichnet auf, wo die umgebauten Routen die Datenbank öffnen und Vorlagen rendern.

    Anmeldung und Middleware zählen nicht: nur Aufrufe, in deren Aufrufkette eine der Dateien
    aus ``ROUTE_FILES`` steht. Im Threadpool läuft keine Loop (``get_running_loop`` wirft).
    """
    seen = Seen()
    connect = Database._connect
    template = Jinja2Templates.TemplateResponse

    def record(what: str) -> None:
        chain = _chain()
        if chain:
            (seen.loop if _in_loop() else seen.thread).append(f"{what}: {' > '.join(chain)}")

    def connect_spy(self: Database, **kwargs: str) -> sqlite3.Connection:
        record(f"Datenbank ({kwargs.get('scoped', '')})")
        return connect(self, **kwargs)

    def template_spy(self: Jinja2Templates, *args: object, **kwargs: object) -> object:
        record(f"Vorlage {args[1] if len(args) > 1 else kwargs.get('name')}")
        return template(self, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as patch:
        patch.setattr(Database, "_connect", connect_spy)
        patch.setattr(Jinja2Templates, "TemplateResponse", template_spy)
        yield seen


def _only_threads(seen: Seen, *expected: str) -> None:
    """Nichts im Event-Loop, und jede erwartete Arbeit steht im Worker-Thread."""
    assert seen.loop == []
    for part in expected:
        assert any(part in entry for entry in seen.thread), (part, seen.thread)


def _audit(settings: Settings, action: str) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT target, outcome FROM audit_log WHERE action = ? ORDER BY id", (action,)
        ).fetchall()


# --- Automic ------------------------------------------------------------------------------------


@pytest.fixture
def automic(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, FakeAutomic]]:
    """Portal mit eingerichtetem Automic ohne Netz, als Admin angemeldet, zwei Läufe gespeichert."""
    settings = load_settings(
        {
            **base_env(tmp_path),
            "AUTOMIC_URL": URL,
            "AUTOMIC_CLIENT": "100",
            "AUTOMIC_TOKEN": TOKEN,
            "AUTOMIC_STARTABLE": STARTABLE,
        }
    )
    with make_client(settings) as client:
        fake = FakeAutomic(started_run_id=9001)
        client.app.state.automic.state.sync.client.transport = fake  # type: ignore[attr-defined]
        assert login(client).status_code == 303
        now = utc_now()
        AutomicRepository(Database(settings.database_path)).store(
            [
                parse_run(row(1, "JOBS.FEHLER", status=1800, activation=now - timedelta(hours=1))),
                parse_run(
                    row(
                        2, "JOBS.HAENGT", status=1550, end=None, activation=now - timedelta(hours=5)
                    )
                ),
            ],
            now=now,
        )
        yield client, settings, fake


def test_automic_start_renders_in_the_threadpool(
    automic: tuple[TestClient, Settings, FakeAutomic], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, fake = automic
    token = csrf_from(client.get(f"/automic/start?name={STARTABLE}").text)
    form = {"csrf_token": token, "name": STARTABLE, "confirm": "1"}
    with watched(monkeypatch) as seen:
        started = client.post("/automic/start", data=form)
        fake.status = 403
        failed = client.post("/automic/start", data=form)
    assert started.status_code == 200
    assert f"{STARTABLE} gestartet, Lauf 9001" in started.text
    assert failed.status_code == 200
    assert "wurde nicht gestartet: Anmeldung abgelehnt (HTTP 403)" in failed.text
    _only_threads(seen, "Datenbank (read): automic/web/start.py", "Vorlage start.html")
    assert _audit(settings, "Automic-Objekt starten") == [
        (f"{STARTABLE} (Lauf 9001)", "gestartet"),
        (STARTABLE, "fehlgeschlagen"),
    ]


def test_automic_start_description_error_page_renders_in_the_threadpool(
    automic: tuple[TestClient, Settings, FakeAutomic], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, _fake = automic
    form = {"csrf_token": csrf_from(client.get("/automic/start").text), "name": STARTABLE}
    with watched(monkeypatch) as seen:
        too_long = client.post(
            "/automic/start/description", data={**form, "description": "x" * 301}
        )
        saved = client.post(
            "/automic/start/description",
            data={**form, "description": "Tagesabschluss"},
            follow_redirects=False,
        )
    assert too_long.status_code == 400
    assert "höchstens 300 Zeichen" in too_long.text
    assert saved.headers["location"] == "/automic/start?msg=description_saved"
    _only_threads(seen, "Datenbank (read): automic/web/start.py", "Vorlage start.html")
    assert _audit(settings, "Beschreibung eines Automic-Objekts setzen") == [
        (STARTABLE, "gespeichert")
    ]


def test_automic_fetch_check_renders_in_the_threadpool(
    automic: tuple[TestClient, Settings, FakeAutomic], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, fake = automic
    fake.runs = [row(1, activation=utc_now() - timedelta(hours=1))]
    token = csrf_from(client.get("/automic/fetches").text)
    with watched(monkeypatch) as seen:
        check = client.post("/automic/fetches/check", data={"csrf_token": token})
    assert check.status_code == 200
    assert "Verbindung in Ordnung: Automic meldet 1 Läufe im Mandanten." in check.text
    _only_threads(seen, "Datenbank (read): automic/web/fetches.py", "Vorlage fetches.html")
    assert _audit(settings, "Verbindung zu Automic prüfen") == [("Automic", "ok")]


def test_automic_run_action_loads_the_run_in_the_threadpool(
    automic: tuple[TestClient, Settings, FakeAutomic], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, fake = automic
    token = csrf_from(client.get("/automic/runs/2/aktion?was=cancel").text)
    form = {"csrf_token": token, "action": "cancel", "confirm": "1"}
    with watched(monkeypatch) as seen:
        done = client.post("/automic/runs/2/aktion", data=form, follow_redirects=False)
        fake.status = 400
        refused = client.post("/automic/runs/2/aktion", data=form)
    assert done.headers["location"] == "/automic/runs/2?msg=cancelled"
    assert refused.status_code == 200
    assert "Automic hat abgelehnt: Automic antwortet mit HTTP 400" in refused.text
    _only_threads(seen, "Datenbank (read): automic/web/run_actions.py", "Vorlage run_action.html")
    assert _audit(settings, "Automic-Lauf abbrechen") == [
        ("JOBS.HAENGT (Lauf 2)", "abgebrochen"),
        ("JOBS.HAENGT (Lauf 2)", "fehlgeschlagen"),
    ]


# --- Ticket-Übersicht ---------------------------------------------------------------------------


@pytest.fixture
def board(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, str]]:
    """Portal mit Ticket-Übersicht und gelesenem Stand; liefert auch das CSRF-Token des Admins."""
    settings = load_settings(
        {
            **base_env(tmp_path),
            "AZDO_URL": BASE,
            "AZDO_PAT": "p" * 52,
            "AZDO_FIELD_DUE_DATE": DUE,
            "TICKETBOARD_PROJECTS": "Projekt",
            "TICKETBOARD_FIELD_PRIORITY": PRIO,
            "TICKETBOARD_DAYS_BY_PRIORITY": "Kritisch=3\nHoch=7\nNormal=14\nNiedrig=30",
        }
    )
    app = create_app(settings, start_scheduler=False, work_items=FakeBoard())
    with TestClient(app, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        token = csrf_from(client.get("/account").text)
        fetched = client.post(
            "/ticketboard/abrufen", data={"csrf_token": token}, follow_redirects=False
        )
        assert fetched.headers["location"] == "/ticketboard/?msg=started"
        background_done(client, "ticketboard")
        yield client, settings, token


def test_ticketboard_people_page_runs_in_the_threadpool(
    board: tuple[TestClient, Settings, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, token = board
    with watched(monkeypatch) as seen:
        answer = client.post(
            "/ticketboard/personen", data={"csrf_token": token, "project": "Projekt A"}
        )
    assert answer.status_code == 200
    assert "Beispiel, Erika" in answer.text
    assert "<h2>Tickets mit Personen</h2>" in answer.text
    _only_threads(seen, "Datenbank (read): ticketboard/web/board.py", "Vorlage ")
    assert _audit(settings, "Personen zu Tickets abrufen") == [
        ("5 Tickets (Projekt Projekt A)", "ok")
    ]


def test_ticketboard_people_export_runs_in_the_threadpool(
    board: tuple[TestClient, Settings, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, token = board
    with watched(monkeypatch) as seen:
        answer = client.post("/ticketboard/export.csv", data={"csrf_token": token})
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/csv")
    head = answer.content.decode("utf-8").splitlines()[0]
    assert head.endswith("Person;Konto;Mailadresse")
    _only_threads(seen, "Datenbank (read): ticketboard/web/export.py")
    assert len(_audit(settings, "Personen zu Tickets exportieren")) == 1


# --- Verwaltung → Anwendungen -------------------------------------------------------------------


@pytest.fixture
def admin(tmp_path: Path) -> Iterator[tuple[TestClient, Settings]]:
    env = base_env(tmp_path)
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        yield client, load_settings(env)


def test_admin_apps_save_reads_writes_and_renders_in_the_threadpool(
    admin: tuple[TestClient, Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = admin
    known = [app.id for app in KNOWN_APPS]
    token = csrf_from(client.get("/admin/apps").text)
    with watched(monkeypatch) as seen:
        nothing = client.post("/admin/apps", data={"csrf_token": token})
        saved = client.post(
            "/admin/apps",
            data={"csrf_token": token, "enabled": known[1:], "move": f"down:{known[0]}"},
            follow_redirects=False,
        )
        same = client.post(
            "/admin/apps", data={"csrf_token": token, "enabled": known[1:]}, follow_redirects=False
        )
    assert nothing.status_code == 400
    assert "Mindestens eine Anwendung muss eingeschaltet bleiben." in nothing.text
    # Seit dem Aufklappen der schmalen Zeilen nennt die Adresse nach einem Pfeil die Anwendung.
    assert saved.headers["location"] == f"/admin/apps?msg=apps_saved&open={known[0]}#app-{known[0]}"
    assert same.headers["location"] == "/admin/apps?msg=settings_unchanged"
    _only_threads(
        seen,
        "Datenbank (read): web/admin_apps.py",
        "Datenbank (write): web/admin_apps.py",
        "Vorlage admin_apps.html",
    )
    # Protokolliert wie bisher: je geänderter Einstellung ein Eintrag, in dieser Reihenfolge.
    with closing(sqlite3.connect(settings.database_path)) as conn:
        logged = conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE '%Anwendungen%' ORDER BY id"
        ).fetchall()
    order = [known[1], known[0], *known[2:]]
    assert logged == [
        ("Anwendungen ein-/ausschalten", f"aus: {known[0]}"),
        ("Reihenfolge der Anwendungen", ", ".join(order)),
    ]
