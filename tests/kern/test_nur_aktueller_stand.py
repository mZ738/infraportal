"""Oberfläche, API und Einstellungen beschreiben nur den aktuellen Funktionsumfang.

Seit oder bis zu welcher Version etwas gilt, steht allein in den Release-Notizen. Kommentare und
Docstrings im Code zählen nicht, außer sie erscheinen in der API-Beschreibung.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path

from ..conftest import base_env, login, make_client

SRC = Path(__file__).resolve().parents[2] / "src" / "infraportal"
HINT = re.compile(
    r"\b(?:seit|ab|bis|vor|since)\s+(?:version\s+|portal\s+)?v?\d+\.(?:\d{1,2}(?:\.\d+)?|x)(?!\d)"
    r"|\bneu in (?:version )?\d",
    re.IGNORECASE,
)


def _texts(path: Path) -> Iterator[tuple[int, str]]:
    """Zeichenketten einer Python-Datei ohne Docstrings; f-Strings stückweise."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bare = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in bare:
            yield node.lineno, node.value


def test_the_pattern_finds_hints_and_nothing_else() -> None:
    for text in ("(seit 3.42.0)", "Seit Version 1.33", "ab Portal 2.11.0", "bis 3.x", "neu in 6"):
        assert HINT.search(text), text
    for text in ("bis 27.000 Dateien", "ab 5 Zeichen", "bis 9; 0 = aus", "vor 14 Tagen"):
        assert not HINT.search(text), text


def test_templates_name_no_version() -> None:
    found = []
    for path in sorted(SRC.rglob("templates/*.html")):
        text = path.read_text(encoding="utf-8")
        shown = re.sub(r"\{#.*?#\}|<!--.*?-->", "", text, flags=re.DOTALL)
        found += [f"{path.relative_to(SRC)}: {hit[0]}" for hit in HINT.finditer(shown)]
    assert found == []


def test_texts_in_the_code_name_no_version() -> None:
    found = [
        f"{path.relative_to(SRC)}:{line}: {hit[0]}"
        for path in sorted(SRC.rglob("*.py"))
        for line, text in _texts(path)
        for hit in HINT.finditer(text)
    ]
    assert found == []


def test_dashboards_name_no_version() -> None:
    for path in sorted((SRC / "monitoring" / "dashboards").glob("*.json")):
        assert HINT.findall(path.read_text(encoding="utf-8")) == [], path.name


def test_the_api_description_names_no_version(tmp_path: Path) -> None:
    from infraportal.config import load_settings

    with make_client(load_settings(base_env(tmp_path))) as client:
        assert login(client).status_code == 303
        schema = client.get("/api/openapi.json").json()
    texts: list[str] = []

    def collect(node: object) -> None:
        if isinstance(node, dict):
            texts.extend(
                value
                for key, value in node.items()
                if key in ("description", "summary", "title") and isinstance(value, str)
            )
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(json.loads(json.dumps(schema)))
    assert len(texts) > 100
    assert [text for text in texts if HINT.search(text)] == []


def test_the_documentation_names_no_version() -> None:
    """Fremde Produkte dürfen eine Version tragen („OpenSSH ab 7.2“); gesucht ist „seit 3.42.0“."""
    root = SRC.parents[1]
    hint = re.compile(r"\bseit (?:version |portal )?\d{1,2}\.\d{1,2}\.\d{1,3}(?!\d)", re.IGNORECASE)
    paths = [*root.glob("*.md"), *root.glob("docs/**/*.md"), *root.glob("deploy/**/*.md")]
    paths = [path for path in paths if "archiv" not in path.parts]
    assert len(paths) > 40
    found = [
        f"{path.relative_to(root)}: {hit[0]}"
        for path in sorted(paths)
        for hit in hint.finditer(path.read_text(encoding="utf-8"))
    ]
    assert found == []
