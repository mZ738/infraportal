"""Seit 3.53.0: Git: Klonen und Pushen mit dem echten git-Programm gegen ein laufendes Portal.

Ohne installiertes git werden diese Tests übersprungen.
"""

from __future__ import annotations

import base64
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
import uvicorn

from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.git.repository import GitRepository
from infraportal.git.store import Store
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import base_env

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git ist nicht installiert")

OTHER = "Ein-anderes-Passwort-2026!"
ANNA = "Anna Beispiel <anna@portal.example.test>"


@dataclass(frozen=True)
class Live:
    base: str
    host: str
    store: Store
    repos: GitRepository
    database: Database
    ids: dict[str, int]
    work: Path
    env: dict[str, str]

    def token(self, name: str, *, write: bool = True) -> str:
        return self.repos.create_token(self.ids[name], "Test", write, 30, utc_now())[1]

    def url(self, name: str, secret: str, repo: str = "skripte") -> str:
        return f"http://{name}:{secret}@{self.host}/git/{repo}.git"

    def git(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        assert GIT is not None
        return subprocess.run(  # noqa: S603 - festes Programm, Argumente aus dem Test
            [GIT, "-c", "credential.helper=", "-c", "core.autocrlf=false", *args],
            cwd=cwd or self.work,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )

    def repo_id(self, name: str = "skripte") -> int:
        found = self.repos.by_name(name)
        assert found is not None
        return found.id

    def seed(self, files: dict[str, bytes], message: str = "Erster Stand") -> str:
        return self.store.write(
            self.repo_id(),
            [(tuple(path.split("/")), data) for path, data in files.items()],
            author=ANNA,
            message=message,
            now=utc_now(),
        )

    def clone(self, name: str = "anna", *, write: bool = True, target: str = "klon") -> Path:
        done = self.git("clone", self.url(name, self.token(name, write=write)), target)
        assert done.returncode == 0, done.stderr
        return self.work / target

    def commit(self, clone: Path, files: dict[str, bytes], message: str) -> None:
        for name, data in files.items():
            (clone / name).parent.mkdir(parents=True, exist_ok=True)
            (clone / name).write_bytes(data)
        assert self.git("checkout", "-q", "-B", "main", cwd=clone).returncode == 0
        assert self.git("add", "-A", cwd=clone).returncode == 0
        done = self.git("commit", "-q", "-m", message, cwd=clone)
        assert done.returncode == 0, done.stderr


def _serve(app: object) -> tuple[uvicorn.Server, threading.Thread, int]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert thread.is_alive(), "Der Testserver ist nicht gestartet."
        assert time.monotonic() < deadline, "Der Testserver antwortet nicht."
        time.sleep(0.05)
    return server, thread, port


@pytest.fixture
def live(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Live]:
    """anna: Benutzer in Betrieb; bert: Nur-Lesen in Betrieb; carla: Benutzer, nur Netz.
    Repository „skripte“ gehört Betrieb."""
    extra = getattr(request, "param", {})
    data = tmp_path / "daten"
    data.mkdir()
    settings = load_settings({**base_env(data), **extra})
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    ids: dict[str, int] = {}
    for name, role in (("anna", ROLE_USER), ("bert", ROLE_VIEWER), ("carla", ROLE_USER)):
        user = users.create_user(name, OTHER, role, apps=["git"])
        users.record_login(user)
        ids[name] = user.id
    users.set_teams("anna", ("Betrieb",), restricted=True)
    users.set_teams("bert", ("Betrieb",), restricted=True)
    users.set_teams("carla", ("Netz",), restricted=True)
    store = Store(data / "git")
    repos = GitRepository(database)
    store.create(repos.create("Betrieb", "skripte", "", "anna", utc_now()))
    work = tmp_path / "arbeit"
    work.mkdir()
    empty = tmp_path / "gitconfig"
    empty.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": str(empty),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "GIT_AUTHOR_NAME": "Anna Beispiel",
        "GIT_AUTHOR_EMAIL": "anna@portal.example.test",
        "GIT_COMMITTER_NAME": "Anna Beispiel",
        "GIT_COMMITTER_EMAIL": "anna@portal.example.test",
        "HOME": str(tmp_path),
        "NO_PROXY": "127.0.0.1",
    }
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
    ):
        env.pop(key, None)
    server, thread, port = _serve(create_app(settings, start_scheduler=False))
    try:
        host = f"127.0.0.1:{port}"
        yield Live(f"http://{host}", host, store, repos, database, ids, work, env)
    finally:
        server.should_exit = True
        thread.join(timeout=30)


class Http:
    """Anfragen ohne git, ohne Umleitungen und ohne Proxy."""

    def __init__(self, base: str) -> None:
        self._base = base
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def get(self, path: str, headers: dict[str, str] | None = None) -> Answer:
        return self._send("GET", path, headers, None)

    def post(
        self, path: str, headers: dict[str, str] | None = None, content: bytes = b""
    ) -> Answer:
        return self._send("POST", path, headers, content)

    def _send(
        self, method: str, path: str, headers: dict[str, str] | None, data: bytes | None
    ) -> Answer:
        request = urllib.request.Request(  # noqa: S310 - feste Adresse des Testservers
            self._base + path, data=data, headers=headers or {}, method=method
        )
        try:
            with self._opener.open(request, timeout=30) as answer:
                return Answer(answer.status, {k.lower(): v for k, v in answer.headers.items()})
        except urllib.error.HTTPError as exc:
            with exc:
                return Answer(exc.code, {k.lower(): v for k, v in exc.headers.items()})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


@dataclass(frozen=True)
class Answer:
    status_code: int
    headers: dict[str, str]


def basic(name: str, secret: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{secret}".encode()).decode()}


REFS = "/git/skripte.git/info/refs?service=git-upload-pack"


# --- Klonen -----------------------------------------------------------------------------------


def test_klonen_liefert_den_stand_aus_dem_portal(live: Live) -> None:
    live.seed({"Get-Info.ps1": b"Get-Date\r\n", "lib/Tools.psm1": b"# Werkzeuge\n"})
    clone = live.clone()
    assert (clone / "Get-Info.ps1").read_bytes() == b"Get-Date\r\n"
    assert (clone / "lib" / "Tools.psm1").read_bytes() == b"# Werkzeuge\n"
    log = live.git("log", "--format=%an|%s", cwd=clone)
    assert log.stdout.strip() == "Anna Beispiel|Erster Stand"


def test_nur_lesen_klont_aber_pusht_nicht(live: Live) -> None:
    live.seed({"a.ps1": b"1\n"})
    before = live.store.head(live.repo_id())
    clone = live.clone("bert", write=False)
    live.commit(clone, {"b.ps1": b"2\n"}, "Von bert")
    pushed = live.git("push", "origin", "main", cwd=clone)
    assert pushed.returncode != 0
    assert "403" in pushed.stderr
    assert live.store.head(live.repo_id()) == before


def test_lesendes_token_eines_schreibers_pusht_nicht(live: Live) -> None:
    live.seed({"a.ps1": b"1\n"})
    clone = live.clone("anna", write=False)
    live.commit(clone, {"b.ps1": b"2\n"}, "Zweiter")
    assert live.git("push", "origin", "main", cwd=clone).returncode != 0


# --- Pushen -----------------------------------------------------------------------------------


def test_push_ins_leere_repository(live: Live) -> None:
    clone = live.clone()
    live.commit(clone, {"Get-Info.ps1": b"Get-Date\n"}, "Aus git")
    pushed = live.git("push", "origin", "main", cwd=clone)
    assert pushed.returncode == 0, pushed.stderr
    repo_id = live.repo_id()
    assert live.store.read(repo_id, ("Get-Info.ps1",)).data == b"Get-Date\n"
    head = live.store.head(repo_id)
    row = live.repos.by_name("skripte")
    assert row is not None
    assert row.head == head
    pushes = live.repos.pushes(repo_id)
    assert [(p.username, p.via, p.ref, p.old, p.new, p.forced) for p in pushes] == [
        ("anna", "git", "refs/heads/main", "", head, False)
    ]
    with live.database.connect() as conn:
        actions = [row["action"] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Git: Push" in actions


def test_push_und_portal_teilen_einen_verlauf(live: Live) -> None:
    first = live.seed({"a.ps1": b"1\n"})
    clone = live.clone()
    live.commit(clone, {"a.ps1": b"2\n"}, "Aus git")
    assert live.git("push", "origin", "main", cwd=clone).returncode == 0
    repo_id = live.repo_id()
    second = live.store.head(repo_id)
    assert second is not None
    assert live.store.is_ancestor(repo_id, first, second)
    live.store.write(
        repo_id,
        [(("a.ps1",), b"3\n")],
        author=ANNA,
        message="Im Portal",
        now=utc_now(),
        expected=second,
    )
    # Der Klon ist jetzt veraltet: Ein gewöhnlicher Push wird abgewiesen, nach pull geht er.
    live.commit(clone, {"b.ps1": b"1\n"}, "Zweiter aus git")
    assert live.git("push", "origin", "main", cwd=clone).returncode != 0
    assert live.git("pull", "-q", "--rebase", "origin", "main", cwd=clone).returncode == 0
    assert live.git("push", "origin", "main", cwd=clone).returncode == 0
    assert live.store.read(repo_id, ("a.ps1",)).data == b"3\n"
    assert live.store.read(repo_id, ("b.ps1",)).data == b"1\n"


def test_push_meldet_zugangsdaten_und_wird_angenommen(live: Live) -> None:
    """3.65.0: Jeder neue Stand zählt, auch einer, dessen Kennwort der nächste wieder entfernt."""
    live.seed({"a.ps1": b"Get-Date\n"})
    clone = live.clone()
    live.commit(clone, {"b.ps1": b'$password = "abcd1234"\n'}, "Mit Kennwort")
    live.commit(clone, {"b.ps1": b"$password = Read-Host\n"}, "Ohne Kennwort")
    pushed = live.git("push", "origin", "main", cwd=clone)
    assert pushed.returncode == 0, pushed.stderr
    assert "remote: Hinweis: 1 mögliche Zugangsdaten im Klartext" in pushed.stderr
    assert "remote:   b.ps1:1:14  Kennwort als Wert" in pushed.stderr
    assert "abcd1234" not in pushed.stderr
    assert live.store.read(live.repo_id(), ("b.ps1",)).data == b"$password = Read-Host\n"
    # Ein neuer Branch meldet nur, was nicht schon auf main liegt.
    assert live.git("checkout", "-q", "-b", "weiter", cwd=clone).returncode == 0
    (clone / "c.txt").write_bytes(b"nichts\n")
    assert live.git("add", "-A", cwd=clone).returncode == 0
    assert live.git("commit", "-q", "-m", "Weiter", cwd=clone).returncode == 0
    branch = live.git("push", "origin", "weiter", cwd=clone)
    assert branch.returncode == 0, branch.stderr
    assert "Zugangsdaten" not in branch.stderr


def test_ueberschriebener_verlauf_wird_festgehalten(live: Live) -> None:
    live.seed({"a.ps1": b"1\n"})
    clone = live.clone()
    live.commit(clone, {"a.ps1": b"2\n"}, "Zweiter")
    assert live.git("push", "origin", "main", cwd=clone).returncode == 0
    lost = live.store.head(live.repo_id())
    assert live.git("reset", "-q", "--hard", "HEAD~1", cwd=clone).returncode == 0
    live.commit(clone, {"a.ps1": b"anders\n"}, "Anders")
    forced = live.git("push", "--force", "origin", "main", cwd=clone)
    assert forced.returncode == 0, forced.stderr
    last = live.repos.pushes(live.repo_id())[0]
    assert last.forced
    assert last.old == lost
    with live.database.connect() as conn:
        actions = [row["action"] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Git: Verlauf überschreiben" in actions


def test_weiterer_branch_und_loeschen(live: Live) -> None:
    main = live.seed({"a.ps1": b"1\n"})
    clone = live.clone()
    assert live.git("checkout", "-q", "-b", "versuch", cwd=clone).returncode == 0
    (clone / "b.ps1").write_bytes(b"2\n")
    live.git("add", "-A", cwd=clone)
    assert live.git("commit", "-q", "-m", "Versuch", cwd=clone).returncode == 0
    assert live.git("push", "origin", "versuch", cwd=clone).returncode == 0
    repo_id = live.repo_id()
    assert [name for name, _ in live.store.branches(repo_id)] == ["main", "versuch"]
    # main und die Angabe im Portal bleiben, wo sie waren.
    assert live.store.head(repo_id) == main
    assert live.git("push", "origin", "--delete", "versuch", cwd=clone).returncode == 0
    assert [name for name, _ in live.store.branches(repo_id)] == ["main"]
    last = live.repos.pushes(repo_id)[0]
    assert (last.ref, last.new) == ("refs/heads/versuch", "")


def test_andere_refs_werden_abgelehnt(live: Live) -> None:
    live.seed({"a.ps1": b"1\n"})
    clone = live.clone()
    live.git("push", "origin", "HEAD:refs/notes/geheim", cwd=clone)
    with live.store.open(live.repo_id()) as repo:
        assert b"refs/notes/geheim" not in repo.refs.as_dict()


def test_archiviert_nimmt_keinen_push(live: Live) -> None:
    live.seed({"a.ps1": b"1\n"})
    clone = live.clone()
    live.repos.set_archived(live.repo_id(), True, utc_now())
    live.commit(clone, {"b.ps1": b"2\n"}, "Zu spät")
    pushed = live.git("push", "origin", "main", cwd=clone)
    assert pushed.returncode != 0
    assert live.git("fetch", "origin", cwd=clone).returncode == 0


@pytest.mark.parametrize("live", [{"GIT_MAX_PUSH_MB": "1"}], indirect=True)
def test_zu_grosser_push(live: Live) -> None:
    clone = live.clone()
    live.commit(clone, {"gross.bin": os.urandom(3 * 1024 * 1024)}, "Zu groß")
    pushed = live.git("push", "origin", "main", cwd=clone)
    assert pushed.returncode != 0
    assert live.store.head(live.repo_id()) is None
    live.git("reset", "-q", "--hard", cwd=clone)
    live.git("update-ref", "-d", "refs/heads/main", cwd=clone)
    live.git("rm", "-q", "-r", "--cached", ".", cwd=clone)
    (clone / "gross.bin").unlink()
    live.commit(clone, {"klein.bin": os.urandom(200 * 1024)}, "Klein")
    assert live.git("push", "origin", "main", cwd=clone).returncode == 0


def test_skripte_im_ordner_hooks_laufen_nie(live: Live) -> None:
    marker = live.work / "hook-lief"
    hooks = live.store.path(live.repo_id()) / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("pre-receive", "update", "post-receive"):
        hook = hooks / name
        hook.write_text(
            f"#!/bin/sh\necho x > '{marker.as_posix()}'\n", encoding="utf-8", newline="\n"
        )
        hook.chmod(0o755)
    clone = live.clone()
    live.commit(clone, {"a.ps1": b"1\n"}, "Erster")
    assert live.git("push", "origin", "main", cwd=clone).returncode == 0
    assert not marker.exists()


# --- Anmeldung --------------------------------------------------------------------------------


def test_ohne_oder_mit_falschem_token(live: Live) -> None:
    http = Http(live.base)
    bare = http.get(REFS)
    assert bare.status_code == 401
    assert bare.headers["www-authenticate"].startswith("Basic ")
    assert http.get(REFS, headers=basic("anna", "pgt_falsch")).status_code == 401
    # Das Passwort des Portals gilt für git nicht.
    assert http.get(REFS, headers=basic("anna", OTHER)).status_code == 401
    good = live.token("anna")
    assert http.get(REFS, headers=basic("anna", good)).status_code == 200
    assert http.get(REFS, headers=basic("ANNA", good)).status_code == 200
    # Ein Token gilt nur zusammen mit dem Namen seines Besitzers.
    assert http.get(REFS, headers=basic("bert", good)).status_code == 401
    assert live.git("clone", live.url("anna", "pgt_falsch"), "nichts").returncode != 0


def test_abgelaufen_widerrufen_gesperrt(live: Live) -> None:
    http = Http(live.base)
    old = live.repos.create_token(
        live.ids["anna"], "Alt", True, 30, utc_now() - timedelta(days=31)
    )[1]
    assert http.get(REFS, headers=basic("anna", old)).status_code == 401
    token_id, gone = live.repos.create_token(live.ids["anna"], "Weg", True, 30, utc_now())
    assert http.get(REFS, headers=basic("anna", gone)).status_code == 200
    assert live.repos.revoke_token(live.ids["anna"], token_id, utc_now())
    assert http.get(REFS, headers=basic("anna", gone)).status_code == 401
    good = live.token("anna")
    Repository(live.database).set_disabled("anna", True)
    assert http.get(REFS, headers=basic("anna", good)).status_code == 401


def test_fremdes_sachgebiet_ist_auch_fuer_git_unsichtbar(live: Live) -> None:
    live.seed({"a.ps1": b"1\n"})
    secret = live.token("carla")
    http = Http(live.base)
    assert http.get(REFS, headers=basic("carla", secret)).status_code == 404
    missing = "/git/gibtsnicht.git/info/refs?service=git-upload-pack"
    assert http.get(missing, headers=basic("carla", secret)).status_code == 404
    assert live.git("clone", live.url("carla", secret), "fremd").returncode != 0


def test_zu_viele_fehlversuche_sperren_die_adresse(live: Live) -> None:
    good = live.token("anna")
    http = Http(live.base)
    for _ in range(10):
        assert http.get(REFS, headers=basic("anna", "pgt_falsch")).status_code == 401
    assert http.get(REFS, headers=basic("anna", good)).status_code == 429
    # Ohne Zugangsdaten fragt git nur nach; das zählt nicht als Fehlversuch.
    assert http.get(REFS).status_code == 401


def test_nur_smart_http(live: Live) -> None:
    secret = live.token("anna")
    http = Http(live.base)
    auth = basic("anna", secret)
    assert http.get("/git/skripte.git/info/refs", headers=auth).status_code == 403
    assert http.get("/git/skripte.git/HEAD", headers=auth).status_code in (303, 401, 404)
    assert http.get("/git/skripte.git/git-upload-pack", headers=auth).status_code == 403
    wrong = http.post("/git/skripte.git/git-upload-pack", headers=auth, content=b"0000")
    assert wrong.status_code == 403
