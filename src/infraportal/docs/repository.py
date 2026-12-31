"""Dokumentation: Tabelle der Dokumente (feste Nummer, Verweise, Angaben außerhalb der Datei).

Die Dateien auf der Freigabe führen; ``sync`` gleicht die Tabelle je Sachgebiet damit ab. Ein
Dokument, das an seinem Pfad fehlt, wird am Inhalt wiedererkannt, wenn derselbe Inhalt an
anderer Stelle neu auftaucht; sonst gilt es als fehlend und behält
seine Nummer.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .. import teamscope
from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp
from ..repository import ROLE_ADMIN
from ..tasklinks import parse
from ..teamrestrictions import restricted_sql
from .codelinks import link_files
from .store import Entry

DOCUMENT_SUFFIXES = (".md", ".doc", ".docx", ".pdf")
"""Was als Dokument eine Nummer, eine zuständige Person und „geprüft bis“ bekommt
(Markdown, Word und PDF; Bilder und sonstige Dateien nicht)."""

STATUS_DRAFT = "entwurf"
STATUS_UNCHECKED = "ungeprueft"
STATUS_CHECKED = "geprueft"
STATUS_TITLES = {
    STATUS_DRAFT: "in Arbeit",
    STATUS_UNCHECKED: "ungeprüft",
    STATUS_CHECKED: "geprüft",
}

_SELECT = (
    "SELECT d.id, d.team, d.path, d.title, d.digest, d.size, d.modified_at, d.status,"
    " d.owner_id, COALESCE(NULLIF(u.display_name, ''), u.username, '') AS owner_name,"
    " d.review_until, d.reviewed_at, d.reviewed_by, d.review_task_id, d.tags, d.archived_at,"
    " d.missing_since, d.created_at, d.updated_at"
    " FROM docs d LEFT JOIN users u ON u.id = d.owner_id"
)
_SELECT_BROKEN = _SELECT.replace(
    " FROM docs d", ", l.kind || '/' || l.target_id AS broken FROM docs d"
)
_SELECT_PROBLEM = _SELECT.replace(" FROM docs d", ", t.problem FROM docs d")
_SELECT_TEXT = _SELECT.replace(" FROM docs d", ", t.text AS body, t.source FROM docs d")
_SELECT_FINDINGS = _SELECT.replace(" FROM docs d", ", r.findings FROM docs d")


@dataclass(frozen=True)
class Doc:
    id: int
    team: str
    path: str
    title: str
    digest: str
    size: int
    modified_at: datetime | None
    status: str
    owner_id: int | None
    owner_name: str
    review_until: date | None
    reviewed_at: datetime | None
    reviewed_by: str
    review_task_id: int | None
    tags: tuple[str, ...]
    archived_at: datetime | None
    missing_since: datetime | None
    created_at: datetime
    updated_at: datetime

    @property
    def parts(self) -> tuple[str, ...]:
        return tuple(self.path.split("/"))

    @property
    def token(self) -> str:
        return f"#docs/{self.id}"

    @property
    def status_title(self) -> str:
        return STATUS_TITLES.get(self.status, self.status)

    @property
    def assigned(self) -> bool:
        """Zuständige Person und Datum gesetzt; sonst steht es unter „noch zuzuordnen“."""
        return self.owner_id is not None and self.review_until is not None

    def overdue(self, today: date) -> bool:
        return self.review_until is not None and self.review_until < today


DEFAULT_REVIEW_MONTHS = 12
"""Vorgabe für „geprüft bis“; je Ordner änderbar."""
REMIND_DAYS = 14
"""So viele Tage vor dem Datum entsteht die Aufgabe."""


def add_months(day: date, months: int) -> date:
    """Derselbe Tag ``months`` Monate später; gibt es ihn nicht, der letzte des Monats."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    first_of_next = date(year + (month == 11), (month + 1) % 12 + 1, 1)
    last = (first_of_next - timedelta(days=1)).day
    return date(year, month + 1, min(day.day, last))


@dataclass(frozen=True)
class Person:
    """Wer zuständig sein kann: aktiver Benutzer mit Zugriff auf die Dokumentation."""

    id: int
    username: str
    label: str
    teams: tuple[str, ...]
    everywhere: bool
    """Admin oder nicht auf Sachgebiete eingeschränkt."""

    def fits(self, team: str) -> bool:
        return self.everywhere or team.casefold() in (own.casefold() for own in self.teams)


MAX_TAGS = 10
MAX_TAG_LENGTH = 30


def clean_tags(raw: str) -> tuple[str, ...]:
    """Schlagwörter aus einem Feld: mit Komma getrennt, ohne Dopplungen (Groß/Klein egal)."""
    found: dict[str, str] = {}
    for piece in raw.replace(";", ",").split(","):
        tag = " ".join(piece.replace("#", " ").split())[:MAX_TAG_LENGTH].strip()
        if tag:
            found.setdefault(tag.casefold(), tag)
    return tuple(found.values())[:MAX_TAGS]


@dataclass(frozen=True)
class FolderSettings:
    """Was für einen Ordner gilt, eigene Angabe oder vom Ordner darüber übernommen."""

    template: str = ""
    """Pfad der Standardvorlage für neue Dokumente; leer = keine."""
    review_months: int | None = None
    approval: bool | None = None


def name_fold(path: str, title: str, tags: str = "") -> str:
    """Pfad, Titel und Schlagwörter für die Suche ohne Groß und Klein (auch Umlaute)."""
    return " ".join((path, title, tags.replace(",", " "))).casefold()


def is_document(name: str) -> bool:
    return name.lower().endswith(DOCUMENT_SUFFIXES)


def title_of(name: str) -> str:
    return name[:-3] if name.lower().endswith(".md") else name


def _stamp(value: object) -> datetime | None:
    return from_db_timestamp(str(value)) if value else None


def _doc(row: sqlite3.Row) -> Doc:
    return Doc(
        id=row["id"],
        team=row["team"],
        path=row["path"],
        title=row["title"],
        digest=row["digest"],
        size=row["size"],
        modified_at=_stamp(row["modified_at"]),
        status=row["status"],
        owner_id=row["owner_id"],
        owner_name=row["owner_name"] or "",
        review_until=date.fromisoformat(row["review_until"]) if row["review_until"] else None,
        reviewed_at=_stamp(row["reviewed_at"]),
        reviewed_by=row["reviewed_by"],
        review_task_id=row["review_task_id"],
        tags=tuple(tag for tag in row["tags"].split(",") if tag),
        archived_at=_stamp(row["archived_at"]),
        missing_since=_stamp(row["missing_since"]),
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
    )


@dataclass(frozen=True)
class ScanState:
    """Was die Texterkennung an den Seiten eines PDF gefunden hat (``scan.Scanned`` ohne
    den Text)."""

    pages: int
    scanned: int
    recognized: int
    note: str


@dataclass(frozen=True)
class Found:
    """Ein Treffer der Suche."""

    doc: Doc
    snippet: str
    """Ausschnitt um die erste Fundstelle im Text; leer, wenn nur Name oder Schlagwort passt."""
    source: str


@dataclass(frozen=True)
class SearchQuery:
    terms: tuple[str, ...] = ()
    team: str = ""
    status: str = ""
    kind: str = ""
    """Endung ohne Punkt: md, docx, doc, pdf."""
    tag: str = ""
    owner_id: int | None = None
    archived: bool = False

    @property
    def empty(self) -> bool:
        return not (self.terms or self.status or self.kind or self.tag or self.owner_id is not None)


SNIPPET_BEFORE = 60
SNIPPET_AFTER = 140
MAX_RESULTS = 100


def snippet_of(text: str, terms: Sequence[str]) -> str:
    """Ausschnitt um die früheste Fundstelle eines der Wörter."""
    low = text.lower()
    places = [at for at in (low.find(term.lower()) for term in terms) if at >= 0]
    if not places:
        return ""
    start = max(0, min(places) - SNIPPET_BEFORE)
    end = min(len(text), min(places) + SNIPPET_AFTER)
    return ("… " if start else "") + text[start:end].strip() + (" …" if end < len(text) else "")


@dataclass(frozen=True)
class SyncResult:
    added: int = 0
    moved: int = 0
    changed: int = 0
    missing: int = 0


class DocRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    # --- Lesen ---------------------------------------------------------------------------

    def get(self, doc_id: int) -> Doc | None:
        with self._db.connect() as conn:
            row = conn.execute(_SELECT + " WHERE d.id = ?", (doc_id,)).fetchone()
        return _doc(row) if row else None

    def by_path(self, path: str) -> Doc | None:
        with self._db.connect() as conn:
            row = conn.execute(
                _SELECT + " WHERE d.path = ? COLLATE NOCASE AND d.missing_since IS NULL"
                " ORDER BY d.id LIMIT 1",
                (path,),
            ).fetchone()
        return _doc(row) if row else None

    def of_team(self, team: str, *, with_missing: bool = False) -> list[Doc]:
        where = "" if with_missing else " AND d.missing_since IS NULL"
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT
                + " WHERE d.team = ? COLLATE NOCASE"
                + where
                + " ORDER BY d.path COLLATE NOCASE",
                (team,),
            ).fetchall()
        return [_doc(row) for row in rows]

    def recent(self, team: str = "", limit: int = 10) -> list[Doc]:
        """Zuletzt geänderte Dokumente, die es gibt und die nicht archiviert sind."""
        where = " AND d.team = ? COLLATE NOCASE" if team else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT
                + " WHERE d.missing_since IS NULL AND d.archived_at IS NULL"
                + where
                + " ORDER BY d.modified_at DESC, d.id DESC LIMIT ?",
                (*((team,) if team else ()), limit),
            ).fetchall()
        return [_doc(row) for row in rows]

    def referring(self, kind: str, target_id: int) -> list[Doc]:
        """Dokumente, deren Text auf diesen Eintrag verweist."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT + " WHERE d.missing_since IS NULL AND d.archived_at IS NULL"
                " AND d.id IN (SELECT doc_id FROM"
                " doc_links WHERE kind = ? AND target_id = ?)"
                " ORDER BY d.title COLLATE NOCASE LIMIT 200",
                (kind, target_id),
            ).fetchall()
        return [_doc(row) for row in rows]

    def referring_any(self, refs: Sequence[tuple[str, int]]) -> list[Doc]:
        """Wie ``referring``, für mehrere Einträge zugleich (Seiten der anderen Anwendungen)."""
        found: dict[int, Doc] = {}
        for kind, target_id in refs:
            for doc in self.referring(kind, target_id):
                found.setdefault(doc.id, doc)
        return sorted(found.values(), key=lambda doc: doc.title.casefold())

    @teamscope.unrestricted()
    def referenced(self, kinds: Sequence[str]) -> frozenset[tuple[str, int]]:
        """Einträge dieser Arten, auf die ein Dokument verweist; aus allen Teams, denn genannt
        wird kein Dokument."""
        marks = ", ".join("?" for _ in kinds)
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT l.kind, l.target_id FROM doc_links l"  # noqa: S608 - nur Platzhalter
                " JOIN docs d ON d.id = l.doc_id WHERE d.missing_since IS NULL"
                f" AND d.archived_at IS NULL AND l.kind IN ({marks})",
                tuple(kinds),
            ).fetchall()
        return frozenset((row["kind"], row["target_id"]) for row in rows)

    @teamscope.unrestricted()
    def pages_in(self, folder: str) -> frozenset[str]:
        """Namen (klein, ohne Endung) der Dokumente ``<Team>/<folder>/<Name>.md`` aller Teams."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT path FROM docs WHERE missing_since IS NULL AND archived_at IS NULL"
            ).fetchall()
        found = set()
        for row in rows:
            parts = row["path"].casefold().split("/")
            if len(parts) == 3 and parts[1] == folder.casefold() and parts[2].endswith(".md"):
                found.add(parts[2].removesuffix(".md"))
        return frozenset(found)

    def tagged(self, tag: str) -> list[Doc]:
        """Dokumente mit diesem Schlagwort, quer über die Ordner."""
        wanted = tag.casefold()
        return [doc for doc in self._where("d.tags <> ''") if wanted in map(str.casefold, doc.tags)]

    def tags(self) -> list[tuple[str, int]]:
        """Alle vergebenen Schlagwörter mit Anzahl der Dokumente."""
        names: dict[str, str] = {}
        counts: Counter[str] = Counter()
        for doc in self._where("d.tags <> ''"):
            for tag in doc.tags:
                names.setdefault(tag.casefold(), tag)
                counts[tag.casefold()] += 1
        return [(names[key], counts[key]) for key in sorted(names)]

    def archived(self) -> list[Doc]:
        return self._where("d.archived_at IS NOT NULL", archived=True)

    def archived_paths(self, team: str) -> set[str]:
        """Pfade der archivierten Dokumente eines Sachgebiets, klein geschrieben."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT path FROM docs WHERE team = ? COLLATE NOCASE AND archived_at IS NOT NULL"
                " AND missing_since IS NULL",
                (team,),
            ).fetchall()
        return {row["path"].casefold() for row in rows}

    def _where(self, condition: str, *, archived: bool = False) -> list[Doc]:
        state = "" if archived else " AND d.archived_at IS NULL"
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT
                + " WHERE d.missing_since IS NULL"
                + state
                + " AND "
                + condition
                + " ORDER BY d.title COLLATE NOCASE LIMIT 2000"
            ).fetchall()
        return [_doc(row) for row in rows]

    def folder_settings(self, parts: tuple[str, ...]) -> FolderSettings:
        """Was für diesen Ordner gilt: je Angabe die des nächsten Ordners nach oben, der
        eine hat."""
        paths = ["/".join(parts[:depth]) for depth in range(len(parts), 0, -1)]
        if not paths:
            return FolderSettings()
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT path, template, review_months, approval FROM doc_folders"
                " WHERE team = ? COLLATE NOCASE",
                (parts[0],),
            ).fetchall()
        by_path = {row["path"].casefold(): row for row in rows}
        template = ""
        months: int | None = None
        approval: bool | None = None
        for path in paths:
            row = by_path.get(path.casefold())
            if row is None:
                continue
            template = template or row["template"]
            months = months if months is not None else row["review_months"]
            if approval is None and row["approval"] is not None:
                approval = bool(row["approval"])
        return FolderSettings(template, months, approval)

    def own_folder_settings(self, parts: tuple[str, ...]) -> FolderSettings:
        """Nur die eigenen Angaben dieses Ordners."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT template, review_months, approval FROM doc_folders WHERE path = ?",
                ("/".join(parts),),
            ).fetchone()
        if row is None:
            return FolderSettings()
        return FolderSettings(
            row["template"],
            row["review_months"],
            None if row["approval"] is None else bool(row["approval"]),
        )

    # --- Suche ---------------------------------------------------------------------------

    def pending_texts(self, limit: int, rules: int) -> list[Doc]:
        """Dokumente, deren Text für die Suche oder deren Prüfung „maschinenlesbar“ fehlt oder
        zu einem älteren Stand gehört (der Datei oder, bei der Prüfung, der Regeln)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT  # noqa: S608 - feste Bausteine, Werte als Platzhalter
                + " WHERE d.missing_since IS NULL AND d.digest <> '' AND (NOT EXISTS"
                " (SELECT 1 FROM doc_texts t WHERE t.doc_id = d.id AND t.digest = d.digest)"
                " OR NOT EXISTS (SELECT 1 FROM doc_readability r WHERE r.doc_id = d.id"
                " AND r.digest = d.digest AND r.rules = ?))"
                " ORDER BY d.size, d.id LIMIT ?",
                (rules, limit),
            ).fetchall()
        return [_doc(row) for row in rows]

    def set_readability(self, doc: Doc, rules: int, findings: str, now: datetime) -> None:
        """Die Befunde zum Inhalt dieses Stands der Datei (``readability.dump``)."""
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO doc_readability (doc_id, digest, rules, findings, checked_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (doc_id) DO UPDATE SET digest = excluded.digest,"
                " rules = excluded.rules, findings = excluded.findings,"
                " checked_at = excluded.checked_at",
                (doc.id, doc.digest, rules, findings, to_db_timestamp(now)),
            )

    def findings(
        self, rules: int, team: str = "", doc_id: int | None = None
    ) -> list[tuple[Doc, str | None]]:
        """Dokumente (nicht archiviert, Datei vorhanden) mit den gespeicherten Befunden zum
        Inhalt; None, solange der heutige Stand der Datei nicht geprüft ist."""
        where = ""
        values: list[object] = [rules]
        if team:
            where += " AND d.team = ? COLLATE NOCASE"
            values.append(team)
        if doc_id is not None:
            where += " AND d.id = ?"
            values.append(doc_id)
        state = "" if doc_id is not None else " AND d.archived_at IS NULL"
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT_FINDINGS
                + " LEFT JOIN doc_readability r ON r.doc_id = d.id AND r.digest = d.digest"
                " AND r.rules = ? WHERE d.missing_since IS NULL"
                + state
                + where
                + " ORDER BY d.path COLLATE NOCASE LIMIT 2000",
                values,
            ).fetchall()
        return [(_doc(row), row["findings"]) for row in rows]

    def set_text(
        self, doc: Doc, source: str, text: str, folded: str, problem: str, now: datetime
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO doc_texts (doc_id, digest, source, text, folded, problem,"
                " extracted_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (doc_id) DO UPDATE SET digest = excluded.digest,"
                " source = excluded.source, text = excluded.text, folded = excluded.folded,"
                " problem = excluded.problem, extracted_at = excluded.extracted_at",
                (doc.id, doc.digest, source, text, folded, problem, to_db_timestamp(now)),
            )

    def text_of(self, doc: Doc) -> tuple[str, str, str] | None:
        """(Text, Vermerk, Quelle) zum heutigen Stand der Datei, wie ihn Suche und Prüfung
        sehen; None, solange der Stand noch nicht gelesen ist."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT text, problem, source FROM doc_texts WHERE doc_id = ? AND digest = ?",
                (doc.id, doc.digest),
            ).fetchone()
        return None if row is None else (row["text"], row["problem"], row["source"])

    # --- Texterkennung für gescannte PDF (scan.py) ---------------------------------------

    def pending_scans(self, version: int, limit: int) -> list[Doc]:
        """PDF, deren heutigen Stand die Texterkennung noch nicht durchgesehen hat (oder nur
        mit einem älteren Stand des Lesers); die kleinsten zuerst."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT  # noqa: S608 - feste Bausteine, Werte als Platzhalter
                + " JOIN doc_texts t ON t.doc_id = d.id AND t.digest = d.digest"
                " AND t.source IN ('pdf', 'pdf-ocr')"
                " WHERE d.missing_since IS NULL AND d.digest <> '' AND NOT EXISTS"
                " (SELECT 1 FROM doc_scans s WHERE s.doc_id = d.id AND s.digest = d.digest"
                " AND s.version = ?) ORDER BY d.size, d.id LIMIT ?",
                (version, limit),
            ).fetchall()
        return [_doc(row) for row in rows]

    def set_scan(self, doc: Doc, version: int, state: ScanState, now: datetime) -> None:
        """Merkt, was die Texterkennung an diesem Stand der Datei gefunden hat."""
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO doc_scans (doc_id, digest, version, pages, scanned, recognized,"
                " note, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (doc_id) DO UPDATE SET digest = excluded.digest,"
                " version = excluded.version, pages = excluded.pages,"
                " scanned = excluded.scanned, recognized = excluded.recognized,"
                " note = excluded.note, checked_at = excluded.checked_at",
                (
                    doc.id,
                    doc.digest,
                    version,
                    state.pages,
                    state.scanned,
                    state.recognized,
                    state.note,
                    to_db_timestamp(now),
                ),
            )

    def scan_of(self, doc: Doc) -> ScanState | None:
        """Was die Texterkennung am heutigen Stand der Datei gefunden hat; None, solange
        sie ihn nicht durchgesehen hat."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT pages, scanned, recognized, note FROM doc_scans"
                " WHERE doc_id = ? AND digest = ?",
                (doc.id, doc.digest),
            ).fetchone()
        if row is None:
            return None
        return ScanState(row["pages"], row["scanned"], row["recognized"], row["note"])

    def text_problems(self) -> list[tuple[Doc, str]]:
        """Dokumente, deren Inhalt die Suche nicht kennt, mit dem Grund."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT_PROBLEM + " JOIN doc_texts t ON t.doc_id = d.id AND t.problem <> ''"
                " WHERE d.missing_since IS NULL AND d.archived_at IS NULL"
                " ORDER BY d.path COLLATE NOCASE LIMIT 500"
            ).fetchall()
        return [(_doc(row), row["problem"]) for row in rows]

    def search(self, query: SearchQuery) -> list[Found]:
        """Alle Wörter müssen vorkommen: im Text, im Namen, im Pfad oder in den Schlagwörtern."""
        clauses = ["d.missing_since IS NULL"]
        values: list[object] = []
        if not query.archived:
            clauses.append("d.archived_at IS NULL")
        for term in query.terms:
            like = (
                "%" + term.casefold().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            )
            clauses.append(
                "(COALESCE(t.folded, '') LIKE ? ESCAPE '!' OR d.folded_name LIKE ? ESCAPE '!')"
            )
            values += [like, like]
        if query.team:
            clauses.append("d.team = ? COLLATE NOCASE")
            values.append(query.team)
        if query.status:
            clauses.append("d.status = ?")
            values.append(query.status)
        if query.kind:
            clauses.append("d.path LIKE ? ESCAPE '!'")
            values.append("%." + "".join(c for c in query.kind if c.isalnum()))
        if query.owner_id is not None:
            clauses.append("d.owner_id = ?")
            values.append(query.owner_id)
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT_TEXT
                + " LEFT JOIN doc_texts t ON t.doc_id = d.id WHERE "
                + " AND ".join(clauses)
                + " ORDER BY d.title COLLATE NOCASE LIMIT 2000",
                values,
            ).fetchall()
        found: list[Found] = []
        wanted = query.tag.casefold()
        for row in rows:
            doc = _doc(row)
            if wanted and wanted not in map(str.casefold, doc.tags):
                continue
            found.append(
                Found(doc, snippet_of(row["body"] or "", query.terms), row["source"] or "")
            )
            if len(found) >= MAX_RESULTS:
                break
        return found

    # --- Prüfung und Pflege --------------------------------------------------------------

    def people(self, app_id: str) -> list[Person]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, username, display_name, role,"  # noqa: S608 - fester Ausdruck
                f" {restricted_sql('users')} AS teams_restricted FROM users"
                " WHERE disabled_at IS NULL AND (role = ? OR id IN (SELECT user_id FROM"
                " user_app_roles WHERE app = ?))"
                " ORDER BY COALESCE(NULLIF(display_name, ''), username) COLLATE NOCASE",
                (ROLE_ADMIN, app_id),
            ).fetchall()
            teams: dict[int, list[str]] = {}
            for row in conn.execute("SELECT user_id, team FROM user_teams ORDER BY team"):
                teams.setdefault(row["user_id"], []).append(row["team"])
        return [
            Person(
                row["id"],
                row["username"],
                row["display_name"] or row["username"],
                tuple(teams.get(row["id"], ())),
                row["role"] == ROLE_ADMIN or not row["teams_restricted"],
            )
            for row in rows
        ]

    def lead_ids(self, team: str) -> list[int]:
        """Benutzer, die das Sachgebiet leiten (Verwaltung → Benutzer, Haken „Leitung“)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT user_id FROM user_teams WHERE team = ? COLLATE NOCASE AND leads = 1"
                " ORDER BY user_id",
                (team,),
            ).fetchall()
        return [row["user_id"] for row in rows]

    def unassigned(self, team: str = "") -> list[Doc]:
        """„Noch zuzuordnen“: ohne zuständige Person oder ohne Datum."""
        return self._care("(d.owner_id IS NULL OR d.review_until IS NULL)", team)

    def due(self, until: date, team: str = "", after: date | None = None) -> list[Doc]:
        """Dokumente mit „geprüft bis“ bis ``until`` (und nach ``after``), früheste zuerst."""
        condition = "d.review_until IS NOT NULL AND d.review_until <= ?"
        values: list[object] = [until.isoformat()]
        if after is not None:
            condition += " AND d.review_until > ?"
            values.append(after.isoformat())
        return self._care(condition, team, values, order="d.review_until, d.title COLLATE NOCASE")

    def missing(self, team: str = "") -> list[Doc]:
        """Dokumente, deren Datei fehlt (verschoben und geändert, gelöscht, umbenannt)."""
        return self._care("1 = 1", team, state=" WHERE d.missing_since IS NOT NULL")

    def lost(self, since: datetime) -> list[Doc]:
        """Dokumente, deren Datei seit ``since`` oder länger fehlt und für die es noch keine
        Aufgaben gibt (seit 3.65.0, ``followups.py``)."""
        return self._care(
            "d.missing_since <= ? AND d.gone_task_at IS NULL",
            "",
            [to_db_timestamp(since)],
            state=" WHERE d.missing_since IS NOT NULL",
        )

    def note_lost(self, doc_id: int, now: datetime) -> None:
        """Die Aufgaben zum fehlenden Dokument sind angelegt."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE docs SET gone_task_at = ? WHERE id = ?", (to_db_timestamp(now), doc_id)
            )

    def broken_links(self, team: str = "") -> list[tuple[Doc, str]]:
        """(Dokument, Verweis ohne ``#``): Dokumente und Dateien im Git, die es nicht mehr gibt.
        Eine Datei, die der Leser nicht sehen darf, zählt nicht dazu (``main.git_files``)."""
        where = " AND d.team = ? COLLATE NOCASE" if team else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT_BROKEN  # noqa: S608 - feste Bausteine, Werte als Platzhalter
                + " JOIN doc_links l ON l.doc_id = d.id"
                " WHERE d.missing_since IS NULL AND d.archived_at IS NULL"
                " AND ((l.kind = 'docs' AND l.target_id NOT IN"
                " (SELECT id FROM docs WHERE missing_since IS NULL))"
                " OR (l.kind = 'git/files' AND l.target_id NOT IN"
                " (SELECT id FROM main.git_files WHERE gone_at IS NULL)))"
                + where
                + " ORDER BY d.title COLLATE NOCASE LIMIT 500",
                (team,) if team else (),
            ).fetchall()
        return [(_doc(row), row["broken"]) for row in rows]

    def _care(
        self,
        condition: str,
        team: str,
        values: Sequence[object] = (),
        *,
        order: str = "d.path COLLATE NOCASE",
        state: str = " WHERE d.missing_since IS NULL AND d.archived_at IS NULL",
    ) -> list[Doc]:
        where = " AND d.team = ? COLLATE NOCASE" if team else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                _SELECT
                + state
                + " AND "
                + condition
                + where
                + " ORDER BY "
                + order
                + " LIMIT 2000",
                (*values, *((team,) if team else ())),
            ).fetchall()
        return [_doc(row) for row in rows]

    def reminders(self, until: date) -> list[Doc]:
        """Dokumente, deren Prüfung bis ``until`` fällig ist und die noch keine Aufgabe haben."""
        return self._care(
            "d.owner_id IS NOT NULL AND d.review_until IS NOT NULL AND d.review_until <= ?"
            " AND d.review_task_id IS NULL",
            "",
            [until.isoformat()],
        )

    def comments(self, doc_id: int) -> dict[str, str]:
        """Änderungskommentar je Versionsdatei."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, comment FROM doc_versions WHERE doc_id = ?", (doc_id,)
            ).fetchall()
        return {row["name"]: row["comment"] for row in rows if row["comment"]}

    # --- Schreiben -----------------------------------------------------------------------

    def note_version(
        self, doc_id: int, name: str, author: str, comment: str, now: datetime
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO doc_versions (doc_id, name, author, comment, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (doc_id, name, author, comment, to_db_timestamp(now)),
            )

    def assign(
        self, doc_ids: Sequence[int], owner_id: int, until: date, now: datetime
    ) -> list[int]:
        """Zuständige Person und „geprüft bis“ setzen. Ändert sich eins von beiden, verliert
        das Dokument seine Aufgabe zur Prüfung; die Nummern dieser Aufgaben kommen zurück,
        damit der Aufrufer sie schließt."""
        stale: list[int] = []
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            for doc_id in doc_ids:
                row = conn.execute(
                    "SELECT owner_id, review_until, review_task_id FROM docs WHERE id = ?",
                    (doc_id,),
                ).fetchone()
                if row is None:
                    continue
                same = row["owner_id"] == owner_id and row["review_until"] == until.isoformat()
                if not same and row["review_task_id"] is not None:
                    stale.append(row["review_task_id"])
                conn.execute(
                    "UPDATE docs SET owner_id = ?, review_until = ?, updated_at = ?,"
                    " review_task_id = CASE WHEN ? THEN review_task_id ELSE NULL END"
                    " WHERE id = ?",
                    (owner_id, until.isoformat(), stamp, int(same), doc_id),
                )
        return stale

    def set_status(self, doc_id: int, status: str, now: datetime) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE docs SET status = ?, updated_at = ? WHERE id = ?",
                (status, to_db_timestamp(now), doc_id),
            )

    def confirm(self, doc_id: int, by: str, until: date | None, now: datetime) -> int | None:
        """„Geprüft“: Status, wer und wann; mit ``until`` beginnt die nächste Frist. Liefert
        die Aufgabe zur bisherigen Frist, falls es eine gab."""
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            row = conn.execute("SELECT review_task_id FROM docs WHERE id = ?", (doc_id,)).fetchone()
            conn.execute(
                "UPDATE docs SET status = ?, reviewed_at = ?, reviewed_by = ?, updated_at = ?"
                " WHERE id = ?",
                (STATUS_CHECKED, stamp, by, stamp, doc_id),
            )
            if until is None:
                return None
            conn.execute(
                "UPDATE docs SET review_until = ?, review_task_id = NULL WHERE id = ?",
                (until.isoformat(), doc_id),
            )
        return row["review_task_id"] if row else None

    def note_task(self, doc_id: int, task_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("UPDATE docs SET review_task_id = ? WHERE id = ?", (task_id, doc_id))

    def set_tags(self, doc_id: int, tags: Sequence[str], now: datetime) -> None:
        with self._db.transaction() as conn:
            row = conn.execute("SELECT path, title FROM docs WHERE id = ?", (doc_id,)).fetchone()
            if row is None:
                return
            joined = ",".join(tags)
            conn.execute(
                "UPDATE docs SET tags = ?, folded_name = ?, updated_at = ? WHERE id = ?",
                (
                    joined,
                    name_fold(row["path"], row["title"], joined),
                    to_db_timestamp(now),
                    doc_id,
                ),
            )

    def set_archived(self, doc_id: int, on: bool, now: datetime) -> None:
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE docs SET archived_at = ?, updated_at = ? WHERE id = ?",
                (stamp if on else None, stamp, doc_id),
            )

    def set_folder(
        self, parts: tuple[str, ...], settings: FolderSettings, by: str, now: datetime
    ) -> None:
        """Eigene Angaben eines Ordners setzen; ohne jede Angabe verschwindet die Zeile."""
        path = "/".join(parts)
        approval = None if settings.approval is None else int(settings.approval)
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM doc_folders WHERE path = ?", (path,))
            if settings.template or settings.review_months is not None or approval is not None:
                conn.execute(
                    "INSERT INTO doc_folders (team, path, template, review_months, approval,"
                    " updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        parts[0],
                        path,
                        settings.template,
                        settings.review_months,
                        approval,
                        by,
                        to_db_timestamp(now),
                    ),
                )

    def sync(
        self,
        team: str,
        files: Sequence[Entry],
        digest: Callable[[Entry], str],
        text: Callable[[Entry], str | None],
        now: datetime,
    ) -> SyncResult:
        """Gleicht die Tabelle eines Sachgebiets mit den Dateien ab.

        ``files`` sind die Dokumente des Sachgebiets, ``digest`` liest die Prüfsumme einer
        Datei, ``text`` den Text eines Markdown-Dokuments (None, wenn nicht lesbar). Gelesen
        werden nur Dateien, deren Größe oder Änderungszeit von der Tabelle abweicht.
        """
        stamp = to_db_timestamp(now)
        added = moved = changed = 0
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT id, path, digest, size, modified_at, missing_since, tags FROM docs"
                " WHERE team = ? COLLATE NOCASE ORDER BY id",
                (team,),
            ).fetchall()
            present = {r["path"].casefold(): r for r in rows if r["missing_since"] is None}
            seen: set[int] = set()
            fresh: list[Entry] = []
            for entry in files:
                row = present.get(entry.rel.casefold())
                modified = to_db_timestamp(entry.modified) if entry.modified else None
                if row is None:
                    fresh.append(entry)
                    continue
                seen.add(row["id"])
                if row["size"] == entry.size and row["modified_at"] == modified:
                    continue
                value = digest(entry)
                conn.execute(
                    "UPDATE docs SET digest = ?, size = ?, modified_at = ?, updated_at = ?"
                    " WHERE id = ?",
                    (value, entry.size, modified, stamp, row["id"]),
                )
                if value != row["digest"]:
                    changed += 1
                    # Geprüft war der alte Inhalt (Konzept, „Status“).
                    conn.execute(
                        "UPDATE docs SET status = ? WHERE id = ? AND status = ?",
                        (STATUS_UNCHECKED, row["id"], STATUS_CHECKED),
                    )
                    self._relink(conn, row["id"], entry, text)
            # Wer an seinem Pfad fehlt, kann unter neuem Pfad wieder auftauchen: zuerst die
            # eben verschwundenen, dann die schon länger fehlenden.
            lost = [r for r in rows if r["id"] not in seen]
            lost.sort(key=lambda r: (r["missing_since"] is not None, r["id"]))
            taken: set[int] = set()
            for entry in fresh:
                value = digest(entry)
                modified = to_db_timestamp(entry.modified) if entry.modified else None
                same_path = [
                    r
                    for r in lost
                    if r["id"] not in taken and r["path"].casefold() == entry.rel.casefold()
                ]
                same_content = [
                    r for r in lost if r["id"] not in taken and value and r["digest"] == value
                ]
                # Derselbe Inhalt an mehreren verschwundenen Stellen (Kopien): nicht raten.
                match = (
                    same_path[0]
                    if same_path
                    else (same_content[0] if len(same_content) == 1 and entry.size else None)
                )
                if match is not None:
                    taken.add(match["id"])
                    moved += match["path"].casefold() != entry.rel.casefold()
                    conn.execute(
                        "UPDATE docs SET path = ?, title = ?, digest = ?, size = ?,"
                        " modified_at = ?, missing_since = NULL, gone_task_at = NULL,"
                        " updated_at = ?, folded_name = ? WHERE id = ?",
                        (
                            entry.rel,
                            title_of(entry.name),
                            value,
                            entry.size,
                            modified,
                            stamp,
                            name_fold(entry.rel, title_of(entry.name), match["tags"]),
                            match["id"],
                        ),
                    )
                    if value != match["digest"]:
                        self._relink(conn, match["id"], entry, text)
                    continue
                cursor = conn.execute(
                    "INSERT INTO docs (team, path, title, digest, size, modified_at,"
                    " created_at, updated_at, folded_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        team,
                        entry.rel,
                        title_of(entry.name),
                        value,
                        entry.size,
                        modified,
                        stamp,
                        stamp,
                        name_fold(entry.rel, title_of(entry.name)),
                    ),
                )
                added += 1
                self._relink(conn, inserted_id(cursor), entry, text)
            gone = [r["id"] for r in lost if r["id"] not in taken and r["missing_since"] is None]
            conn.executemany(
                "UPDATE docs SET missing_since = ?, updated_at = ? WHERE id = ?",
                [(stamp, stamp, doc_id) for doc_id in gone],
            )
        return SyncResult(added, moved, changed, len(gone))

    @staticmethod
    def _relink(
        conn: sqlite3.Connection,
        doc_id: int,
        entry: Entry,
        text: Callable[[Entry], str | None],
    ) -> None:
        """``doc_links`` aus dem Text eines Markdown-Dokuments neu berechnen."""
        conn.execute("DELETE FROM doc_links WHERE doc_id = ?", (doc_id,))
        if not entry.is_markdown:
            return
        body = text(entry)
        if body is None:
            return
        conn.executemany(
            "INSERT OR IGNORE INTO doc_links (doc_id, kind, target_id) VALUES (?, ?, ?)",
            [(doc_id, ref.prefix, ref.id) for ref in parse(body)],
        )
        link_files(conn, doc_id)
