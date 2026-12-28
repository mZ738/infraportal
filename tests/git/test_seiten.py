"""Seit 3.53.0: Git: Oberfläche (Anlegen, Hochladen, Verlauf, Rechte, Sachgebiete, Token)."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.git.repository import MAX_TOKENS_PER_USER, GitRepository, check_name
from infraportal.git.store import NotFoundError, Store
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository

from ..conftest import TEST_PASSWORD, base_env, csrf_from, login, make_client

OTHER = "Ein-anderes-Passwort-2026!"
SCRIPT = b"param([string]$Name)\r\nGet-Service -Name $Name\r\n"


@dataclass(frozen=True)
class World:
    store: Store
    repos: GitRepository
    database: Database
    ids: dict[str, int]

    def repo_id(self, name: str) -> int:
        found = self.repos.by_name(name)
        assert found is not None
        return found.id

    def head(self, name: str) -> str:
        return self.store.head(self.repo_id(name)) or ""


def as_user(client: TestClient, name: str) -> str:
    client.cookies.clear()
    answer = login(client, name, TEST_PASSWORD if name == "admin" else OTHER)
    assert answer.status_code == 303, name
    return csrf_from(client.get("/account").text)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    """anna: Benutzer in Betrieb und Netz, leitet Betrieb; bert: Nur-Lesen, auf Betrieb
    eingeschränkt; carla: Benutzer, auf Netz eingeschränkt."""
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    ids: dict[str, int] = {}
    users.record_login(users.create_user("admin", TEST_PASSWORD, ROLE_ADMIN))
    for name, role in (("anna", ROLE_USER), ("bert", ROLE_VIEWER), ("carla", ROLE_USER)):
        user = users.create_user(name, OTHER, role, apps=["git"])
        ids[name] = user.id
        users.record_login(user)
    users.set_teams("anna", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",))
    users.set_teams("bert", ("Betrieb",), restricted=True)
    users.set_teams("carla", ("Netz",), restricted=True)
    with make_client(settings) as client:
        yield (
            client,
            World(Store(tmp_path / "git"), GitRepository(database), database, ids),
        )


def create(client: TestClient, token: str, name: str = "skripte", team: str = "Betrieb"):
    data = {"csrf_token": token, "team": team, "name": name, "description": "Skripte des Betriebs"}
    return client.post("/git/new", data=data, follow_redirects=False)


def upload(
    client: TestClient,
    w: World,
    token: str,
    files: dict[str, bytes],
    comment: str = "Neuer Stand",
    *,
    repo: str = "skripte",
    folder: str = "",
    expected: str | None = None,
    extra: dict[str, str] | None = None,
):
    data = {
        "csrf_token": token,
        "comment": comment,
        "folder": folder,
        "expected": w.head(repo) if expected is None else expected,
        **(extra or {}),
    }
    parts = [
        ("files", (name, content, "application/octet-stream")) for name, content in files.items()
    ]
    return client.post(f"/git/r/{repo}/upload", data=data, files=parts, follow_redirects=False)


# --- Anlegen ----------------------------------------------------------------------------------


def test_repository_anlegen(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = create(client, token)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/git/r/skripte/?msg=created"
    assert w.store.exists(w.repo_id("skripte"))
    page = client.get("/git/r/skripte/")
    assert page.status_code == 200
    assert "/git/skripte.git" in page.text
    assert "/git/r/skripte/" in client.get("/git/").text


def test_name_doppelt_oder_unerlaubt(world: tuple[TestClient, World]) -> None:
    client, _ = world
    token = as_user(client, "anna")
    assert create(client, token).status_code == 303
    twice = create(client, token, "Skripte", "Netz")
    assert twice.status_code == 400
    assert "Diesen Namen gibt es schon" in twice.text
    assert create(client, token, "mit leerzeichen").status_code == 400
    assert create(client, token, "x.git").status_code == 400
    assert create(client, token, "ok", "").status_code == 400


@pytest.mark.parametrize("name", ["", "-x", ".x", "a..b", "ende.", "x.git", "ä", "a/b", "x" * 64])
def test_namen_fuer_die_adresse(name: str) -> None:
    with pytest.raises(ValueError, match="Der Name besteht aus"):
        check_name(name)


def test_eingeschraenkte_legen_nur_im_eigenen_sachgebiet_an(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "carla")
    foreign = create(client, token, "fremd", "Betrieb")
    assert foreign.status_code == 400
    assert w.repos.by_name("fremd") is None
    assert create(client, token, "netz-skripte", "Netz").status_code == 303


def test_nur_lesen_legt_nichts_an(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "bert")
    assert create(client, token).status_code == 403
    assert w.repos.by_name("skripte") is None


# --- Hochladen, Lesen, Verlauf ----------------------------------------------------------------


def test_hochladen_und_lesen(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    answer = upload(client, w, token, {"Get-Dienst.ps1": SCRIPT}, "Erster Stand", folder="dienste")
    assert answer.status_code == 303
    assert answer.headers["location"] == "/git/r/skripte/tree/dienste?msg=uploaded"
    repo_id = w.repo_id("skripte")
    assert w.store.read(repo_id, ("dienste", "Get-Dienst.ps1")).data == SCRIPT
    info = w.store.commit(repo_id)
    assert info is not None
    assert info.summary == "Erster Stand"
    assert info.email == "anna@portal.example.test" or info.email.startswith("anna@")
    assert "dienste" in client.get("/git/r/skripte/").text
    blob = client.get("/git/r/skripte/blob/dienste/Get-Dienst.ps1")
    assert blob.status_code == 200
    assert "Get-Service" in blob.text
    raw = client.get("/git/r/skripte/raw/dienste/Get-Dienst.ps1")
    assert raw.content == SCRIPT
    assert raw.headers["content-disposition"].startswith("attachment")
    assert raw.headers["x-content-type-options"] == "nosniff"
    history = client.get("/git/r/skripte/history")
    assert "Erster Stand" in history.text
    # Seit 3.56.0: je Eintrag der letzte Stand, der Verlauf nach Tagen.
    assert f"/git/r/skripte/commit/{info.id}" in client.get("/git/r/skripte/").text
    assert 'class="git-day"' in history.text
    assert client.get(f"/git/r/skripte/commit/{info.id}").status_code == 200
    row = w.repos.by_name("skripte")
    assert row is not None
    assert row.head == info.id
    pushes = w.repos.pushes(repo_id)
    assert [(push.username, push.via, push.forced) for push in pushes] == [
        ("anna", "portal", False)
    ]


def test_ordner_als_datei_und_unbekannte_pfade(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"1\n"}, folder="lib")
    moved = client.get("/git/r/skripte/blob/lib", follow_redirects=False)
    assert moved.status_code == 303
    assert client.get("/git/r/skripte/blob/fehlt.ps1").status_code == 404
    assert client.get("/git/r/skripte/tree/lib/a.ps1/x").status_code == 404
    assert client.get("/git/r/skripte/raw/lib/../a.ps1").status_code == 404
    assert client.get("/git/r/skripte/commit/" + "0" * 40).status_code == 404
    assert client.get("/git/r/gibtsnicht/").status_code == 404


def test_hochladen_abgelehnt(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)

    def reason(answer) -> str:
        assert answer.status_code == 303
        return answer.headers["location"].rsplit("msg=", 1)[-1]

    assert reason(upload(client, w, token, {"a.ps1": b"1\n"}, "")) == "comment"
    assert reason(upload(client, w, token, {})) == "upload-none"
    assert reason(upload(client, w, token, {"a?.ps1": b"1\n"})) == "upload-name"
    assert reason(upload(client, w, token, {"a.ps1": b"1\n"}, folder="con")) == "upload-name"
    assert w.head("skripte") == ""
    assert reason(upload(client, w, token, {"a.ps1": b"1\n"})) == "uploaded"
    assert reason(upload(client, w, token, {"a.ps1": b"1\n"})) == "same"
    assert reason(upload(client, w, token, {"a.ps1": b"2\n"}, expected="")) == "conflict"
    assert reason(upload(client, w, token, {"a.ps1": b"2\n"}, expected="0" * 40)) == "conflict"
    assert w.store.read(w.repo_id("skripte"), ("a.ps1",)).data == b"1\n"


def test_hochladen_ohne_csrf(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    assert upload(client, w, "falsch", {"a.ps1": b"1\n"}).status_code == 403
    assert w.head("skripte") == ""


# --- Ordner hochladen (seit 3.56.0) -------------------------------------------------------------


TREE = {"tree": "1"}


def test_ordner_hochladen_behaelt_unterordner(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    files = {
        "werkzeug/Start.ps1": b"1\n",
        "werkzeug/lib/Hilfe.psm1": b"2\n",
        "werkzeug/lib/daten/liste.csv": b"3\n",
    }
    answer = upload(client, w, token, files, "Werkzeug", folder="tools", extra=TREE)
    assert answer.headers["location"] == "/git/r/skripte/tree/tools?msg=uploaded"
    repo_id = w.repo_id("skripte")
    assert w.store.read(repo_id, ("tools", "werkzeug", "Start.ps1")).data == b"1\n"
    assert w.store.read(repo_id, ("tools", "werkzeug", "lib", "Hilfe.psm1")).data == b"2\n"
    read = w.store.read(repo_id, ("tools", "werkzeug", "lib", "daten", "liste.csv"))
    assert read.data == b"3\n"
    # Ein Stand für alles.
    info = w.store.commit(repo_id)
    assert info is not None
    assert info.summary == "Werkzeug"
    assert len(w.repos.pushes(repo_id)) == 1


def test_ohne_ordner_modus_zaehlt_nur_der_dateiname(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"werkzeug/lib/Hilfe.psm1": b"2\n"})
    assert w.store.read(w.repo_id("skripte"), ("Hilfe.psm1",)).data == b"2\n"


def test_ordner_hochladen_laesst_git_weg(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    files = {"klon/a.ps1": b"1\n", "klon/.git/HEAD": b"ref\n", "klon/sub/.git": b"gitdir: x\n"}
    answer = upload(client, w, token, files, extra=TREE)
    assert answer.headers["location"].endswith("msg=uploaded-git")
    repo_id = w.repo_id("skripte")
    assert w.store.read(repo_id, ("klon", "a.ps1")).data == b"1\n"
    for missing in (("klon", ".git", "HEAD"), ("klon", "sub", ".git")):
        with pytest.raises(NotFoundError):
            w.store.read(repo_id, missing)
    # Hat das Skript .git schon im Browser weggelassen, sagt die Meldung es trotzdem.
    hinted = upload(client, w, token, {"klon/b.ps1": b"2\n"}, extra={**TREE, "git_skipped": "3"})
    assert hinted.headers["location"].endswith("msg=uploaded-git")
    # Nur .git: nichts hochzuladen.
    only = upload(client, w, token, {"klon/.git/HEAD": b"ref\n"}, extra=TREE)
    assert only.headers["location"].endswith("msg=upload-none")


def test_ordner_hochladen_grenzen(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)

    def reason(answer) -> str:
        assert answer.status_code == 303
        return answer.headers["location"].rsplit("msg=", 1)[-1]

    many = {f"viele/{number}.txt": b"x" for number in range(51)}
    assert reason(upload(client, w, token, many)) == "upload-many"
    assert reason(upload(client, w, token, many, extra=TREE)) == "uploaded"
    too_many = {f"viele/{number}.txt": b"y" for number in range(501)}
    assert reason(upload(client, w, token, too_many, extra=TREE)) == "upload-many-folder"
    deep = {"/".join(f"e{level}" for level in range(32)) + "/a.txt": b"1\n"}
    assert reason(upload(client, w, token, deep, extra=TREE)) == "upload-deep"
    assert reason(upload(client, w, token, {"ok/con/a.txt": b"1\n"}, extra=TREE)) == "upload-name"
    assert reason(upload(client, w, token, {"ok/../a.txt": b"1\n"}, extra=TREE)) == "upload-name"


def test_ordner_abschnitt_nur_mit_schreibrecht(world: tuple[TestClient, World]) -> None:
    client, _ = world
    token = as_user(client, "anna")
    create(client, token)
    page = client.get("/git/r/skripte/?add=folder").text
    assert 'id="folder-upload" hidden data-max-files="500"' in page
    assert "webkitdirectory" in page
    assert "/git/static/folder-upload.js" in page
    script = client.get("/git/static/folder-upload.js")
    assert script.status_code == 200
    assert "webkitRelativePath" in script.text
    as_user(client, "bert")
    assert "folder-upload" not in client.get("/git/r/skripte/?add=folder").text
    assert "?add=folder" not in client.get("/git/r/skripte/").text


def test_loeschen_und_wiederherstellen(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"1\n"}, "Erster")
    first = w.head("skripte")
    upload(client, w, token, {"a.ps1": b"2\n"}, "Zweiter")
    restored = client.post(
        "/git/r/skripte/restore",
        data={
            "csrf_token": token,
            "path": "a.ps1",
            "at": first,
            "comment": "",
            "expected": w.head("skripte"),
        },
        follow_redirects=False,
    )
    assert restored.headers["location"].endswith("msg=restored")
    repo_id = w.repo_id("skripte")
    assert w.store.read(repo_id, ("a.ps1",)).data == b"1\n"
    commits, _ = w.store.log(repo_id)
    assert len(commits) == 3
    assert first[:8] in commits[0].summary
    data = {"csrf_token": token, "path": "a.ps1", "comment": "", "expected": w.head("skripte")}
    assert (
        client.post("/git/r/skripte/delete", data=data, follow_redirects=False)
        .headers["location"]
        .endswith("msg=comment")
    )
    data["comment"] = "Nicht mehr gebraucht"
    assert (
        client.post("/git/r/skripte/delete", data=data, follow_redirects=False)
        .headers["location"]
        .endswith("msg=deleted")
    )
    assert w.store.tree(repo_id) == []
    assert w.store.read(repo_id, ("a.ps1",), first).data == b"1\n"
    compare = client.get(f"/git/r/skripte/compare?a={first}&b={w.head('skripte')}")
    assert compare.status_code == 200
    assert "a.ps1" in compare.text


def test_zip(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"1\n", "b.ps1": b"2\n"}, folder="lib")
    answer = client.get("/git/r/skripte/zip")
    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(answer.content)) as archive:
        assert sorted(archive.namelist()) == ["lib/a.ps1", "lib/b.ps1"]
    assert client.get("/git/r/skripte/zip?path=fehlt").status_code == 404


# --- Rechte und Sachgebiete -------------------------------------------------------------------


def test_fremdes_sachgebiet_ist_unsichtbar(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"1\n"})
    as_user(client, "carla")
    assert "/git/r/skripte/" not in client.get("/git/").text
    for path in ("", "blob/a.ps1", "raw/a.ps1", "zip", "history", f"commit/{w.head('skripte')}"):
        assert client.get(f"/git/r/skripte/{path}").status_code == 404, path
    token = as_user(client, "carla")
    assert upload(client, w, token, {"b.ps1": b"1\n"}).status_code == 404
    # Der Name ist über alle Sachgebiete vergeben, auch wenn carla das Repository nicht sieht.
    assert create(client, token, "skripte", "Netz").status_code == 400


def test_nur_lesen_liest_und_beobachtet(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"1\n"})
    token = as_user(client, "bert")
    assert client.get("/git/r/skripte/blob/a.ps1").status_code == 200
    assert upload(client, w, token, {"b.ps1": b"1\n"}).status_code == 403
    data = {"csrf_token": token, "path": "a.ps1", "comment": "weg", "expected": w.head("skripte")}
    assert client.post("/git/r/skripte/delete", data=data).status_code == 403
    settings = {"csrf_token": token, "description": "x", "archived": "1"}
    assert client.post("/git/r/skripte/settings", data=settings).status_code == 403
    repo_id = w.repo_id("skripte")
    on = client.post(
        "/git/r/skripte/watch", data={"csrf_token": token, "on": "1"}, follow_redirects=False
    )
    assert on.headers["location"].endswith("msg=watching")
    assert w.repos.watching(repo_id, w.ids["bert"])
    client.post("/git/r/skripte/watch", data={"csrf_token": token, "on": "0"})
    assert not w.repos.watching(repo_id, w.ids["bert"])


def test_einstellungen_nur_fuer_die_leitung(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    create(client, token, "netz-skripte", "Netz")
    # anna leitet Betrieb, nicht Netz.
    data = {"csrf_token": token, "description": "Neu beschrieben", "archived": "1"}
    assert client.post("/git/r/netz-skripte/settings", data=data).status_code == 403
    done = client.post("/git/r/skripte/settings", data=data, follow_redirects=False)
    assert done.headers["location"].endswith("msg=settings")
    row = w.repos.by_name("skripte")
    assert row is not None
    assert row.archived
    assert row.description == "Neu beschrieben"
    assert upload(client, w, token, {"a.ps1": b"1\n"}).headers["location"].endswith("msg=archived")
    assert w.head("skripte") == ""
    assert "/git/r/skripte/" in client.get("/git/?archived=1").text
    assert "/git/r/skripte/" not in client.get("/git/").text
    data["archived"] = ""
    client.post("/git/r/skripte/settings", data=data)
    assert upload(client, w, token, {"a.ps1": b"1\n"}).headers["location"].endswith("msg=uploaded")


# --- Token ------------------------------------------------------------------------------------


def new_token(client: TestClient, token: str, **values: str):
    data = {"csrf_token": token, "name": "Laptop", "days": "90", "write": "1", **values}
    return client.post("/git/tokens/new", data=data, follow_redirects=False)


def plain_of(html: str) -> str:
    marker = 'id="field-new-token" class="mono git-token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]


def test_token_anlegen_und_widerrufen(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = new_token(client, token)
    assert answer.status_code == 200
    plain = plain_of(answer.text)
    assert plain.startswith("pgt_")
    found = w.repos.find_token(plain, utc_now())
    assert found is not None
    assert found.can_write
    # Später zeigt die Seite das Token nicht mehr, und die Datenbank kennt nur die Prüfsumme.
    assert plain not in client.get("/git/tokens").text
    with w.database.connect() as conn:
        rows = conn.execute("SELECT * FROM git_tokens").fetchall()
    assert all(plain not in str(tuple(row)) for row in rows)
    with w.database.connect() as conn:
        audit = " ".join(str(tuple(row)) for row in conn.execute("SELECT * FROM audit_log"))
    assert plain not in audit
    revoked = client.post(
        f"/git/tokens/{found.id}/revoke", data={"csrf_token": token}, follow_redirects=False
    )
    assert revoked.headers["location"].endswith("msg=revoked")
    assert w.repos.find_token(plain, utc_now()) is None


def test_token_eingaben(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    assert new_token(client, token, name="").headers["location"].endswith("msg=token-bad")
    assert new_token(client, token, days="7").headers["location"].endswith("msg=token-bad")
    assert new_token(client, token, days="9999").headers["location"].endswith("msg=token-bad")
    for number in range(MAX_TOKENS_PER_USER):
        w.repos.create_token(w.ids["anna"], f"Nr. {number}", False, 30, utc_now())
    assert new_token(client, token).headers["location"].endswith("msg=token-many")


def test_nur_lesen_bekommt_kein_schreibendes_token(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "bert")
    plain = plain_of(new_token(client, token).text)
    found = w.repos.find_token(plain, utc_now())
    assert found is not None
    assert not found.can_write


def test_fremdes_token_laesst_sich_nicht_widerrufen(world: tuple[TestClient, World]) -> None:
    client, w = world
    token_id, plain = w.repos.create_token(w.ids["anna"], "Laptop", True, 30, utc_now())
    token = as_user(client, "carla")
    answer = client.post(f"/git/tokens/{token_id}/revoke", data={"csrf_token": token})
    assert answer.status_code == 404
    assert w.repos.find_token(plain, utc_now()) is not None
    assert "Laptop" not in client.get("/git/tokens").text


def test_token_ohne_ablauf(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    plain = plain_of(new_token(client, token, days="0").text)
    found = w.repos.find_token(plain, utc_now() + timedelta(days=4000))
    assert found is not None
    assert found.expires_at is None
    page = client.get("/git/tokens").text
    assert "läuft nicht ab" in page
    # „Token anlegen“ ist ein Knopf über der Liste; mit einem
    # Token ist das Formular zu, ohne Token offen.
    fold = '<details class="create-fold" id="token-neu">'
    assert page.index(fold) < page.index('<table class="data">')
    assert '<summary class="button primary">Token anlegen</summary>' in page
    assert "<h2>Token anlegen</h2>" not in page
    as_user(client, "bert")
    assert '<details class="create-fold" id="token-neu" open>' in client.get("/git/tokens").text
    assert w.repos.revoke_token(w.ids["anna"], found.id, utc_now())
    assert w.repos.find_token(plain, utc_now()) is None


def test_token_mit_ablauf_endet(world: tuple[TestClient, World]) -> None:
    _, w = world
    _, plain = w.repos.create_token(w.ids["anna"], "Laptop", True, 30, utc_now())
    assert w.repos.find_token(plain, utc_now() + timedelta(days=29)) is not None
    assert w.repos.find_token(plain, utc_now() + timedelta(days=31)) is None


# --- Endgültig löschen ------------------------------------------------------------------------


def remove(client: TestClient, token: str, confirm: str = "skripte"):
    data = {"csrf_token": token, "confirm": confirm}
    return client.post("/git/r/skripte/remove", data=data, follow_redirects=False)


def test_nur_admins_loeschen_und_nur_archivierte(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"1\n"})
    repo_id = w.repo_id("skripte")
    folder = w.store.path(repo_id)
    # anna leitet das Sachgebiet, ist aber kein Admin.
    client.post(
        "/git/r/skripte/settings", data={"csrf_token": token, "description": "", "archived": "1"}
    )
    assert remove(client, token).status_code == 403
    assert "endgültig löschen" not in client.get("/git/r/skripte/settings").text
    client.post(
        "/git/r/skripte/settings", data={"csrf_token": token, "description": "", "archived": ""}
    )
    token = as_user(client, "admin")
    assert remove(client, token).headers["location"].endswith("msg=remove-active")
    client.post(
        "/git/r/skripte/settings", data={"csrf_token": token, "description": "", "archived": "1"}
    )
    assert "endgültig löschen" in client.get("/git/r/skripte/settings").text
    assert remove(client, token, "falsch").headers["location"].endswith("msg=remove-name")
    assert folder.is_dir()
    done = remove(client, token)
    assert done.headers["location"] == "/git/?archived=1&msg=removed"
    assert w.repos.by_name("skripte") is None
    assert not folder.exists()
    assert list(folder.parent.glob("geloescht-*")) == []
    assert client.get("/git/r/skripte/").status_code == 404
    with w.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM git_pushes").fetchone()[0] == 0
        actions = [row["action"] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Git: Repository löschen" in actions
    # Der Name ist wieder frei, und das neue Repository ist leer.
    assert create(client, token).status_code == 303
    assert w.head("skripte") == ""


# --- Aufbau nach dem Vorbild von GitLab (seit 3.56.0) -----------------------------------------


def test_readme_unter_der_dateiliste(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    readme = (
        b"# Skripte\n\nSiehe [Werkzeuge](lib/Tools.psm1), [Ordner](lib/) und "
        b"[extern](https://example.test/).\n\n<script>alert(1)</script>\n"
    )
    upload(client, w, token, {"README.md": readme, "lib/Tools.psm1": b"# x\n"}, extra=TREE)
    page = client.get("/git/r/skripte/").text
    assert "<h1>Skripte</h1>" in page
    assert 'href="/git/r/skripte/blob/lib/Tools.psm1"' in page
    assert 'href="/git/r/skripte/tree/lib"' in page
    assert 'href="https://example.test/"' in page
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_readme_als_text_und_ohne_ausbruch() -> None:
    from infraportal.git.web import readme

    assert readme._target("../../etc/passwd", ("a",)) is None
    assert readme._target("../b.txt", ("a",)) == ("b.txt",)
    assert readme._target("javascript:alert(1)", ()) is None
    assert readme._target("#abschnitt", ()) is None


def test_einstellungen_eigene_seite(world: tuple[TestClient, World]) -> None:
    client, _ = world
    token = as_user(client, "anna")
    create(client, token)
    page = client.get("/git/r/skripte/settings")
    assert page.status_code == 200
    assert 'name="description"' in page.text
    assert "/git/r/skripte/settings" in client.get("/git/r/skripte/").text
    data = {"csrf_token": token, "description": "Neu", "archived": ""}
    done = client.post("/git/r/skripte/settings", data=data, follow_redirects=False)
    assert done.headers["location"] == "/git/r/skripte/settings?msg=settings"
    as_user(client, "bert")
    assert client.get("/git/r/skripte/settings").status_code == 403
    assert "/git/r/skripte/settings" not in client.get("/git/r/skripte/").text


def test_zeit_in_worten() -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from infraportal.git.web.common import ago, day_label

    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    assert ago(now, now) == "gerade eben"
    assert ago(now - timedelta(minutes=1), now) == "vor 1 Minute"
    assert ago(now - timedelta(hours=5), now) == "vor 5 Stunden"
    assert ago(now - timedelta(days=40), now) == "vor 1 Monat"
    assert ago(now - timedelta(days=800), now) == "vor 2 Jahren"
    late = datetime(2026, 12, 9, 23, 30, tzinfo=UTC)
    assert day_label(late, ZoneInfo("Europe/Berlin")) == "Donnerstag, 10. Dezember 2026"


def test_branches_anzeigen(world: tuple[TestClient, World]) -> None:
    """Seit 3.56.0: Branch-Auswahl, Seite Branches, Dateien und Verlauf je Branch."""
    from dulwich.objects import ObjectID
    from dulwich.refs import Ref

    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"1\n"}, "Erster")
    repo_id = w.repo_id("skripte")
    first = w.store.head(repo_id)
    assert first is not None
    with w.store.open(repo_id) as repo:
        repo.refs[Ref(b"refs/heads/feature/neu")] = ObjectID(first.encode("ascii"))
    upload(client, w, token, {"a.ps1": b"2\n"}, "Zweiter")
    page = client.get("/git/r/skripte/").text
    assert "/git/r/skripte/?at=feature%2Fneu" in page
    assert "/git/r/skripte/branches" in page
    branches = client.get("/git/r/skripte/branches").text
    assert "feature/neu" in branches
    assert "0 vor · 1 hinter" in branches
    on_branch = client.get("/git/r/skripte/?at=feature%2Fneu").text
    assert "früheren Stand" not in on_branch
    assert "?add=files" not in on_branch
    blob = client.get("/git/r/skripte/blob/a.ps1?at=feature%2Fneu")
    assert blob.status_code == 200
    assert "Datei löschen" not in blob.text
    history = client.get("/git/r/skripte/history?at=feature%2Fneu").text
    assert "Erster" in history
    assert "Zweiter" not in history
    assert client.get("/git/r/skripte/?at=fehlt").status_code == 404
    compare = client.get("/git/r/skripte/compare?a=main&b=feature%2Fneu")
    assert compare.status_code == 200


# --- Bearbeiten, Zeilenlinks, Markdown, Suche, Blame (seit 3.56.0) ----------------------------


def test_bearbeiten_behaelt_zeilenenden_und_bom(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    bom = b"\xef\xbb\xbf"
    upload(client, w, token, {"a.ps1": bom + b"eins\r\nzwei\r\n", "b.txt": b"x\n"})
    repo_id = w.repo_id("skripte")
    form = client.get("/git/r/skripte/edit/a.ps1")
    assert form.status_code == 200
    assert "eins" in form.text
    head = w.store.head(repo_id)
    data = {
        "csrf_token": token,
        "content": "eins\r\ndrei\r\n",
        "comment": "Zeile",
        "expected": head,
    }
    done = client.post("/git/r/skripte/edit/a.ps1", data=data, follow_redirects=False)
    assert done.headers["location"] == "/git/r/skripte/blob/a.ps1?msg=edited"
    assert w.store.read(repo_id, ("a.ps1",)).data == bom + b"eins\r\ndrei\r\n"
    data = {
        "csrf_token": token,
        "content": "y\r\n",
        "comment": "LF",
        "expected": w.store.head(repo_id),
    }
    client.post("/git/r/skripte/edit/b.txt", data=data)
    assert w.store.read(repo_id, ("b.txt",)).data == b"y\n"
    # Veralteter Stand: kein Speichern, der Text bleibt auf der Seite.
    stale = {"csrf_token": token, "content": "MEIN TEXT", "comment": "alt", "expected": head}
    answer = client.post("/git/r/skripte/edit/a.ps1", data=stale)
    assert answer.status_code == 409
    assert "MEIN TEXT" in answer.text
    assert b"MEIN" not in w.store.read(repo_id, ("a.ps1",)).data
    nocomment = {
        "csrf_token": token,
        "content": "z",
        "comment": "",
        "expected": w.store.head(repo_id),
    }
    assert client.post("/git/r/skripte/edit/b.txt", data=nocomment).status_code == 409
    as_user(client, "bert")
    assert client.get("/git/r/skripte/edit/a.ps1").status_code == 403
    assert "/git/r/skripte/edit/" not in client.get("/git/r/skripte/blob/a.ps1").text


def test_binaerdatei_nicht_bearbeiten(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"bild.bin": b"\x00\x01\x02"})
    answer = client.get("/git/r/skripte/edit/bild.bin", follow_redirects=False)
    assert answer.headers["location"].endswith("msg=edit-binary")
    assert "/git/r/skripte/edit/" not in client.get("/git/r/skripte/blob/bild.bin").text


def test_neue_datei_anlegen(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    assert client.get("/git/r/skripte/new?in=lib").status_code == 200
    data = {
        "csrf_token": token,
        "folder": "lib",
        "filename": "neu/Tool.psm1",
        "content": "eins\r\nzwei",
        "comment": "Neues Modul",
        "expected": "",
    }
    done = client.post("/git/r/skripte/new", data=data, follow_redirects=False)
    assert done.headers["location"] == "/git/r/skripte/blob/lib/neu/Tool.psm1?msg=created-file"
    repo_id = w.repo_id("skripte")
    # Seit 3.65.0: PowerShell neu mit UTF-8-BOM und CRLF (Windows PowerShell 5.1).
    stored = w.store.read(repo_id, ("lib", "neu", "Tool.psm1")).data
    assert stored == b"\xef\xbb\xbfeins\r\nzwei"
    data["expected"] = w.store.head(repo_id) or ""
    twice = client.post("/git/r/skripte/new", data=data)
    assert twice.status_code == 409
    assert "gibt es schon" in twice.text
    bad = {**data, "filename": "con.txt"}
    assert "Unerlaubter Name" in client.post("/git/r/skripte/new", data=bad).text


def test_zeilenlinks_markdown_suche_blame(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(
        client,
        w,
        token,
        {"lib/a.ps1": b"eins\nzwei\n", "Doku.md": b"# Titel\n\nText\n"},
        "Erster",
        extra=TREE,
    )
    upload(client, w, token, {"a.ps1": b"eins\nZWEI neu\n"}, "Zweiter", folder="lib")
    blob = client.get("/git/r/skripte/blob/lib/a.ps1").text
    assert 'id="L2"' in blob
    assert 'href="#L2"' in blob
    doc = client.get("/git/r/skripte/blob/Doku.md").text
    assert "<h1>Titel</h1>" in doc
    plain = client.get("/git/r/skripte/blob/Doku.md?plain=1").text
    assert "# Titel" in plain
    assert "<h1>Titel</h1>" not in plain
    found = client.get("/git/r/skripte/find?q=A.PS").text
    assert "/git/r/skripte/blob/lib/a.ps1" in found
    inner = client.get("/git/r/skripte/find?q=zwei&text=1").text
    assert "/git/r/skripte/blob/lib/a.ps1#L2" in inner
    assert "ZWEI neu" in inner
    blame = client.get("/git/r/skripte/blame/lib/a.ps1")
    assert blame.status_code == 200
    assert blame.text.count("git-blame-start") == 2
    assert "Erster" in blame.text
    assert "Zweiter" in blame.text
    assert client.get("/git/r/skripte/blame/fehlt.ps1").status_code == 404


def test_repository_anlegen_klappt_ueber_der_liste_auf(world: tuple[TestClient, World]) -> None:
    """Formular als Knopf über der Liste."""
    client, _w = world
    token = as_user(client, "anna")
    empty = client.get("/git/").text
    # Ohne Repository ist das Formular von Anfang an offen.
    assert '<details class="create-fold" id="neu" open>' in empty
    assert '<summary class="button primary">Repository anlegen</summary>' in empty
    assert empty.index('id="neu"') < empty.index("Hier gibt es noch kein Repository")
    assert 'href="#neu"' not in empty
    assert create(client, token).status_code == 303
    page = client.get("/git/").text
    assert '<details class="create-fold" id="neu">' in page
    assert page.index('id="neu"') < page.index('<ul class="git-projects">')
    # Ein Fehler klappt es wieder auf; im Archiv und für Nur-Lesen gibt es den Knopf nicht.
    twice = create(client, token)
    assert twice.status_code == 400
    assert '<details class="create-fold" id="neu" open>' in twice.text
    assert "create-fold" not in client.get("/git/?archived=1").text
    as_user(client, "bert")
    assert "create-fold" not in client.get("/git/").text
