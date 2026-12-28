"""Seit 3.52.0 (Prototyp, Stufe A): Dokumentation als Ordnerbaum auf einer Freigabe.

Der oberste Ordner ist das Sachgebiet; Versionen liegen je oberstem Ordner unter ``_Versionen``.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.docs import markdown
from infraportal.docs.store import (
    EXTERNAL,
    VERSIONS_DIR,
    ConflictError,
    NotFoundError,
    Store,
    StoreError,
    check_name,
    clean,
    diff,
)
from infraportal.env import ConfigError
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.tasklinks import Ref, Resolved
from infraportal.tasks.models import TaskInput
from infraportal.tasks.repository import TaskRepository

from ..conftest import TEST_PASSWORD, base_env, csrf_from, login, make_client

OTHER = "Ein-anderes-Passwort-2026!"
PLAN = "# Wiederanlauf\n\nReihenfolge nach einem Stromausfall.\n\n1. USV prüfen\n2. Speicher\n"


@dataclass(frozen=True)
class World:
    root: Path
    store: Store
    database: Database


def as_user(client: TestClient, name: str) -> str:
    client.cookies.clear()
    answer = login(client, name, TEST_PASSWORD if name == "admin" else OTHER)
    assert answer.status_code == 303, name
    return csrf_from(client.get("/account").text)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    """anna: Benutzer in Betrieb und Netz; bert: Nur-Lesen, auf Betrieb eingeschränkt;
    carla: Benutzer, auf Netz eingeschränkt."""
    root = tmp_path / "doku"
    (root / "Betrieb" / "Notfall").mkdir(parents=True)
    (root / "Netz").mkdir()
    (root / "Betrieb" / "Notfall" / "Wiederanlauf.md").write_bytes(PLAN.encode())
    (root / "Betrieb" / "Notfall" / "Stromlaufplan.pdf").write_bytes(b"%PDF-1.4 Beispiel")
    (root / "Betrieb" / "Notfall" / "Schaltschrank.png").write_bytes(b"\x89PNG Beispiel")
    (root / "Netz" / "Firewall.md").write_bytes(b"# Firewall\n")
    settings = load_settings({**base_env(tmp_path), "DOCS_ROOT": str(root)})
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    for name, role in (("anna", ROLE_USER), ("bert", ROLE_VIEWER), ("carla", ROLE_USER)):
        users.record_login(users.create_user(name, OTHER, role, apps=["docs", "tasks"]))
    users.set_teams("anna", ("Betrieb", "Netz"), restricted=False)
    users.set_teams("bert", ("Betrieb",), restricted=True)
    users.set_teams("carla", ("Netz",), restricted=True)
    with make_client(settings) as client:
        yield client, World(root, Store(str(root)), database)


def save(client: TestClient, w: World, token: str, text: str) -> None:
    """Speichert über das Formular, mit der Prüfsumme des Stands, den es gezeigt hätte."""
    data = {"csrf_token": token, "text": text, "digest": w.store.read(PARTS).digest}
    assert client.post(EDIT, data=data, follow_redirects=False).status_code == 303


DOC = "/docs/view/Betrieb/Notfall/Wiederanlauf.md"
EDIT = "/docs/edit/Betrieb/Notfall/Wiederanlauf.md"
PARTS = ("Betrieb", "Notfall", "Wiederanlauf.md")


# --- Ablage ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "Betrieb/../Netz",
        "Betrieb/./x",
        "Betrieb//x",
        "Betrieb/_Versionen/x",
        "Betrieb/_versionen",
        "Betrieb/.git",
        "Betrieb/a\\b",
        "Betrieb/C:x",
        "Betrieb/punkt.",
        "Betrieb/ leer",
        "Betrieb/~$Entwurf.docx",
        "x" * 500,
    ],
)
def test_clean_refuses_everything_that_leaves_the_tree(raw: str) -> None:
    with pytest.raises(NotFoundError):
        clean(raw)


def test_clean_keeps_ordinary_names() -> None:
    assert clean("/Betrieb/Notfall/Wiederanlauf.md/") == PARTS
    assert clean("") == ()


def test_check_name_adds_the_suffix_and_explains_bad_names() -> None:
    assert check_name("  Ablauf   Patchtag ") == "Ablauf Patchtag.md"
    assert check_name("Ablauf.MD") == "Ablauf.md"
    for bad in ("", ".md", "a/b", "a:b", ".versteckt", "x" * 121):
        with pytest.raises(StoreError):
            check_name(bad)


def test_first_save_keeps_the_previous_state_as_external(tmp_path: Path) -> None:
    (tmp_path / "Betrieb").mkdir()
    file = tmp_path / "Betrieb" / "Ablauf.md"
    file.write_bytes(b"alt\n")
    store = Store(str(tmp_path))
    parts = ("Betrieb", "Ablauf.md")
    assert store.versions(parts) == []

    assert store.save(parts, "neu", "anna", now=datetime(2026, 12, 9, 10, 0, tzinfo=UTC))

    assert file.read_text(encoding="utf-8") == "neu\n"
    versions = store.versions(parts)
    assert [v.author for v in versions] == ["anna", EXTERNAL]
    assert store.version_text(parts, versions[1].name) == "alt\n"
    assert versions[0].name == "v0002_20261209T100000Z_anna.md"
    assert [v.number for v in versions] == [2, 1]
    # Je oberstem Ordner genau ein _Versionen, darin der Pfad des Dokuments.
    assert (tmp_path / "Betrieb" / VERSIONS_DIR / "Ablauf.md" / versions[0].name).is_file()
    assert not store.changed_outside(parts, store.read(parts))


def test_change_outside_the_portal_is_noticed_and_kept_on_the_next_save(tmp_path: Path) -> None:
    (tmp_path / "Betrieb").mkdir()
    store = Store(str(tmp_path))
    parts = store.create(("Betrieb",), "Ablauf.md", "anna")
    assert [v.author for v in store.versions(parts)] == ["anna"]

    (tmp_path / "Betrieb" / "Ablauf.md").write_bytes(b"von Hand\n")
    assert store.changed_outside(parts, store.read(parts))

    store.save(parts, "wieder im Portal", "bert")
    texts = [store.version_text(parts, v.name) for v in store.versions(parts)]
    assert texts == ["wieder im Portal\n", "von Hand\n", "# Ablauf\n"]
    assert [v.author for v in store.versions(parts)] == ["bert", EXTERNAL, "anna"]


def test_save_refuses_a_stale_form_and_ignores_an_unchanged_text(tmp_path: Path) -> None:
    (tmp_path / "Betrieb").mkdir()
    store = Store(str(tmp_path))
    parts = store.create(("Betrieb",), "Ablauf.md", "anna")
    seen = store.read(parts).digest
    store.save(parts, "zweiter Stand", "bert")

    with pytest.raises(ConflictError):
        store.save(parts, "mein Stand", "anna", expected=seen)
    assert store.read(parts).text == "zweiter Stand\n"
    assert store.save(parts, "zweiter Stand\n\n", "anna") is False
    assert len(store.versions(parts)) == 2


def test_save_keeps_windows_line_endings(tmp_path: Path) -> None:
    (tmp_path / "Betrieb").mkdir()
    file = tmp_path / "Betrieb" / "Ablauf.md"
    file.write_bytes(b"eins\r\nzwei\r\n")
    store = Store(str(tmp_path))
    store.save(("Betrieb", "Ablauf.md"), "eins\nzwei\ndrei", "anna")
    assert file.read_bytes() == b"eins\r\nzwei\r\ndrei\r\n"


def test_versions_and_hidden_files_do_not_show_in_listings(tmp_path: Path) -> None:
    (tmp_path / "Betrieb" / VERSIONS_DIR).mkdir(parents=True)
    (tmp_path / "Betrieb" / ".verborgen").write_bytes(b"x")
    (tmp_path / "Betrieb" / "~$Entwurf.docx").write_bytes(b"x")
    (tmp_path / "Betrieb" / "Ablauf.md").write_bytes(b"x")
    (tmp_path / "_Vorlagen").mkdir()
    store = Store(str(tmp_path))
    assert [e.name for e in store.children(("Betrieb",))] == ["Ablauf.md"]
    assert store.teams() == ["_Vorlagen", "Betrieb"]


def test_diff_marks_added_and_removed_lines() -> None:
    lines = diff("eins\nzwei\n", "eins\ndrei\n")
    assert [(line.kind, line.text) for line in lines] == [
        ("gap", ""),
        ("same", "eins"),
        ("del", "zwei"),
        ("add", "drei"),
    ]


def test_root_must_be_absolute(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="DOCS_ROOT"):
        load_settings({**base_env(tmp_path), "DOCS_ROOT": "doku"})
    unc = load_settings({**base_env(tmp_path), "DOCS_ROOT": "//server/doku/"})
    assert unc.docs_root == "\\\\server\\doku"


# --- Markdown -------------------------------------------------------------------------------


def test_markdown_escapes_html_and_shifts_headings() -> None:
    result = markdown.render("# Titel\n\n<script>alert(1)</script> **fett** und *kursiv*\n")
    assert '<h2 id="h-titel">Titel</h2>' in result.html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in result.html
    assert "<script" not in result.html
    assert "<strong>fett</strong> und <em>kursiv</em>" in result.html
    assert [(h.level, h.anchor, h.text) for h in result.headings] == [(2, "h-titel", "Titel")]


def test_markdown_lists_tables_and_code() -> None:
    text = (
        "- eins\n  - innen\n- zwei\n\n1. erst\n2. dann\n\n"
        "| Name | Wert |\n| --- | --- |\n| a | `b` |\n\n```\n<b>roh</b> #tasks/1\n```\n"
    )
    html = str(markdown.render(text, {Ref("tasks", 1): Resolved("X", "/tasks/1", "Aufgabe")}).html)
    html = html.replace("\n", "")
    assert "<ul><li>eins<ul><li>innen</li></ul></li><li>zwei</li></ul>" in html
    assert "<ol><li>erst</li><li>dann</li></ol>" in html
    assert '<th scope="col">Name</th>' in html
    assert "<td><code>b</code></td>" in html
    # Im Codeblock bleibt alles Text, auch ein Verweis.
    assert "<pre><code>&lt;b&gt;roh&lt;/b&gt; #tasks/1</code></pre>" in html


def test_markdown_links_only_what_the_resolver_knows() -> None:
    def link(target: str) -> str | None:
        return "/docs/view/Betrieb/Plan.pdf" if target == "Plan.pdf" else None

    html = str(
        markdown.render(
            "[Plan](Plan.pdf) [fehlt](Nichts.md) [außen](https://firma.example/x)"
            " [böse](javascript:alert(1)) ![Bild](Foto.png)",
            link=link,
        ).html
    )
    assert '<a href="/docs/view/Betrieb/Plan.pdf">Plan</a>' in html
    assert "[fehlt](Nichts.md)" in html
    assert '<a href="https://firma.example/x" rel="noopener noreferrer">außen</a>' in html
    assert "javascript:alert(1)" in html
    assert 'href="javascript' not in html
    assert "<img" not in html


def test_markdown_resolves_references_by_name() -> None:
    known = {Ref("tasks", 48): Resolved("Wiederanlauf <testen>", "/tasks/48", "Aufgabe")}
    html = str(markdown.render("Siehe #tasks/48 und #tasks/49.", known).html)
    assert (
        '<a class="task-ref" href="/tasks/48" title="Aufgabe #tasks/48">'
        "Wiederanlauf &lt;testen&gt;</a>" in html
    )
    assert "und #tasks/49." in html


# --- Oberfläche -----------------------------------------------------------------------------


def test_overview_shows_only_the_own_teams(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "bert")
    page = client.get("/docs/")
    assert page.status_code == 200
    assert "/docs/view/Betrieb" in page.text
    assert "/docs/view/Netz" not in page.text
    assert client.get("/docs/view/Netz/Firewall.md").status_code == 404
    assert client.get("/docs/raw/Netz/Firewall.md").status_code == 404
    assert client.get("/docs/history/Netz/Firewall.md").status_code == 404
    as_user(client, "carla")
    assert client.get("/docs/view/Netz/Firewall.md").status_code == 200
    assert client.get(DOC).status_code == 404


def test_document_page_shows_text_tree_and_state(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "bert")
    page = client.get(DOC)
    assert page.status_code == 200
    assert '<h2 id="h-wiederanlauf">Wiederanlauf</h2>' in page.text
    assert "<ol><li>USV prüfen</li><li>Speicher</li></ol>" in page.text.replace("\n", "")
    assert "noch ohne Version" in page.text
    assert "Stromlaufplan.pdf" in page.text
    assert "Schaltschrank.png" in page.text
    assert VERSIONS_DIR not in page.text.replace("unter jedem", "")
    # Nur-Lesen: kein Knopf zum Bearbeiten oder Anlegen.
    assert "/docs/edit/" not in page.text
    assert "/docs/new" not in page.text
    assert "style=" not in page.text


def test_folder_and_other_files(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "bert")
    folder = client.get("/docs/view/Betrieb/Notfall")
    assert folder.status_code == 200
    assert "<caption" in folder.text
    assert "Wiederanlauf" in folder.text
    pdf = client.get("/docs/view/Betrieb/Notfall/Stromlaufplan.pdf")
    assert pdf.status_code == 200
    assert "Herunterladen" in pdf.text
    image = client.get("/docs/view/Betrieb/Notfall/Schaltschrank.png")
    assert 'src="/docs/raw/Betrieb/Notfall/Schaltschrank.png"' in image.text
    assert "style=" not in folder.text + pdf.text + image.text


def test_download_is_an_attachment_and_images_are_inline(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "bert")
    pdf = client.get("/docs/raw/Betrieb/Notfall/Stromlaufplan.pdf")
    assert pdf.status_code == 200
    assert pdf.content == b"%PDF-1.4 Beispiel"
    assert pdf.headers["content-disposition"].startswith("attachment")
    assert pdf.headers["x-content-type-options"] == "nosniff"
    image = client.get("/docs/raw/Betrieb/Notfall/Schaltschrank.png")
    assert image.headers["content-disposition"].startswith("inline")
    assert image.headers["content-type"] == "image/png"


@pytest.mark.parametrize(
    "path",
    [
        "/docs/view/Betrieb/%2e%2e/Netz/Firewall.md",
        "/docs/view/Betrieb/_Versionen",
        "/docs/raw/Betrieb/_Versionen/Notfall/Wiederanlauf.md/x.md",
        "/docs/view/Gibtsnicht",
        "/docs/view/Betrieb/Notfall/Fehlt.md",
        "/docs/raw/Betrieb/Notfall",
        "/docs/history/Betrieb/Notfall/Stromlaufplan.pdf",
        "/docs/edit/Betrieb/Notfall/Stromlaufplan.pdf",
        "/docs/history/Betrieb/Notfall/Wiederanlauf.md?v=v0009_20260101T000000Z_x.md",
        "/docs/history/Betrieb/Notfall/Wiederanlauf.md?v=../../x",
    ],
)
def test_unknown_and_forbidden_paths_do_not_exist(
    world: tuple[TestClient, World], path: str
) -> None:
    client, _ = world
    as_user(client, "anna")
    assert client.get(path).status_code == 404


def test_viewer_cannot_write(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "bert")
    assert client.get(EDIT).status_code == 403
    assert client.get("/docs/new").status_code == 403
    data = {"csrf_token": token, "text": "x", "digest": ""}
    assert client.post(EDIT, data=data).status_code == 403
    new = {"csrf_token": token, "folder": "Betrieb", "name": "Neu"}
    assert client.post("/docs/new", data=new).status_code == 403
    assert w.store.read(PARTS).text == PLAN
    assert not (w.root / "Betrieb" / "Neu.md").exists()


def test_edit_saves_a_version_and_writes_the_audit_log(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    form = client.get(EDIT)
    assert form.status_code == 200
    digest = form.text.split('name="digest" value="')[1].split('"')[0]
    assert digest == w.store.read(PARTS).digest

    answer = client.post(
        EDIT,
        data={"csrf_token": token, "text": PLAN + "3. Server\r\n", "digest": digest},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == DOC + "?msg=saved"
    assert w.store.read(PARTS).text == PLAN + "3. Server\n"
    assert [v.author for v in w.store.versions(PARTS)] == ["anna", EXTERNAL]
    page = client.get(DOC)
    assert "Version 2" in page.text
    assert "von anna" in page.text
    with w.database.connect() as conn:
        rows = conn.execute(
            "SELECT action, target FROM audit_log WHERE action = 'Dokument speichern'"
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("Dokument speichern", "Betrieb/Notfall/Wiederanlauf.md")
    ]


def test_edit_without_token_is_refused(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    assert client.post(EDIT, data={"text": "x", "digest": ""}).status_code == 403
    assert w.store.read(PARTS).text == PLAN


def test_edit_conflict_keeps_both_texts(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    digest = w.store.read(PARTS).digest
    (w.root / "Betrieb" / "Notfall" / "Wiederanlauf.md").write_bytes(b"fremd\n")

    answer = client.post(EDIT, data={"csrf_token": token, "text": "meins", "digest": digest})
    assert answer.status_code == 409
    assert "inzwischen geändert" in answer.text
    assert ">meins</textarea>" in answer.text
    assert w.store.read(PARTS).text == "fremd\n"
    # Das Formular trägt jetzt den aktuellen Stand: Ein zweites Speichern ersetzt ihn bewusst.
    fresh = answer.text.split('name="digest" value="')[1].split('"')[0]
    again = client.post(
        EDIT,
        data={"csrf_token": token, "text": "meins", "digest": fresh},
        follow_redirects=False,
    )
    assert again.status_code == 303
    texts = [w.store.version_text(PARTS, v.name) for v in w.store.versions(PARTS)]
    assert texts == ["meins\n", "fremd\n"]


def test_change_outside_shows_on_the_page_and_in_the_history(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    save(client, w, token, "Portal")
    (w.root / "Betrieb" / "Notfall" / "Wiederanlauf.md").write_bytes(b"Hand\n")
    page = client.get(DOC)
    assert "außerhalb geändert" in page.text
    assert "direkt auf der Freigabe" in page.text
    history = client.get("/docs/history/Betrieb/Notfall/Wiederanlauf.md")
    assert "steht noch nicht im Verlauf" in history.text
    assert "aktuell</span>" not in history.text


def test_history_shows_the_difference_and_restores(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    save(client, w, token, "eins\nzwei")
    save(client, w, token, "eins\ndrei")
    newest, middle, oldest = w.store.versions(PARTS)
    assert oldest.external

    history = client.get("/docs/history/Betrieb/Notfall/Wiederanlauf.md")
    assert history.status_code == 200
    assert history.text.count("Wiederanlauf.md?v=v") == 3
    assert "<caption" in history.text
    shown = client.get(f"/docs/history/Betrieb/Notfall/Wiederanlauf.md?v={newest.name}")
    assert 'class="diff-add"' in shown.text
    assert "drei" in shown.text
    assert "wiederherstellen" not in shown.text
    older = client.get(f"/docs/history/Betrieb/Notfall/Wiederanlauf.md?v={middle.name}")
    assert "wiederherstellen" in older.text
    assert "style=" not in history.text + shown.text + older.text

    answer = client.post(
        "/docs/restore/Betrieb/Notfall/Wiederanlauf.md",
        data={"csrf_token": token, "version": middle.name},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert w.store.read(PARTS).text == "eins\nzwei\n"
    assert len(w.store.versions(PARTS)) == 4
    bad = client.post(
        "/docs/restore/Betrieb/Notfall/Wiederanlauf.md",
        data={"csrf_token": token, "version": "../x.md"},
    )
    assert bad.status_code == 404


def test_new_document_lands_in_the_folder_with_a_first_version(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "carla")
    form = client.get("/docs/new?in=Netz")
    assert form.status_code == 200
    assert '<option value="Netz" selected>' in form.text
    assert "Betrieb" not in form.text
    # Ein fremdes Sachgebiet gibt es nicht, auch nicht als Ziel.
    foreign = {"csrf_token": token, "folder": "Betrieb", "name": "Fremd"}
    assert client.post("/docs/new", data=foreign).status_code == 404
    assert not (w.root / "Betrieb" / "Fremd.md").exists()

    answer = client.post(
        "/docs/new",
        data={"csrf_token": token, "folder": "Netz", "name": "VLAN Plan"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/docs/edit/Netz/VLAN%20Plan.md?msg=added"
    assert (w.root / "Netz" / "VLAN Plan.md").read_text(encoding="utf-8") == "# VLAN Plan\n"
    assert [v.author for v in w.store.versions(("Netz", "VLAN Plan.md"))] == ["carla"]

    twice = client.post(
        "/docs/new", data={"csrf_token": token, "folder": "Netz", "name": "VLAN Plan"}
    )
    assert twice.status_code == 422
    assert "schon eine Datei" in twice.text
    bad = client.post("/docs/new", data={"csrf_token": token, "folder": "Netz", "name": "a:b"})
    assert bad.status_code == 422


def test_references_show_the_name_only_to_those_who_may_see_it(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    tasks = TaskRepository(w.database)
    with w.database.connect() as conn:
        anna = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]
    task_id = tasks.create(
        TaskInput(title="Wiederanlauf testen", team="Netz", assignee_id=anna),
        actor="admin",
        now=utc_now(),
    )
    token = as_user(client, "anna")
    text = f"Offen: #tasks/{task_id} und `#tasks/{task_id}`"
    save(client, w, token, text)

    page = client.get(DOC)
    assert f'<a class="task-ref" href="/tasks/{task_id}"' in page.text
    assert "Wiederanlauf testen</a>" in page.text
    assert f"<code>#tasks/{task_id}</code>" in page.text
    assert "Verweise in diesem Dokument" in page.text
    # bert sieht Betrieb, die Aufgabe gehört zu Netz: Der Verweis bleibt Text.
    as_user(client, "bert")
    hidden = client.get(DOC)
    assert "Wiederanlauf testen" not in hidden.text
    assert f"Offen: #tasks/{task_id} und" in hidden.text
    assert "Verweise in diesem Dokument" not in hidden.text


def test_reference_suggestions_follow_the_rights(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "anna")
    assert client.get("/refs?target=tasks&q=").status_code == 200
    assert client.get("/refs?target=systems&q=").status_code == 404
    form = client.get(EDIT)
    assert 'data-url="/refs"' in form.text
    assert "/-/static/refs.js" in form.text


def test_missing_or_unreachable_folder_is_explained(tmp_path: Path) -> None:
    with make_client(load_settings(base_env(tmp_path))) as client:
        assert login(client).status_code == 303
        page = client.get("/docs/")
        assert page.status_code == 200
        assert "noch nicht eingestellt" in page.text
        assert client.get("/docs/view/Betrieb").status_code == 404
    gone = {**base_env(tmp_path), "DOCS_ROOT": str(tmp_path / "fehlt")}
    with make_client(load_settings(gone)) as client:
        assert login(client).status_code == 303
        assert "nicht erreichbar" in client.get("/docs/").text
