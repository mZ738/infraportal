"""Seit 5.0.0: Das Wort für ein Team ist einstellbar (``team_term.py``, ``TEAM_TERM``).

Alle übrigen Tests laufen mit „Sachgebiet“ (``conftest.py``) und halten so den Bestand fest. Hier
steht, was für neue Installationen gilt, der Wechsel im Betrieb und die alten Adressen.
"""

from __future__ import annotations

import ast
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import infraportal
from infraportal import team_term
from infraportal.config import KNOWN_APPS, load_settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.monitoring.grafana import dashboard_files
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import SettingsStore, resolve_settings
from infraportal.team_term import TERM, TERMS, Titles, fill
from infraportal.web.old_addresses import _FIXED, new_address

from ..conftest import TEST_PASSWORD, add_api_token, base_env, csrf_from, login
from .test_routen_matrix import BASE, routes_of
from .test_suche import insert

PACKAGE = Path(infraportal.__file__).parent
WORD = re.compile(r"[Ss]achgebiet")
VISIBLE_WORD = re.compile(r"Sachgebiet")


@pytest.fixture
def new(monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Vorgabe des Programms statt der des Bestands."""
    monkeypatch.setattr(team_term, "DEFAULT_TERM", "team")


@pytest.fixture
def portal(new: None, tmp_path: Path) -> Iterator[tuple[PortalHost, TestClient]]:
    """Eine neue Installation, angemeldet als Admin."""
    env = base_env(tmp_path)
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url=BASE) as client:
        add_api_token(Path(env["DATABASE_PATH"]), "t" * 40, client="test")
        assert login(client).status_code == 303
        yield host, client


# --- Baustein -----------------------------------------------------------------------------------


def test_a_text_takes_the_word_when_it_is_read() -> None:
    titles = Titles({"team": "{TERM.one}", "name": "Name"})
    text = (
        "Die {TERM.many} und die Leitung des {TERM.genitive} in {TERM.dative}: {TERM.joint}-Regeln"
    )
    expected = {
        "team": "Die Teams und die Leitung des Teams in Teams: Team-Regeln",
        "sachgebiet": "Die Sachgebiete und die Leitung des Sachgebiets in Sachgebieten:"
        " Sachgebiet-Regeln",
        "referat": "Die Referate und die Leitung des Referats in Referaten: Referats-Regeln",
        "dezernat": "Die Dezernate und die Leitung des Dezernats in Dezernaten: Dezernats-Regeln",
    }
    assert expected.keys() == TERMS.keys()
    for term, sentence in expected.items():
        team_term.configure(term)
        assert fill(text) == sentence
        assert dict(titles) == {"team": TERMS[term].one, "name": "Name"}
        assert TERM.one == TERMS[term].one
    assert fill("{TERM.andere} {name}") == "{TERM.andere} {name}"


def test_only_the_offered_words_are_accepted(tmp_path: Path) -> None:
    assert load_settings({**base_env(tmp_path), "TEAM_TERM": "referat"}).team_term == "referat"
    with pytest.raises(ConfigError, match="TEAM_TERM"):
        load_settings({**base_env(tmp_path), "TEAM_TERM": "Gruppe"})


# --- Migration 140 ------------------------------------------------------------------------------


def migrated(tmp_path: Path, *, user: bool, **values: str) -> tuple[str | None, list[str]]:
    """Der Wert und die Protokolleinträge, nachdem Migration 140 auf Stand 139 gelaufen ist."""
    path = Path(base_env(tmp_path)["DATABASE_PATH"])
    database = Database(path)
    database.migrate()
    if user:
        Repository(database).create_user("erika", TEST_PASSWORD, ROLE_USER)
    SettingsStore(database).replace(values, "admin")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA user_version = 139")
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        notes = conn.execute(
            "SELECT target FROM audit_log WHERE actor = 'Update auf 5.0.0' ORDER BY id"
        ).fetchall()
    return SettingsStore(database).values().get("TEAM_TERM"), [note[0] for note in notes]


def test_an_existing_installation_keeps_its_word(new: None, tmp_path: Path) -> None:
    value, notes = migrated(tmp_path, user=True)
    assert value == "sachgebiet"
    assert notes == ["Bezeichnung für ein Team: Sachgebiet (wie bisher)"]
    settings, problem = resolve_settings(base_env(tmp_path))
    assert (settings.team_term, problem) == ("sachgebiet", None)


def test_without_users_nothing_is_entered(tmp_path: Path) -> None:
    assert migrated(tmp_path, user=False) == (None, [])


def test_a_value_already_set_stays(tmp_path: Path) -> None:
    assert migrated(tmp_path, user=True, TEAM_TERM="dezernat") == ("dezernat", [])


def test_a_new_installation_starts_with_team(portal) -> None:
    """Auch mit BOOTSTRAP_ADMIN: Der Benutzer entsteht erst nach den Migrationen."""
    host, client = portal
    database = Database(Path(host.env["DATABASE_PATH"]))
    assert Repository(database).count_users() == 1
    assert "TEAM_TERM" not in SettingsStore(database).values()
    assert "<h2>Teams</h2>" in client.get("/admin/teams").text


# --- Seiten -------------------------------------------------------------------------------------

KEPT = {
    "/info/changes": "Verlauf der Versionen: nennt die Dinge, wie sie damals hießen",
    "/certmanager/certificates.csv": "Kopf des CSV-Exports",
    "/firewall/export/rules.csv": "Kopf des CSV-Exports",
    "/licenses/licenses.csv": "Kopf des CSV-Exports",
    "/licenses/pools.csv": "Kopf des CSV-Exports",
    "/licenses/credentials.csv": "Kopf des CSV-Exports",
}
"""Adressen, deren Antwort „Sachgebiet“ enthalten darf, mit Grund."""


def test_no_page_of_a_new_installation_says_sachgebiet(portal) -> None:
    """Alle Seiten ohne Kennung in der Adresse. „sachgebiet“ klein ist ein technischer Name und
    steht nur in der Hilfe zur Einstellung selbst."""
    host, client = portal
    paths = {
        path
        for method, path, _ in routes_of(host._app)
        if method == "GET" and "{" not in path and "/static" not in path and path != "/logout"
    }
    paths |= {f"/admin/settings?app={tab}" for tab in ("sicherheit", "anbindungen", "betrieb")}
    paths |= {f"/admin/settings?app={app.id}" for app in KNOWN_APPS}
    assert len(paths) > 100
    found, seen = [], 0
    for path in sorted(paths):
        response = client.get(path)
        if response.status_code != 200:
            continue
        seen += 1
        if VISIBLE_WORD.search(response.text.replace('<option value="sachgebiet">Sachgebiet', "")):
            found.append(path)
        assert "TERM." not in response.text, path
    assert seen > 90
    assert set(found) == KEPT.keys()


def test_the_word_changes_at_once(portal) -> None:
    _, client = portal
    assert "Team fehlt" in client.get("/admin/team").text
    page = client.get("/admin/settings").text
    for term, forms in TERMS.items():
        saved = client.post(
            "/admin/settings",
            data={"csrf_token": csrf_from(page), "app": "", "TEAM_TERM": term},
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert f"{forms.one} fehlt" in client.get("/admin/team").text
        assert f"<h2>{forms.many}</h2>" in client.get("/admin/teams").text
        assert f"Aufgaben je {forms.one} planen" in client.get("/").text
        assert f"{forms.one} nach SID" in client.get("/admin/settings?app=sap").text
        assert f'"description":"{forms.one}"' in client.get("/api/openapi.json").text
        assert f'"team": "{forms.one}"' in dashboard_files()["portal-zertifikate.json"]
    wrong = client.post(
        "/admin/settings", data={"csrf_token": csrf_from(page), "app": "", "TEAM_TERM": "Gruppe"}
    )
    assert wrong.status_code == 400
    assert "Dezernat fehlt" in client.get("/admin/team").text


# --- Adressen -----------------------------------------------------------------------------------


def test_every_old_address_leads_to_an_existing_page(portal) -> None:
    host, _ = portal
    paths = {re.sub(r"\{[^}]+\}", "7", path) for _, path, _ in routes_of(host._app)}
    numbered = ("/adwatch/gruppen/7/sachgebiet", "/monitoring/push/7/sachgebiet")
    for old in (*_FIXED, *numbered):
        assert new_address(old) in paths, old
    assert not [path for path in paths if WORD.search(path)]
    for other in ("/admin/sachgebiete/x", "/adwatch/gruppen/x/sachgebiet", "//x/sachgebiet", "/"):
        assert new_address(other) is None


def test_old_addresses_keep_method_query_and_form(portal) -> None:
    host, client = portal
    moved = client.get("/admin/sachgebiet?section=licenses&msg=a%26b", follow_redirects=False)
    assert moved.status_code == 308
    assert moved.headers["location"] == "/admin/team?section=licenses&msg=a%26b"
    repository = Repository(Database(Path(host.env["DATABASE_PATH"])))
    repository.create_user("erika", TEST_PASSWORD, ROLE_USER)
    repository.set_teams("erika", ("Basis",))
    # Ein Formular, das beim Update offen war.
    page = client.get("/admin/sachgebiete").text
    form = {"csrf_token": csrf_from(page), "team:0": "Basis", "restricted:0": "1"}
    old = client.post("/admin/sachgebiete", data=form, follow_redirects=False)
    assert (old.status_code, old.headers["location"]) == (308, "/admin/teams")
    assert client.post("/admin/sachgebiete", data=form).status_code == 200
    assert client.post("/admin/sachgebiete", data={"csrf_token": "falsch"}).status_code == 403


def test_an_old_address_does_not_replace_the_login(portal) -> None:
    host, _ = portal
    stranger = TestClient(host, base_url=BASE)
    answer = stranger.get("/admin/sachgebiet")
    assert answer.url.path == "/login"


def test_the_old_query_name_still_filters(portal) -> None:
    host, client = portal
    with Database(Path(host.env["DATABASE_PATH"])).transaction() as conn:
        system = insert(conn, "systems", name="web01", fqdn="web01.example.com")
        dates = {"created_at": "2026-01-01T08:00:00Z", "updated_at": "2026-01-01T08:00:00Z"}
        insert(conn, "servers", name="web01.example.com", team="Basis", system_id=system, **dates)
    for name in ("team", "sachgebiet"):
        summary = client.get(f"/reports/zusammenfassung?{name}=Basis")
        assert "Team Basis · " in summary.text, name
        users = client.get(f"/admin/users?ohne={name}").text
        assert '<option value="team" selected>ohne Team</option>' in users
        matrix = client.get(f"/firewall/matrix?by={name}")
        assert 'value="team" checked' in matrix.text
    # Der neue Name geht vor, auch leer (Auswahl „alle“).
    both = client.get("/reports/zusammenfassung?team=&sachgebiet=Basis").text
    assert "Team Basis." not in both


# --- Regel: kein festes Wort --------------------------------------------------------------------

FIXED_WORD = {
    "certificates/web/certificates.py": "Kopf des CSV-Exports",
    "firewall/export.py": "Kopf des CSV-Exports",
    "licenses/forms.py": "Kopf der CSV-Exporte",
    "firewall/matrix.py": "Kennung in Links bis 4.x",
    "monitoring/metrics.py": "Erklärung einer Metrik in der Ausgabe für Prometheus",
    "team_term.py": "die Wörter selbst",
    "teamscope.py": "Text eines Triggers in der Datenbank, den db.py wiedererkennt",
}
"""Dateien, in denen „Sachgebiet“ in einer Zeichenkette fest stehen darf, mit Grund."""


def _strings(tree: ast.AST) -> Iterator[ast.Constant]:
    """Zeichenketten des Codes ohne Docstrings."""
    docs = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node


def test_no_fixed_word_in_the_code() -> None:
    found = {}
    for path in PACKAGE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        lines = [s.lineno for s in _strings(tree) if VISIBLE_WORD.search(str(s.value))]
        if lines:
            found[path.relative_to(PACKAGE).as_posix()] = lines
    assert {name: lines for name, lines in found.items() if name not in FIXED_WORD} == {}
    assert found.keys() == FIXED_WORD.keys(), "Ausnahme entfällt"


def test_no_fixed_word_in_templates_and_scripts() -> None:
    comments = {
        "*.html": re.compile(r"\{#.*?#\}", re.S),
        "*.js": re.compile(r"/\*.*?\*/|//[^\n]*", re.S),
        "*.json": re.compile(r"(?!)"),
        "*.txt": re.compile(r"\{sachgebiet\}"),
    }
    found = [
        path.relative_to(PACKAGE).as_posix()
        for pattern, comment in comments.items()
        for path in PACKAGE.rglob(pattern)
        if WORD.search(
            comment.sub("", path.read_text(encoding="utf-8")).replace('<span id="sachgebiet">', "")
        )
    ]
    # Die Dashboards fragen nach dem Label „sachgebiet“ der Metriken.
    assert [name for name in found if not name.startswith("monitoring/dashboards/")] == []
