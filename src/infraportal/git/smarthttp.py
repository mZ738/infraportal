"""Git: Klonen und Pushen über HTTP (Smart-HTTP), unter ``/git/<name>.git``.

Liegt neben der Oberfläche, nicht hinter der Anmeldung des Portals: git hat keine Sitzung.
Angemeldet wird mit Benutzername und persönlichem Token (HTTP Basic). Jede Anfrage wird ganz
gelesen (mit Größengrenze), in einem Arbeits-Thread von dulwich beantwortet und die Antwort
dann ausgeliefert.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import io
import logging
import re
import stat
import tempfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import IO, Any

from dulwich.diff_tree import tree_changes
from dulwich.errors import GitProtocolError, HangupException, NotGitRepository
from dulwich.objects import Blob, ObjectID
from dulwich.protocol import (
    CAPABILITY_SIDE_BAND_64K,
    SIDE_BAND_CHANNEL_PROGRESS,
    ReceivableProtocol,
)
from dulwich.refs import Ref
from dulwich.repo import Repo
from dulwich.server import Backend, ReceivePackHandler, UploadPackHandler
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from .. import teamscope
from ..repository import User
from ..security import LoginThrottle
from . import credentials
from .repository import GitRepository, RepoRow
from .store import MAX_TEXT_BYTES, Store

logger = logging.getLogger("infraportal.git.http")

UPLOAD = "git-upload-pack"
RECEIVE = "git-receive-pack"
_PATH = re.compile(
    r"/(?P<name>[^/]{1,80})\.git(?P<rest>/info/refs|/git-upload-pack|/git-receive-pack)"
)
_SPOOL_BYTES = 1024 * 1024
_CHUNK = 256 * 1024
_ZERO = "0" * 40
_REALM = 'Basic realm="Portal Git", charset="UTF-8"'
_ALLOWED_REFS = (b"refs/heads/", b"refs/tags/")
_SCAN_COMMITS = 200
_SCAN_FILES = 2000


@dataclass(frozen=True)
class Access:
    """Wer hinter einer Anfrage steht und ob sein Token schreiben darf."""

    user: User
    can_write: bool


@dataclass(frozen=True)
class RefUpdate:
    ref: str
    old: str
    """Leer: Der Branch ist neu."""
    new: str
    """Leer: Der Branch wurde gelöscht."""
    forced: bool


Authenticate = Callable[[str, str], Access | None]
"""(Benutzername, Token) → Zugriff; None bei falschem, abgelaufenem oder fremdem Token."""
OnPush = Callable[[RepoRow, Access, Sequence[RefUpdate], str], None]
"""Nach einem angenommenen Push: Repository, Zugriff, gesetzte Branches, Adresse des Clients."""


class _TooLargeError(Exception):
    pass


class _OneRepo(Backend):
    """Reicht dulwich genau das eine, schon geprüfte Repository."""

    def __init__(self, repo: Repo) -> None:
        self._repo = repo

    def open_repository(self, path: str) -> Any:
        return self._repo


def pushed_findings(repo: Repo, updated: Sequence[tuple[bytes, bytes, bytes]]) -> list[str]:
    """Mögliche Zugangsdaten in den Ständen, die ein Push neu bringt, als Zeilen für git.

    Jeder neue Stand wird gegen seinen ersten Vorgänger verglichen, nicht nur die Spitze: Ein
    Kennwort, das im selben Push wieder entfernt wurde, steht trotzdem im Verlauf. Bei einem
    neuen Branch zählt nur, was nicht schon auf ``main`` liegt. Höchstens ``_SCAN_COMMITS``
    Stände und ``_SCAN_FILES`` Dateien; jede Datei (Blob) nur einmal.
    """
    zero = _ZERO.encode("ascii")
    main = repo.refs.as_dict().get(Ref(b"refs/heads/main"))

    def new_files() -> Iterator[tuple[bytes, ObjectID]]:
        """(Pfad, Blob-ID) jeder neuen oder geänderten Datei, jede ID einmal."""
        seen: set[ObjectID] = set()
        for old, new, ref in updated:
            if new == zero or not ref.startswith(b"refs/heads/"):
                continue  # gelöscht oder Tag: kein neuer Inhalt
            tip = ObjectID(new)
            base_ids = [ObjectID(old)] if old != zero else ([main] if main and main != tip else [])
            walker = repo.get_walker(include=[tip], exclude=base_ids, max_entries=_SCAN_COMMITS)
            for entry in walker:
                commit = entry.commit
                parent = repo[commit.parents[0]] if commit.parents else None
                base = getattr(parent, "tree", None)
                for change in tree_changes(repo.object_store, base, commit.tree):
                    target = change.new
                    if target is None or target.sha is None or target.path is None:
                        continue
                    if target.mode is None or not stat.S_ISREG(target.mode):
                        continue
                    if target.sha not in seen:
                        seen.add(target.sha)
                        yield target.path, target.sha

    found: list[tuple[str, credentials.Finding]] = []
    for count, (path, sha) in enumerate(new_files(), start=1):
        if count > _SCAN_FILES:
            break
        blob = repo.object_store[sha]
        if isinstance(blob, Blob):
            name = path.decode("utf-8", "replace")
            hits = credentials.scan_bytes(blob.as_raw_string(), MAX_TEXT_BYTES)
            found.extend((name, hit) for hit in hits)
    return credentials.report(found)


class _Receive(ReceivePackHandler):
    """Empfängt einen Push. Skripte im Ordner ``hooks`` des Repositorys führt das Portal nie
    aus; stattdessen merkt es sich, welche Branches gesetzt wurden. Seit 3.65.0 meldet es
    mögliche Zugangsdaten als ``remote:``-Zeilen; der Push bleibt angenommen."""

    updated: list[tuple[bytes, bytes, bytes]]

    def _on_pre_receive(self, client_refs: Any) -> None:
        return None

    def _on_update(self, ref_name: Ref, old_sha: ObjectID, new_sha: ObjectID) -> bytes | None:
        if not ref_name.startswith(_ALLOWED_REFS):
            return b"nur Branches und Tags"
        return None

    def _on_post_receive(self, client_refs: Any) -> None:
        self.updated = [(bytes(old), bytes(new), bytes(ref)) for old, new, ref in client_refs]
        if not self.has_capability(CAPABILITY_SIDE_BAND_64K):
            return
        try:
            lines = pushed_findings(self.repo, self.updated)  # type: ignore[attr-defined]
        except Exception as exc:
            # Nur ein Hinweis: Scheitert die Suche, bleibt der Push trotzdem gültig.
            logger.warning("Git: Suche nach Zugangsdaten abgebrochen (%s)", type(exc).__name__)
            return
        if lines:
            logger.info("Git: Push mit Hinweis auf Zugangsdaten beantwortet")
            text = "".join(f"{line}\n" for line in lines).encode("utf-8")
            self.proto.write_sideband(SIDE_BAND_CHANNEL_PROGRESS, text)


def _serve(
    path: str, service: str, advertise: bool, body: IO[bytes], out: IO[bytes]
) -> list[tuple[str, str, str]]:
    """Lässt dulwich die Anfrage beantworten; liefert die gesetzten Refs (alt, neu, Name)."""
    try:
        repo = Repo(path)
    except NotGitRepository:
        raise FileNotFoundError(path) from None
    try:

        def write(data: bytes) -> int:
            out.write(data)
            return len(data)

        proto = ReceivableProtocol(body.read, write)
        cls: type[Any] = _Receive if service == RECEIVE else UploadPackHandler
        handler = cls(_OneRepo(repo), ["/"], proto, stateless_rpc=True, advertise_refs=advertise)
        if advertise:
            proto.write_pkt_line(b"# service=" + service.encode("ascii") + b"\n")
            proto.write_pkt_line(None)
        handler.handle()
        updated = getattr(handler, "updated", [])
        return [
            (old.decode("ascii"), new.decode("ascii"), ref.decode("utf-8"))
            for old, new, ref in updated
        ]
    finally:
        repo.close()


class GitHttp:
    """ASGI-Anwendung für ``<prefix>/<name>.git/…``."""

    def __init__(
        self,
        *,
        prefix: str,
        store: Store,
        repos: GitRepository,
        authenticate: Authenticate,
        on_push: OnPush,
        max_bytes: int,
        throttle: LoginThrottle,
        client_ip: Callable[[Scope], str],
    ) -> None:
        self._prefix = prefix
        self._store = store
        self._repos = repos
        self._authenticate = authenticate
        self._on_push = on_push
        self._max_bytes = max_bytes
        self._throttle = throttle
        self._client_ip = client_ip

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        path = scope["path"]
        match = (
            _PATH.fullmatch(path[len(self._prefix) :]) if path.startswith(self._prefix) else None
        )
        if match is None:
            await _plain(send, 404, "Nicht gefunden")
            return
        rest = match["rest"]
        method = scope["method"]
        headers = dict(scope["headers"])
        advertise = rest == "/info/refs"
        if advertise:
            query = scope.get("query_string", b"").decode("latin-1")
            service = query.removeprefix("service=") if query.startswith("service=") else ""
            if method not in ("GET", "HEAD") or service not in (UPLOAD, RECEIVE):
                await _plain(send, 403, "Nur git über Smart-HTTP")
                return
        else:
            service = rest.lstrip("/")
            wanted = f"application/x-{service}-request".encode("ascii")
            if method != "POST" or headers.get(b"content-type") != wanted:
                await _plain(send, 403, "Nur git über Smart-HTTP")
                return

        ip = self._client_ip(scope)
        access = await self._access(headers.get(b"authorization", b""), ip)
        if isinstance(access, int):
            extra = [(b"www-authenticate", _REALM.encode("ascii"))] if access == 401 else []
            text = (
                "Zu viele Fehlversuche" if access == 429 else "Anmeldung mit Benutzername und Token"
            )
            await _plain(send, access, text, extra)
            return

        teams = access.user.teams
        token = teamscope.activate(teams) if teams is not None else None
        try:
            repo = await run_in_threadpool(self._find, match["name"].lower())
            if repo is None:
                await _plain(send, 404, "Repository nicht gefunden")
                return
            if service == RECEIVE and (not access.can_write or repo.archived):
                reason = "archiviert" if repo.archived else "kein Schreibrecht"
                await _plain(send, 403, f"Push abgelehnt: {reason}")
                return
            await self._run(repo, access, service, advertise, headers, receive, send, ip)
        finally:
            if token is not None:
                teamscope.reset(token)

    def _find(self, name: str) -> RepoRow | None:
        """Das Repository, wenn es in der Datenbank und im Datenordner liegt."""
        repo = self._repos.by_name(name)
        if repo is None or not self._store.exists(repo.id):
            return None
        return repo

    async def _access(self, raw: bytes, ip: str) -> Access | int:
        if raw[:6].lower() != b"basic ":
            return 401
        if self._throttle.is_blocked(ip):
            return 429
        try:
            decoded = base64.b64decode(raw[6:].strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            decoded = ""
        username, _, secret = decoded.partition(":")
        access = (
            await run_in_threadpool(self._authenticate, username, secret)
            if username and secret
            else None
        )
        if access is None:
            self._throttle.try_acquire(ip)
            logger.warning("Git: Anmeldung abgelehnt von %s", ip)
            return 401
        return access

    async def _run(
        self,
        repo: RepoRow,
        access: Access,
        service: str,
        advertise: bool,
        headers: dict[bytes, bytes],
        receive: Receive,
        send: Send,
        ip: str,
    ) -> None:
        with (
            tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES) as body,
            tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES) as out,
        ):
            try:
                await self._read_body(receive, body, headers)
            except _TooLargeError:
                mib = self._max_bytes // (1024 * 1024)
                await _plain(send, 413, f"Zu groß: höchstens {mib} MiB je Push")
                return
            except (OSError, EOFError):
                await _plain(send, 400, "Anfrage nicht lesbar")
                return
            path = str(self._store.path(repo.id))
            try:
                updated = await run_in_threadpool(_serve, path, service, advertise, body, out)
            except FileNotFoundError:
                await _plain(send, 404, "Repository nicht gefunden")
                return
            except (GitProtocolError, HangupException, ValueError, AssertionError) as exc:
                logger.info("Git: Anfrage abgebrochen (%s)", type(exc).__name__)
                await _plain(send, 400, "Anfrage nicht verstanden")
                return
            # Erst festhalten, dann antworten: Wenn git fertig meldet, stehen Verlauf und
            # Protokoll im Portal schon.
            if updated:
                await run_in_threadpool(self._pushed, repo, access, updated, ip)
            kind = "advertisement" if advertise else "result"
            size = out.tell()
            out.seek(0)
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", f"application/x-{service}-{kind}".encode("ascii")),
                        (b"content-length", str(size).encode("ascii")),
                        (b"cache-control", b"no-cache, max-age=0, must-revalidate"),
                    ],
                }
            )
            while True:
                # Ab ``_SPOOL_BYTES`` liegt die Antwort auf der Platte: Lesen im Threadpool.
                chunk = await run_in_threadpool(out.read, _CHUNK)
                if not chunk:
                    break
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})

    def _pushed(
        self, repo: RepoRow, access: Access, updated: list[tuple[str, str, str]], ip: str
    ) -> None:
        changes = []
        for old, new, ref in updated:
            forced = (
                old != _ZERO and new != _ZERO and not self._store.is_ancestor(repo.id, old, new)
            )
            changes.append(
                RefUpdate(ref, "" if old == _ZERO else old, "" if new == _ZERO else new, forced)
            )
        try:
            self._on_push(repo, access, changes, ip)
        except Exception as exc:
            # Der Push ist angenommen; ein Fehler beim Festhalten darf ihn nicht ungültig machen.
            logger.error("Git: Push nicht festgehalten (%s)", type(exc).__name__)

    async def _read_body(
        self, receive: Receive, target: IO[bytes], headers: dict[bytes, bytes]
    ) -> None:
        """Sammelt den Body im Loop, schreibt und entpackt ihn aber im Threadpool.

        Ab ``_SPOOL_BYTES`` liegt die Zwischendatei auf der Platte; darum wandern die Teile
        gesammelt in einen Arbeits-Thread, sobald etwa so viel beisammen ist.
        """
        declared = headers.get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > self._max_bytes:
            raise _TooLargeError
        total = 0
        pending: list[bytes] = []
        pending_size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                raise EOFError
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > self._max_bytes:
                raise _TooLargeError
            if chunk:
                pending.append(chunk)
                pending_size += len(chunk)
            if pending_size >= _SPOOL_BYTES:
                await run_in_threadpool(_write_parts, target, pending)
                pending = []
                pending_size = 0
            if not message.get("more_body"):
                break
        gzipped = headers.get(b"content-encoding", b"").lower() in (b"gzip", b"x-gzip")
        await run_in_threadpool(_finish_body, target, pending, gzipped, self._max_bytes)


def _write_parts(target: IO[bytes], parts: Sequence[bytes]) -> None:
    for part in parts:
        target.write(part)


def _finish_body(target: IO[bytes], parts: Sequence[bytes], gzipped: bool, max_bytes: int) -> None:
    """Schreibt den Rest, spult zurück und entpackt gzip (höchstens ``max_bytes``)."""
    _write_parts(target, parts)
    target.seek(0)
    if not gzipped:
        return
    packed = target.read()
    target.seek(0)
    target.truncate()
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as unpacker:
        size = 0
        while True:
            part = unpacker.read(_CHUNK)
            if not part:
                break
            size += len(part)
            if size > max_bytes:
                raise _TooLargeError
            target.write(part)
    target.seek(0)


async def _plain(
    send: Send, status: int, text: str, extra: Sequence[tuple[bytes, bytes]] = ()
) -> None:
    body = (text + "\n").encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                *extra,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
