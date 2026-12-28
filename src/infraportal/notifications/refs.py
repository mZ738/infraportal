"""``#``-Verweise in Nachrichten (seit 3.64.0): Titel des Ziels mit Link statt Rohtext.

In freien Texten des Portals stehen Verweise wie ``#docs/12`` (``tasklinks.py``). Auf den Seiten
erscheinen sie als Name des Ziels mit Link; in Nachrichten standen sie bis 3.63.x als Rohtext.

Aufgelöst wird für den **Besitzer des Ziels**, mit denselben Regeln wie auf einer Seite: Die
Anwendung muss eingeschaltet sein, er muss sie öffnen dürfen, und ist er auf Sachgebiete
eingeschränkt, gilt das auch hier (``teamscope``). Was er nicht sehen darf, bleibt Rohtext. Ein
Ziel der Verwaltung hat keinen Besitzer; dort bleibt jeder Verweis Rohtext, damit kein Titel in
einen Kanal gelangt, dessen Leser das Portal nicht kennt.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from .. import teamscope
from ..config import Settings
from ..db import Database
from ..monitoring.receivers import Receiver
from ..tasklinks import Ref, RefNames, Resolved, pieces
from ..teamrestrictions import restricted_sql
from .store import ROLE_ADMIN, Recipient, UserReceiver
from .weekly import Digest, Line, RefLink

Reader = tuple[Recipient, tuple[str, ...] | None]
"""Besitzer eines Ziels und die Sachgebiete, auf die er eingeschränkt ist (None = alle)."""


def reader_of(database: Database, user_id: int) -> Reader | None:
    with database.connect() as conn:
        row = conn.execute(
            f"SELECT username, role, disabled_at, {restricted_sql('users')} AS teams_restricted"  # noqa: S608 - fester Ausdruck
            " FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        apps = frozenset(
            r["app"]
            for r in conn.execute("SELECT app FROM user_app_roles WHERE user_id = ?", (user_id,))
        )
        teams = tuple(
            r["team"]
            for r in conn.execute("SELECT team FROM user_teams WHERE user_id = ?", (user_id,))
        )
    admin = row["role"] == ROLE_ADMIN
    recipient = Recipient(row["username"], admin, row["disabled_at"] is not None, apps)
    return recipient, teams if row["teams_restricted"] and not admin else None


def with_refs(digest: Digest, names: RefNames, base_url: str) -> Digest:
    """Die Nachricht mit aufgelösten Verweisen: Namen in Titel und Zeilen, Stücke mit Link für
    den einleitenden Text, dazu jeder aufgelöste Verweis einmal in ``refs``."""
    texts = [digest.title, digest.intro, *(line.text for s in digest.sections for line in s.lines)]
    wanted: list[Ref] = []
    for text in texts:
        for piece in pieces(text):
            if not isinstance(piece, str) and piece[1] not in wanted:
                wanted.append(piece[1])
    if not wanted:
        return digest
    known = names.lookup(wanted)
    if not known:
        return digest
    base = base_url.rstrip("/")

    def link(found: Resolved) -> str:
        return f"{base}{found.href}" if base else ""

    def name(ref: Ref, written: str) -> str:
        found = known.get(ref)
        return (found.name or ref.token) if found else written

    def plain(text: str) -> str:
        return "".join(p if isinstance(p, str) else name(p[1], p[0]) for p in pieces(text))

    intro = tuple(
        Line(p)
        if isinstance(p, str)
        else Line(name(p[1], p[0]), link(known[p[1]]) if p[1] in known else "")
        for p in pieces(digest.intro)
    )
    return replace(
        digest,
        title=plain(digest.title),
        intro=plain(digest.intro),
        intro_parts=intro,
        sections=tuple(
            replace(s, lines=tuple(replace(line, text=plain(line.text)) for line in s.lines))
            for s in digest.sections
        ),
        refs=tuple(
            RefLink(ref.token, known[ref].label, known[ref].name or ref.token, link(known[ref]))
            for ref in wanted
            if ref in known
        ),
    )


def resolver(settings: Settings) -> Callable[[Receiver, Digest], Digest]:
    """Für den Versand: die Nachricht so, wie der Besitzer des Ziels sie lesen darf."""
    database = Database(settings.database_path)
    base_url = settings.base_url or ""

    def resolve(receiver: Receiver, digest: Digest) -> Digest:
        if not isinstance(receiver, UserReceiver) or not receiver.user_id:
            return digest
        reader = reader_of(database, receiver.user_id)
        if reader is None:
            return digest
        recipient, teams = reader
        names = RefNames(database, lambda app: settings.is_enabled(app) and recipient.can_see(app))
        if teams is None:
            with teamscope.unrestricted():
                return with_refs(digest, names, base_url)
        with teamscope.restricted(teams):
            return with_refs(digest, names, base_url)

    return resolve
