from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import apitokens, security, team_term
from infraportal.config import KNOWN_APPS, Settings, load_settings
from infraportal.db import Database
from infraportal.devopsaccounts import DevopsAccounts
from infraportal.integrations.azuredevops.client import AzureDevOpsError, WorkItemDraft
from infraportal.people import names
from infraportal.repository import Repository
from infraportal.runtime_settings import key_env
from infraportal.secretstore import SecretBox, key_file_path
from infraportal.setupsteps import STEPS, SetupSteps
from infraportal.suggestions import SuggestionStore
from infraportal.systems.suggestion_field import SystemSuggestionField
from infraportal.teamrestrictions import TeamRestrictions
from infraportal.web import create_app

TEST_PASSWORD = "korrekt-pferd-batterie"

# Der Bestand spricht von „Sachgebiet“ (Migration 140), und fast jeder Test prüft dessen Texte.
# Schon hier und nicht erst in der Fixture, weil manche Module Texte beim Import vergleichen.
team_term.DEFAULT_TERM = "sachgebiet"
team_term.configure(team_term.DEFAULT_TERM)


def undo_ticket_reference(conn: sqlite3.Connection) -> None:
    """Nimmt Migration 138 zurück (Spalte der Ticket-Nr. einer Firewall-Regel).

    Für Tests, die eine fertige Datenbank auf einen älteren Stand setzen und erneut migrieren:
    Ein RENAME COLUMN läuft kein zweites Mal.
    """
    conn.execute("ALTER TABLE firewall_rules RENAME COLUMN ticket_reference TO tfs_number")
    conn.execute("DROP INDEX idx_firewall_rules_ticket_reference")
    conn.execute("CREATE INDEX idx_firewall_rules_tfs_number ON firewall_rules(tfs_number)")


@pytest.fixture(autouse=True)
def fast_scrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "_SCRYPT_N", 2**10)
    monkeypatch.setattr(security, "_DUMMY_HASH", None)


@pytest.fixture(autouse=True)
def team_word() -> None:
    """Jeder Test beginnt mit „Sachgebiet“, auch wenn der vorige umgestellt hat. Eine neue
    Installation prüft ``tests/kern/test_team_begriff.py``."""
    team_term.configure("sachgebiet")


@pytest.fixture(autouse=True)
def users_set_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Benutzer, die ein Test anlegt, haben den Einrichtungs-Dialog schon hinter sich.

    Seit 4.10.0 führt die erste Anmeldung eines Kontos durch den Dialog (``web/setup_steps.py``):
    Die Anmeldung leitet dann nach ``/account/setup/…`` statt zur Startseite. Fast jeder Test
    meldet einen frisch angelegten Benutzer an und meint dessen Alltag, nicht seinen ersten Tag.
    Deshalb trägt ``Repository.create_user`` hier für jeden neuen Benutzer ein, dass ihm alle
    Schritte gezeigt wurden, über dieselben Aufrufe wie der Dialog selbst (``SetupSteps``). Das
    Portal bleibt dabei unverändert eingeschaltet: Ein Benutzer ohne diese Einträge bekommt den
    Dialog, auch im Test (erster Admin über ``/setup``, erste Anmeldung mit dem AD-Konto).

    Tests des Dialogs selbst ersetzen die Fixture im eigenen Modul durch eine leere
    (``tests/kern/test_einrichtung.py``).
    """
    create = Repository.create_user

    def create_set_up(self: Repository, *args, **kwargs):
        user = create(self, *args, **kwargs)
        steps = SetupSteps(self._db)
        for step in steps.offer(user.id, STEPS):
            steps.mark_shown(user.id, step)
        return user

    monkeypatch.setattr(Repository, "create_user", create_set_up)


@pytest.fixture(autouse=True)
def teams_restricted_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """``set_teams(..., restricted=True)`` in Tests: Die genannten Sachgebiete sind eingeschränkt.

    Bis Migration 133 stand der Schalter am Benutzer, und ``Repository.set_teams`` nahm ihn als
    ``restricted`` entgegen. Seit Migration 134 trägt ihn das Sachgebiet (``teamrestrictions.py``);
    ``set_teams`` kennt die Angabe nicht mehr. Viele Tests meinen aber genau das: „dieser Benutzer
    sieht nur diese Sachgebiete“. Für sie nimmt ``set_teams`` hier weiter ``restricted`` an und
    schränkt bei ``True`` die genannten Sachgebiete ein, über ``TeamRestrictions.save`` wie die
    Seite Verwaltung → Sachgebiete. ``False`` und ein Aufruf ohne Angabe ändern keinen Schalter,
    wie im Portal selbst. Die Regel dahinter bleibt die echte: Wer daneben ein offenes Sachgebiet
    hat, sieht alles.
    """
    plain = Repository.set_teams

    def set_teams(self: Repository, username, teams, *, restricted=None, leads=()):
        plain(self, username, teams, leads=leads)
        if restricted and teams:
            TeamRestrictions(self._db).save(dict.fromkeys(teams, True), "test")

    monkeypatch.setattr(Repository, "set_teams", set_teams)


@pytest.fixture(autouse=True)
def no_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kein Test fragt das echte DNS: Ohne eigene Tabelle ist jeder Name nicht auflösbar."""
    import socket

    from infraportal import dnslookup

    def unknown(name: str) -> tuple[str, ...]:
        raise socket.gaierror("kein DNS im Test")

    monkeypatch.setattr(dnslookup, "_resolve", unknown)


OWN_PAT = "a1" * 26
"""Ein eigenes Zugriffstoken, wie eine Person es unter „Konto“ hinterlegt."""
OWN_ACCOUNT = f"FIRMA{chr(92)}erika"
"""Das Konto, das das nachgebaute Azure DevOps zu einem eigenen Token nennt. Es ist das Konto,
dem die Tests der Anwendung Tickets zuweisen: Mit ihm steht es in der Auswahl „Zugewiesen an“."""


@dataclass
class FakeWorkItems:
    """Ersetzt den Aufruf von Azure DevOps: zählt Tickets hoch, auf Wunsch mit Fehler.

    ``with_pat`` liefert wie der echte Client den Zugang einer Person. Er legt über diesen
    gemeinsamen an (``drafts``) und merkt sich in ``own``, was mit einem eigenen Token entstand:
    ``drafts == own`` heißt, nichts lief über das gemeinsame Token."""

    next_id: int = 5000
    fail_on: str | None = None
    drafts: list[WorkItemDraft] = field(default_factory=list)
    validated: list[WorkItemDraft] = field(default_factory=list)
    own: list[WorkItemDraft] = field(default_factory=list)
    account: str = OWN_ACCOUNT

    def with_pat(self, pat: str) -> OwnWorkItems:
        return OwnWorkItems(self, pat)

    def validate(self, draft: WorkItemDraft) -> None:
        self.validated.append(draft)

    def create(self, draft: WorkItemDraft) -> int:
        if self.fail_on and self.fail_on in draft.title:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 400: Feld fehlt")
        self.drafts.append(draft)
        self.next_id += 1
        return self.next_id


@dataclass
class OwnWorkItems:
    """Zugang mit dem eigenen Token einer Person am nachgebauten Azure DevOps."""

    shared: FakeWorkItems
    pat: str

    def field_names(self) -> frozenset[str]:
        return frozenset()

    def current_account(self) -> str:
        return self.shared.account

    def create(self, draft: WorkItemDraft) -> int:
        number = self.shared.create(draft)
        self.shared.own.append(draft)
        return number

    def __getattr__(self, name: str) -> object:
        # Lesen (Abfragen eines Tests am gemeinsamen Zugang) geht an den gemeinsamen weiter.
        if name == "shared":
            raise AttributeError(name)
        return getattr(self.shared, name)


class FakeDevops(BaseHTTPRequestHandler):
    """Gefälschte REST-API von Azure DevOps; zeichnet Anfragen auf."""

    status = 200
    body: bytes = b'{"id": 4712, "rev": 1}'
    received: list[tuple[str, dict[str, str], bytes]] = []  # noqa: RUF012

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        type(self).received.append((self.path, dict(self.headers), self.rfile.read(length)))
        self.send_response(type(self).status)
        if type(self).status in {301, 302}:
            self.send_header("Location", "/woanders")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(type(self).body)))
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        self.do_POST()

    do_PATCH = do_POST  # noqa: N815


@pytest.fixture
def devops(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, type[FakeDevops]]]:
    """Gefälschtes Azure DevOps auf 127.0.0.1; liefert Adresse der Sammlung und den Handler."""
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    handler = type(
        "Handler",
        (FakeDevops,),
        {"received": [], "status": 200, "body": b'{"id": 4712, "rev": 1}'},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/Sammlung", handler
    finally:
        server.shutdown()
        server.server_close()


def only_apps(*app_ids: str) -> dict[str, str]:
    """Die Einstellung, mit der nur diese Anwendungen eingeschaltet sind."""
    known = [app.id for app in KNOWN_APPS]
    assert set(app_ids) <= set(known)
    return {"APPS_DISABLED": ",".join(app_id for app_id in known if app_id not in app_ids)}


def base_env(tmp_path: Path) -> dict[str, str]:
    return {
        "DATABASE_PATH": str(tmp_path / "portal.sqlite3"),
        "COOKIE_SECURE": "false",
        "NOTIFY_ENABLED": "false",
        "BOOTSTRAP_ADMIN_USERNAME": "admin",
        "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
    }


def name_person(database_path: Path, username: str, name: str) -> str:
    """Gibt einem Benutzer einen Anzeigenamen wie die Anmeldung mit dem AD-Konto; zurück kommt,
    wie eine Seite ihn zeigt (Filter ``person``)."""
    database = Database(database_path)
    with database.transaction() as conn:
        changed = conn.execute(
            "UPDATE users SET display_name = ? WHERE username = ?", (name, username)
        ).rowcount
    assert changed == 1, username
    names(database).forget()
    return f'<span title="{username}">{name}</span>'


def token_store(database_path: Path) -> apitokens.ApiTokenStore:
    """Die API-Tokens einer Test-Datenbank, mit der Schlüsseldatei neben ihr wie im Portal."""
    database = Database(database_path)
    database.migrate()
    # Dieselbe Schlüsseldatei wie das Portal (web/app.py): neben der Datenbank, oder wo
    # SECRET_KEY_FILE der Umgebung sie nennt. Ein Test, der die Kommandozeile mit --env-file
    # ruft, hinterlässt die Variable im Prozess.
    box = SecretBox(key_file_path(key_env(database_path)))
    return apitokens.ApiTokenStore(database, lambda: box)


def add_api_token(
    database_path: Path,
    value: str,
    *,
    client: str,
    kind: str = apitokens.KIND_READ_WRITE,
    apps: Iterable[str] | None = None,
    expires_at: datetime | None = None,
) -> apitokens.ApiToken:
    """Legt ein API-Token mit festem Testwert an; ohne ``apps`` gilt es für alle Anwendungen."""
    token, _ = token_store(database_path).create(
        client,
        kind,
        apps or (),
        expires_at,
        "test",
        value=value,
        all_apps=apps is None,
    )
    return token


def load_settings_api(env: dict[str, str]) -> Settings:
    """``load_settings`` für Tests der API (seit 4.0.0).

    Bis 3.x stand das Token in den Einstellungen (``API_TOKEN``, ``API_READ_TOKEN``); seit 4.0.0
    liegen Tokens je Client in der Datenbank. Die beiden Schlüssel im Test-Env legen hier je ein
    Token für alle Anwendungen an: ``API_TOKEN`` eines zum Lesen und Schreiben, ``API_READ_TOKEN``
    eines nur zum Lesen. Ohne die Schlüssel verhält sich die Funktion wie ``load_settings``.
    """
    rest = {k: v for k, v in env.items() if k not in ("API_TOKEN", "API_READ_TOKEN")}
    settings = load_settings(rest)
    wanted = (
        ("API_TOKEN", "test-voll", apitokens.KIND_READ_WRITE),
        ("API_READ_TOKEN", "test-lesen", apitokens.KIND_READ),
    )
    if any(key in env for key, _, _ in wanted):
        # Manche Tests laden die Einstellungen derselben Datenbank zweimal.
        known = {token.client for token in token_store(settings.database_path).all()}
        for key, client, kind in wanted:
            if key in env and client not in known:
                add_api_token(settings.database_path, env[key], client=client, kind=kind)
    return settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(base_env(tmp_path))


@pytest.fixture
def repository(settings: Settings) -> Repository:
    database = Database(settings.database_path)
    database.migrate()
    return Repository(database)


def make_client(settings: Settings) -> TestClient:
    app = create_app(settings, start_scheduler=False)
    return TestClient(app, base_url="https://portal.example.test")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with make_client(settings) as test_client:
        yield test_client


def system_suggestion_store(database: Database, enabled_apps: Iterable[str]) -> SuggestionStore:
    """Vorschlagslisten wie im Portal: Das Feld „Server / System“ schreibt in die Systeme."""
    return SuggestionStore(database, enabled_apps, system_field=SystemSuggestionField())


def register_servers(client: TestClient, value: str) -> None:
    """Legt die Server einer Liste „a, b“ an, wenn es sie noch nicht gibt.

    Seit 2.5.0 nimmt das Feld „Server / System“ am Zertifikat nur vorhandene Server; Tests, die
    das Feld nur nebenbei füllen, legen sie hiermit vorher an. Ungültige Namen bleiben weg,
    damit Tests der Namensregel ihre Fehlermeldung weiter sehen.
    """
    systems = getattr(client.app.state, "systems", None)
    if systems is None:
        return
    store = system_suggestion_store(systems.state.repository._db, ("systems",))
    for name in value.split(","):
        if name.strip():
            with contextlib.suppress(ValueError):
                store.add("system", [name])


def csrf_from(html: str) -> str:
    marker = 'name="csrf_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]


def login(client: TestClient, username: str = "admin", password: str = TEST_PASSWORD, **extra):
    page = client.get("/login")
    data = {"username": username, "password": password, "csrf_token": csrf_from(page.text)}
    data.update(extra)
    return client.post("/login", data=data, follow_redirects=False)


def background_done(client: TestClient, app_id: str, seconds: float = 10.0) -> None:
    """Wartet, bis der Hintergrundlauf einer Anwendung (``state.sync``) fertig ist.

    Seit 3.72.0 kehren „Jetzt prüfen“ und „Jetzt abrufen“ sofort zurück;
    die Sperre ist dann schon genommen, ``running`` also verlässlich."""
    import time

    sync = getattr(client.app.state, app_id).state.sync  # type: ignore[union-attr]
    deadline = time.monotonic() + seconds
    while sync.running:
        assert time.monotonic() < deadline, f"{app_id}: Hintergrundlauf endet nicht"
        time.sleep(0.01)


class HeldThreads:
    """Hält Hintergrund-Threads eines Moduls an: ``start()`` merkt den Auftrag nur vor.

    So steht ein Test sicher in dem Augenblick zwischen „Thread gestartet“ und „Thread läuft“,
    in dem ein zweiter Start bis 3.71.0 noch „gestartet“ melden konnte. ``run()`` holt die
    vorgemerkten Läufe im Test-Thread nach."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self.pending: list[_HeldThread] = []

    def hold(self, module: object) -> None:
        """Ersetzt ``threading`` in diesem Modul; alles außer ``Thread`` bleibt das Original."""
        self._monkeypatch.setattr(module, "threading", _HeldThreading(self))

    def run(self) -> None:
        while self.pending:
            self.pending.pop(0).work()


class _HeldThread:
    def __init__(self, owner: HeldThreads, target, args=(), kwargs=None, **_ignored) -> None:
        self._owner = owner
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self) -> None:
        self._owner.pending.append(self)

    def join(self, timeout: float | None = None) -> None:
        return None

    def work(self) -> None:
        self._target(*self._args, **self._kwargs)


class _HeldThreading:
    def __init__(self, owner: HeldThreads) -> None:
        self._owner = owner

    def Thread(self, *, target, **kwargs) -> _HeldThread:  # noqa: N802 - Name wie im Original
        return _HeldThread(self._owner, target, **kwargs)

    def __getattr__(self, name: str):
        return getattr(threading, name)


@pytest.fixture
def held_threads(monkeypatch: pytest.MonkeyPatch) -> HeldThreads:
    return HeldThreads(monkeypatch)


@pytest.fixture
def logged_in(client: TestClient) -> TestClient:
    assert login(client).status_code == 303
    return client


def settings_page_of(*keys: str) -> str:
    """Seite der Verwaltung, auf der diese Einstellungen stehen (seit 3.19.0 mehrere für das
    Portal); leer, wenn sie nicht alle auf einer Seite stehen."""
    from infraportal.runtime_settings import DEFINITIONS, tab_of

    tabs = {tab_of(d) for d in DEFINITIONS if d.key in keys and not d.hidden}
    return tabs.pop() if len(tabs) == 1 else ""


def hold_pat(client: TestClient) -> None:
    """Hinterlegt der angemeldeten Person ein eigenes Zugriffstoken (seit 4.2.0), so wie sie es
    unter „Konto“ tut: Ohne legt sie im Portal kein Ticket an."""
    # Absolute Adresse: Der Client der Zertifikate setzt sonst den Pfad der Anwendung davor.
    url = str(client.base_url.join("/account"))
    token = csrf_from(client.get(url).text)
    answer = client.post(
        f"{url}/devops", data={"csrf_token": token, "pat": OWN_PAT}, follow_redirects=False
    )
    assert "msg=devops_saved#" in answer.headers["location"]


def give_pat(settings: Settings, *usernames: str) -> None:
    """Hinterlegt Benutzern ein eigenes Zugriffstoken direkt im Speicher des Portals, ohne
    Anmeldung: für Fixtures mit mehreren Benutzern. Der Weg über „Konto“ ist ``hold_pat``."""
    database = Database(settings.database_path)
    assert settings.azure_devops is not None
    accounts = DevopsAccounts(
        database,
        lambda: SecretBox(key_file_path(key_env(settings.database_path))),
        settings.azure_devops.url,
        settings.display_timezone,
    )
    with database.connect() as conn:
        ids = {row["username"]: row["id"] for row in conn.execute("SELECT * FROM users")}
    for name in usernames:
        accounts.set(ids[name], OWN_PAT)


def use_own_pat(client: TestClient, shared: FakeWorkItems) -> FakeWorkItems:
    """Wie ``hold_pat``, aber mit einem eigenen, getrennten Zugang der Person; liefert ihn. Über
    ihn müssen ihre Tickets danach laufen, über ``shared`` keines."""
    own = FakeWorkItems()
    own.field_names = lambda: frozenset()
    own.current_account = lambda: OWN_ACCOUNT
    shared.with_pat = lambda pat: own
    hold_pat(client)
    return own
