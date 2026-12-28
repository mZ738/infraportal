"""Keine ``async def`` der Oberfläche arbeitet direkt mit der Datenbank.

Im Event-Loop hält jede blockierende Zeile alle anderen Anfragen an. Bis 3.70.x lasen und
schrieben viele Formular-Routen die Datenbank nach dem Lesen des Formulars noch im Loop; seit
3.71.0 geben sie den Rest an ``run_in_threadpool`` ab. Dieser Test hält das fest.

Die Prüfung ist eine Heuristik über den Syntaxbaum der Module unter ``web/`` und
``<app>/web/``. Als Datenbankarbeit gilt ein direkter Aufruf (nicht in einer eigenen Funktion
oder einem Lambda, die woanders laufen)

- einer Methode ``transaction``, ``connect`` oder ``execute``,
- einer Methode an einem Namen, der auf ``repo``, ``repository``, ``store``, ``database``,
  ``db``, ``jobs``, ``audit`` oder ``conn`` endet (auch ``ctx.repository.x``),
- einer Funktion derselben Datei, die selbst so arbeitet (auch über ``ctx.<name>``).

Was die Heuristik nicht sieht (etwa ein Dienst mit anderem Namen), fangen die Laufzeittests in
``test_routen_threadpool*.py`` und ``tests/licenses/test_threadpool.py`` für ihre Routen ab.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "infraportal"

_RECEIVER = re.compile(r"(repo|repository|store|database|db|jobs|audit|conn)$", re.IGNORECASE)
_METHODS = {"transaction", "connect", "execute"}

# Bekannte Ausnahmen (Datei, Funktion, Aufruf) mit Grund.
ALLOWED = {
    # ``suggestion_store.get_field`` liest nur die Felddefinition aus dem Speicher.
    ("web/suggestions.py", "suggestion_add", "suggestion_field"),
    ("web/suggestions.py", "suggestion_delete", "suggestion_field"),
    ("web/suggestions.py", "suggestion_rename", "suggestion_field"),
}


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


def _receiver(func: ast.Attribute) -> str:
    value = func.value
    if isinstance(value, ast.Attribute):
        return value.attr
    return value.id if isinstance(value, ast.Name) else ""


def _uses_database(call: ast.Call, local: set[str]) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in local
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr in _METHODS:
        return True
    receiver = _receiver(func)
    return bool(_RECEIVER.search(receiver)) or (receiver == "ctx" and func.attr in local)


def loop_database(path: Path) -> list[tuple[str, int, str]]:
    """Je Fund: async-Funktion, Zeile und Aufruf, der im Event-Loop die Datenbank benutzt."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    local: set[str] = set()
    grown = True
    while grown:
        grown = False
        for function in functions:
            if function.name not in local and any(
                _uses_database(call, local) for call in _direct_calls(function)
            ):
                local.add(function.name)
                grown = True
    return sorted(
        (node.name, call.lineno, ast.unparse(call.func))
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        for call in _direct_calls(node)
        if _uses_database(call, local)
    )


def test_keine_async_route_arbeitet_im_loop_mit_der_datenbank() -> None:
    modules = sorted({*SRC.glob("web/*.py"), *SRC.glob("*/web/*.py")})
    assert len(modules) > 100
    found = [
        f"{name}:{line} {function}: {call}(...)"
        for path in modules
        for name in [path.relative_to(SRC).as_posix()]
        for function, line, call in loop_database(path)
        if (name, function, call) not in ALLOWED
    ]
    assert not found, (
        "Datenbank im Event-Loop; stattdessen den Rest in def handle() und "
        "await run_in_threadpool(handle):\n" + "\n".join(found)
    )


def test_ausnahmen_haben_noch_einen_treffer() -> None:
    """Eine abgebaute Ausnahme fällt aus der Liste."""
    hits = {
        (path.relative_to(SRC).as_posix(), function, call)
        for path in [*SRC.glob("web/*.py"), *SRC.glob("*/web/*.py")]
        for function, _, call in loop_database(path)
    }
    assert hits >= ALLOWED, ALLOWED - hits


def test_die_pruefung_erkennt_die_bauarten(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "def create_router(ctx, repository, database):\n"
        "    def load(item_id):\n"
        "        return repository.get(item_id)\n"
        "    def label(item):\n"
        "        return item.name\n"
        "    async def direct(request):\n"
        "        repository.delete(1)\n"
        "    async def nested(request):\n"
        "        ctx.repository.save(1)\n"
        "    async def helper(request):\n"
        "        load(1)\n"
        "    async def via_ctx(request):\n"
        "        ctx.load(1)\n"
        "    async def raw(request):\n"
        "        with database.transaction() as conn:\n"
        "            conn.execute('SELECT 1')\n"
        "    async def fine(request):\n"
        "        form = await request.form()\n"
        "        label(form)\n"
        "        await run_in_threadpool(repository.delete, 1)\n"
        "        await run_in_threadpool(lambda: load(1))\n"
        "        def handle():\n"
        "            repository.save(1)\n"
        "        return await run_in_threadpool(handle)\n",
        encoding="utf-8",
    )
    assert [(function, call) for function, _, call in loop_database(sample)] == [
        ("direct", "repository.delete"),
        ("helper", "load"),
        ("nested", "ctx.repository.save"),
        ("raw", "database.transaction"),
        ("raw", "conn.execute"),
        ("via_ctx", "ctx.load"),
    ]
