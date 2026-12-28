"""Das Änderungsprotokoll wird nie im Event-Loop geschrieben.

Ein Eintrag ist eine Schreibtransaktion mit Hash-Kette und gelegentlichem Aufräumen. Steht der
Aufruf direkt in einer ``async def``, warten solange alle anderen Anfragen.
"""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.audit import AuditLog
from infraportal.host import PortalHost

from ..conftest import add_api_token, base_env, csrf_from, login

SRC = Path(__file__).resolve().parents[2] / "src" / "infraportal"
TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}

# Bekannte Ausnahmen (Datei, Funktion):
# - bulkedit.run: Sammelbearbeitung (eigener Umbau).
# - lifespan: läuft einmal beim Start, bevor das Portal Anfragen annimmt.
ALLOWED = {("web/lifespan.py", "lifespan")}


def _direct_calls(function: ast.AST) -> list[ast.Call]:
    """Aufrufe im Rumpf, ohne die in eigenen Funktionen und Lambdas (die laufen woanders)."""
    found: list[ast.Call] = []
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            found.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return found


def _writes(call: ast.Call, writers: set[str]) -> bool:
    """``note(...)``, ``x.note(...)``, ``audit.record(...)``, ``recorded(...)`` (seit 3.71.0,
    ``ui.kit.recorded``: schreibt in der Transaktion der Aktion oder danach über ``note``) oder
    eine Funktion der Datei, die selbst so schreibt (z. B. ein lokales ``log``)."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in writers
    if isinstance(func, ast.Attribute):
        if func.attr in ("note", "recorded"):
            return True
        return func.attr == "record" and "audit" in ast.unparse(func.value).lower()
    return False


def _bound_to_note(node: ast.AST) -> set[str]:
    """Namen, die an ``….note`` gebunden werden, z. B. ``log = ctx.note`` oder
    ``render, log = ctx.render, ctx.note`` in einem Modul der Oberfläche mit Kontext."""
    if not isinstance(node, ast.Assign):
        return set()
    found: set[str] = set()
    for target in node.targets:
        pairs = (
            zip(target.elts, node.value.elts, strict=False)
            if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
            else [(target, node.value)]
        )
        for name, value in pairs:
            if (
                isinstance(name, ast.Name)
                and isinstance(value, ast.Attribute)
                and value.attr == "note"
            ):
                found.add(name.id)
    return found


def loop_writes(path: Path) -> list[tuple[str, int, str]]:
    """Je Fund: async-Funktion, Zeile und Aufruf, der das Protokoll im Event-Loop schreibt."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    writers = {"note", "recorded"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("audit"):
            writers |= {alias.asname or alias.name for alias in node.names if alias.name == "note"}
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("kit"):
            writers |= {
                alias.asname or alias.name for alias in node.names if alias.name == "recorded"
            }
        writers |= _bound_to_note(node)
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    grown = True
    while grown:
        grown = False
        for function in functions:
            if function.name not in writers and any(
                _writes(call, writers) for call in _direct_calls(function)
            ):
                writers.add(function.name)
                grown = True
    return sorted(
        (node.name, call.lineno, ast.unparse(call.func))
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        for call in _direct_calls(node)
        if _writes(call, writers)
    )


def test_keine_async_funktion_schreibt_das_protokoll_im_loop() -> None:
    found = [
        f"{path.relative_to(SRC).as_posix()}:{line} {function}: {call}(...)"
        for path in sorted(SRC.rglob("*.py"))
        for function, line, call in loop_writes(path)
        if (path.relative_to(SRC).as_posix(), function) not in ALLOWED
    ]
    assert not found, (
        "Protokoll im Event-Loop; stattdessen await run_in_threadpool(...):\n" + "\n".join(found)
    )


def test_die_pruefung_erkennt_die_bauarten(tmp_path: Path) -> None:
    """Die Bauarten des Befunds werden gefunden; im Threadpool gilt keine als Fund."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        "from ..audit import note as audit_note\n"
        "def create(ctx, audit, note):\n"
        "    def log(request):\n"
        "        audit_note(request, audit, 'x', 'y')\n"
        "    async def closure(request):\n"
        "        note(request)\n"
        "    async def context(request):\n"
        "        ctx.note(request)\n"
        "    async def direct(request):\n"
        "        audit_note(request, audit, 'x', 'y')\n"
        "    async def local(request):\n"
        "        log(request)\n"
        "    async def raw(request):\n"
        "        ctx.audit.record('x', '', 'y')\n"
        "    async def in_transaction(request):\n"
        "        with recorded(note, request, None, 'x'):\n"
        "            pass\n"
        "    async def owner(request):\n"
        "        with pages.recorded(request, None, None, 'x', 'y'):\n"
        "            pass\n"
        "    async def fine(request):\n"
        "        await run_in_threadpool(note, request)\n"
        "        await run_in_threadpool(lambda: log(request))\n"
        "        def handle():\n"
        "            ctx.note(request)\n"
        "            with recorded(note, request, None, 'x'):\n"
        "                pass\n"
        "        await run_in_threadpool(handle)\n"
        "        ctx.record('kein Protokoll')\n"
        "def create_router(ctx):\n"
        "    render, log_bound = ctx.render, ctx.note\n"
        "    async def bound(request):\n"
        "        render(request)\n"
        "        log_bound(request)\n",
        encoding="utf-8",
    )
    assert [(function, call) for function, _, call in loop_writes(sample)] == [
        ("bound", "log_bound"),
        ("closure", "note"),
        ("context", "ctx.note"),
        ("direct", "audit_note"),
        ("in_transaction", "recorded"),
        ("local", "log"),
        ("owner", "pages.recorded"),
        ("raw", "ctx.audit.record"),
    ]


# --- Zur Laufzeit: stellvertretend je Bauart eine Route ----------------------------------------


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    env = base_env(tmp_path)
    add_api_token(Path(env["DATABASE_PATH"]), TOKEN, client="test-voll")
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as test_client:
        yield test_client


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Je geschriebenem Eintrag die Aktion und ob der Thread des Event-Loops ihn schrieb."""
    entries: list[tuple[str, bool]] = []
    original = AuditLog.record

    def record(self: AuditLog, actor: str, ip: str, action: str, **more: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            in_loop = False  # im Threadpool läuft kein Loop
        else:
            in_loop = True
        entries.append((action, in_loop))
        original(self, actor, ip, action, **more)

    monkeypatch.setattr(AuditLog, "record", record)
    return entries


def _token(client: TestClient) -> str:
    assert login(client).status_code == 303
    return csrf_from(client.get("/account").text)


def _license(client: TestClient) -> str:
    """Lokales ``note`` der Anwendung."""
    data = {"csrf_token": _token(client), "product": "Editor Pro", "team": "Betrieb"}
    data |= {"kind": "subscription", "purchased": "10", "used": "4"}
    answer = client.post("/licenses/licenses/new", data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text
    return "/licenses/licenses/new"


def _license_report(client: TestClient) -> str:
    """``audit_note`` direkt in der Route."""
    entry = {"key": "M1", "name": "Mandant 1", "purchased": 50, "used": 20}
    body = {"source": "Beispielprogramm", "entries": [entry]}
    answer = client.post("/api/v1/licenses/report", json=body, headers=AUTH)
    assert answer.status_code == 200, answer.text
    return "/api/v1/licenses/report"


def _push_team(client: TestClient) -> str:
    """``note`` als Parameter eines Routen-Moduls."""
    body = {"collector": "verwaltung01.firma.example"}
    body |= {"checks": [{"name": "Lauf Mandant 1", "status": "ok"}]}
    assert client.post("/api/v1/monitoring/checks", json=body, headers=AUTH).status_code == 200
    token = _token(client)
    answer = client.post(
        "/monitoring/push/1/team",
        data={"csrf_token": token, "team": "Betrieb"},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    return "/monitoring/push/1/team"


def _certificate_monitoring(client: TestClient) -> str:
    """``ctx.note`` eines Routen-Pakets."""
    token = _token(client)
    answer = client.post(
        "/certmanager/monitoring/run", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303, answer.text
    return "/certmanager/monitoring/run"


def _apps(client: TestClient) -> str:
    """``audit.record`` direkt, mehrere Einträge je Anfrage."""
    data = {"csrf_token": _token(client), "enabled": ["firewall"]}
    assert client.post("/admin/apps", data=data, follow_redirects=False).status_code == 303
    return "/admin/apps"


def _weekly(client: TestClient) -> str:
    """``ctx.audit.record`` direkt."""
    answer = client.post(
        "/admin/notifications/weekly/send",
        data={"csrf_token": _token(client)},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    return "/admin/notifications/weekly/send"


@pytest.mark.parametrize(
    ("act", "action"),
    [
        (_license, "Lizenz anlegen"),
        (_license_report, "Lizenzen melden"),
        (_push_team, "Gemeldete Prüfung: Sachgebiet setzen"),
        (_certificate_monitoring, "Überwachung jetzt prüfen"),
        (_apps, "Anwendungen ein-/ausschalten"),
        (_weekly, "Benachrichtigung: Wochenübersicht jetzt senden"),
    ],
)
def test_routen_schreiben_das_protokoll_im_threadpool(
    client: TestClient,
    written: list[tuple[str, bool]],
    act: Callable[[TestClient], str],
    action: str,
) -> None:
    path = act(client)
    assert [in_loop for name, in_loop in written if name == action] == [False]
    # Der fachliche Eintrag ersetzt weiter den allgemeinen „METHODE Pfad“ der zentralen Prüfung.
    assert f"POST {path}" not in [name for name, _ in written]
