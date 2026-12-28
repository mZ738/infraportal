"""Git: Code-Editor mit Sprache und Syntaxprüfung (seit 3.64.0)."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.git import syntax

from .test_seiten import World, as_user, create, upload, world  # noqa: F401 (Fixture)

ROOT = Path(__file__).parent.parent.parent
STATIC = ROOT / "src" / "infraportal" / "git" / "static"


def problems(name: str, text: str) -> list[tuple[int, int]]:
    result = syntax.check(name, text)
    assert result is not None
    assert result.available, result.note
    return [(p.line, p.column) for p in result.problems]


# --- Sprache ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("a.yml", "yaml"), ("ordner/B.YAML", "yaml"), ("x.ps1", "powershell"),
        ("Tool.psm1", "powershell"), ("web.config", "xml"), ("a.json", "json"),
        ("pyproject.toml", "toml"), ("a.ini", "ini"), ("run.sh", "shell"),
        ("README.md", "markdown"), ("abfrage.sql", "sql"), ("start.cmd", "batch"),
        ("start.bat", "batch"),
    ],
)  # fmt: skip
def test_sprache_nach_endung(name: str, key: str) -> None:
    found = syntax.language_for(name)
    assert found is not None
    assert found.key == key


@pytest.mark.parametrize("name", ["Makefile", "a.txt", ".gitignore", "a.", "ordner.yml/datei"])
def test_ohne_sprache(name: str) -> None:
    assert syntax.language_for(name) is None
    assert syntax.check(name, "{{{") is None


def test_nur_farben_wird_nicht_geprueft() -> None:
    for name in ("a.md", "a.sql", "a.cmd"):
        assert syntax.check(name, "{{{ ((( '") is None


def test_zuordnung_fuer_den_editor() -> None:
    data = json.loads(syntax.editor_languages())
    assert data["extensions"]["ps1"] == "powershell"
    assert data["languages"]["yaml"] == {"label": "YAML", "checks": True}
    assert data["languages"]["markdown"]["checks"] is False
    # Jede Sprache des Servers hat im Editor eine Darstellung.
    script = (STATIC / "code-editor.js").read_text(encoding="utf-8")
    modes = re.search(r"const MODES = \{(.*?)\};", script, re.S)
    assert modes
    keys = {part.split(":")[0].strip() for part in modes.group(1).split(",") if part.strip()}
    assert keys == set(data["languages"])


# --- Prüfungen ohne fremdes Programm ----------------------------------------------------------


def test_yaml() -> None:
    assert problems("a.yml", "a: 1\nb: [1, 2\nc: 3\n") == [(3, 2)]
    # Eigene Tags (GitLab, CloudFormation) und Anker sind kein Fehler.
    assert problems("a.yml", "a: !reference [x, y]\nb: &x 1\nc: *x\n---\nd: 2\n") == []
    assert problems("a.yml", "a: 1\r\n  b: 2\r\n")[0][0] == 2


def test_json() -> None:
    assert problems("a.json", '{"a": 1,\n "b": }') == [(2, 7)]
    assert problems("a.json", '{"a": [1, 2]}') == []


def test_xml() -> None:
    assert problems("a.xml", "<a>\n  <b></a>\n") == [(2, 8)]
    assert problems("a.config", '<?xml version="1.0" encoding="utf-16"?>\n<a>ä</a>') == []


def test_xml_wertet_keine_entities_aus() -> None:
    bomb = (
        '<?xml version="1.0"?>\n<!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>\n'
        "<l>&b;</l>"
    )
    result = syntax.check("a.xml", bomb)
    assert result is not None
    assert result.problems[0].line == 2
    assert "Entity" in result.problems[0].message
    external = (
        '<?xml version="1.0"?>\n<!DOCTYPE l [<!ENTITY x SYSTEM "file:///etc/passwd">]>\n<l>&x;</l>'
    )
    assert syntax.check("a.xml", external).problems  # type: ignore[union-attr]


def test_toml_und_ini() -> None:
    assert problems("a.toml", "a = 1\nb = \n") == [(2, 5)]
    assert problems("a.toml", "[s]\na = 'x'\n") == []
    assert problems("a.ini", "x=1\n[s]\na=1\n") == [(1, 1)]
    assert problems("a.ini", "[s]\na=1\na=2\n") == [(3, 1)]
    # Groß/klein zählt, Schalter ohne Wert und Kommentare sind erlaubt.
    assert problems("a.ini", "; Kommentar\n[s]\nKey=1\nkey=2\nflag\n") == []


def test_tiefe_schachtelung_endet_mit_meldung() -> None:
    for name in ("a.json", "a.yml", "a.toml"):
        text = "a = " + "[" * 50000 if name == "a.toml" else "[" * 50000
        result = syntax.check(name, text)
        assert result is not None
        assert result.problems, name


def test_hoechstens_fuenfzig_fehler() -> None:
    text = "".join(f"[s{i % 3}]\n" for i in range(200))
    result = syntax.check("a.ini", text)
    assert result is not None
    assert len(result.problems) <= syntax.MAX_PROBLEMS


# --- PowerShell und Shell ---------------------------------------------------------------------


@pytest.mark.skipif(syntax.powershell_program() is None, reason="kein PowerShell vorhanden")
def test_powershell_parser(tmp_path: Path) -> None:
    assert problems("a.ps1", "function f {\n  if ($x -eq 1) {\n    'ä'\n}\n")[0][0] == 1
    assert problems("a.ps1", "param([string]$Name)\r\nGet-Service -Name $Name\r\n") == []
    # Geparst, nicht ausgeführt: Der Befehl würde sonst eine Datei anlegen.
    marker = tmp_path / "ausgefuehrt.txt"
    assert problems("a.ps1", f"Set-Content -Path '{marker}' -Value x\n") == []
    assert not marker.exists()


def test_ohne_powershell_nicht_verfuegbar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(syntax, "powershell_program", lambda: None)
    result = syntax.check("a.ps1", "function {")
    assert result is not None
    assert not result.available
    assert result.problems == []


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="nur mit bash")
def test_shell_mit_bash() -> None:
    assert problems("a.sh", "if true; then\n  echo x\n")
    assert problems("a.sh", "echo ok\n") == []


@pytest.mark.skipif(os.name != "nt", reason="nur unter Windows")
def test_shell_unter_windows_nicht_verfuegbar() -> None:
    result = syntax.check("a.sh", "if true; then\n")
    assert result is not None
    assert not result.available
    assert "Docker" in result.note


# --- Seiten -----------------------------------------------------------------------------------


def test_speichern_mit_fehler_fragt_nach(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"ci.yml": b"a: 1\n"})
    repo_id = w.repo_id("skripte")
    form = client.get("/git/r/skripte/edit/ci.yml").text
    assert "code-editor.js" in form
    assert "YAML · mit Syntaxprüfung" in form
    assert 'data-check="/git/r/skripte/check"' in form
    data = {
        "csrf_token": token,
        "content": "a: 1\nb: [1, 2\nc: 3\n",
        "comment": "Kaputt",
        "expected": w.head("skripte"),
    }
    answer = client.post("/git/r/skripte/edit/ci.yml", data=data)
    assert answer.status_code == 409
    assert "1 Syntaxfehler" in answer.text
    assert "Zeile 3, Spalte 2" in answer.text
    assert 'name="force" value="1"' in answer.text
    assert "b: [1, 2" in answer.text
    assert w.store.read(repo_id, ("ci.yml",)).data == b"a: 1\n"
    done = client.post(
        "/git/r/skripte/edit/ci.yml", data={**data, "force": "1"}, follow_redirects=False
    )
    assert done.headers["location"] == "/git/r/skripte/blob/ci.yml?msg=edited"
    assert w.store.read(repo_id, ("ci.yml",)).data == b"a: 1\nb: [1, 2\nc: 3\n"


def test_fehlerfrei_speichert_ohne_nachfrage(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.json": b"{}"})
    data = {
        "csrf_token": token,
        "content": '{"a": 1}',
        "comment": "Gut",
        "expected": w.head("skripte"),
    }
    done = client.post("/git/r/skripte/edit/a.json", data=data, follow_redirects=False)
    assert done.status_code == 303


def test_neue_datei_mit_fehler(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    data = {
        "csrf_token": token,
        "folder": "",
        "filename": "conf/a.json",
        "content": '{"a": }',
        "comment": "Neu",
        "expected": w.head("skripte"),
    }
    answer = client.post("/git/r/skripte/new", data=data)
    assert answer.status_code == 409
    assert "Trotzdem anlegen" in answer.text
    assert 'value="conf/a.json"' in answer.text
    done = client.post("/git/r/skripte/new", data={**data, "force": "1"}, follow_redirects=False)
    assert done.headers["location"].endswith("conf/a.json?msg=created-file")


def test_pruefen_fuer_den_editor(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    before = w.head("skripte")
    check = {"csrf_token": token, "content": "<a><b></a>", "filename": "x/web.config"}
    answer = client.post("/git/r/skripte/check", data=check)
    assert answer.status_code == 200
    assert answer.json() == {
        "language": "xml",
        "label": "XML",
        "available": True,
        "note": "",
        "problems": [{"line": 1, "column": 9, "message": "mismatched tag"}],
        "secrets": [],
    }
    plain = client.post("/git/r/skripte/check", data={**check, "filename": "a.md"}).json()
    assert plain == {"available": False, "note": "", "problems": [], "secrets": []}
    assert w.head("skripte") == before
    assert client.post("/git/r/skripte/check", data={**check, "csrf_token": "x"}).status_code == 403
    token = as_user(client, "bert")
    answer = client.post("/git/r/skripte/check", data={**check, "csrf_token": token})
    assert answer.status_code == 403


def test_pwsh_gets_a_writable_home_on_linux() -> None:
    """3.64.1: Im Docker-Image ist HOME /nonexistent auf schreibgeschütztem Dateisystem; pwsh
    brach dort beim Start ab (IOException: Read-only file system)."""
    import os
    import tempfile
    from pathlib import Path

    from infraportal.git import syntax

    env = syntax._environment(posix=True)
    home = Path(env["HOME"])
    assert home.is_dir()
    assert home.parent == Path(tempfile.gettempdir())
    probe = home / ".cache" / "powershell"
    probe.mkdir(parents=True, exist_ok=True)
    assert probe.is_dir()
    assert syntax._environment(posix=True)["HOME"] == env["HOME"]
    assert env["DOTNET_SYSTEM_GLOBALIZATION_INVARIANT"] == "1"
    assert syntax._environment(posix=False).get("HOME") == os.environ.get("HOME")
