"""``#``-Verweise der Anwendung Aufgaben auf Einträge anderer Anwendungen (seit 3.47.0).

„Verweise per #“: In Titel, Beschreibung und
Kommentaren einer Aufgabe steht ein Verweis als Text, z. B. ``#systems/12``. Angezeigt wird er als
Link mit dem Namen des Eintrags. Wer die Ziel-Anwendung nicht öffnen darf, wessen Einschränkung
nach Sachgebiet den Eintrag verbirgt oder wenn es den Eintrag nicht mehr gibt, sieht nur den Text,
ohne Namen und ohne Link.

Das Modul gehört zu keiner Anwendung: Aufgaben lesen hier Namen aus den Tabellen der anderen, und
die anderen zeigen hierüber „Aufgaben, die hierauf verweisen“ (``Backlinks``), ohne einander zu
importieren. Die Einschränkung nach Sachgebiet bringt jede Verbindung mit (``teamscope``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol

from fastapi import Request
from markupsafe import Markup, escape

from .config import (
    AD_APP,
    ADWATCH_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    FIREWALL_APP,
    GIT_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SAPPACKAGES_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    VULNERABILITIES_APP,
)
from .db import Database
from .portalsearch import Hit, find, kinds
from .repository import ROLE_ADMIN, ROLE_USER
from .scope import SESSION_SCOPE_KEY
from .ui.kit import sees

MAX_SUGGESTIONS = 8
MAX_QUERY = 100


@dataclass(frozen=True)
class Target:
    """Eine Art von Eintrag, auf die eine Aufgabe verweisen kann."""

    prefix: str
    """Teil des Verweises zwischen ``#`` und der Nummer; wo möglich der Pfad der Seite."""
    app: str
    label: str
    table: str
    id_column: str
    name_sql: str
    href: str
    """Adresse der Seite mit ``{id}`` bzw. ``{parent}`` (zweite Spalte von ``extra_sql``)."""
    extra_sql: str = "NULL"
    aliases: tuple[str, ...] = ()


TASKS_PREFIX = "tasks"

TARGETS: tuple[Target, ...] = (
    Target(
        "systems",
        SYSTEMS_APP,
        "Server",
        "systems",
        "id",
        "name",
        "/systems/systems/{id}",
        aliases=("systems/systems",),
    ),
    Target(
        "certmanager/certificates",
        CERTIFICATES_APP,
        "Zertifikat",
        "certificates",
        "id",
        "COALESCE(NULLIF(common_name, ''), NULLIF(label, ''), 'Zertifikat ' || id)",
        "/certmanager/certificates/{id}",
    ),
    Target(
        "licenses/licenses",
        LICENSES_APP,
        "Lizenz",
        "licenses",
        "id",
        "product",
        "/licenses/licenses/{id}",
    ),
    Target(
        "licenses/pools",
        LICENSES_APP,
        "Lizenzpool",
        "license_pools",
        "id",
        "name",
        "/licenses/pools/{id}",
    ),
    Target(
        "licenses/credentials",
        LICENSES_APP,
        "Zugang",
        "credentials",
        "id",
        "name",
        "/licenses/credentials/{id}",
    ),
    Target(
        "firewall/servers",
        FIREWALL_APP,
        "Firewall-Server",
        "servers",
        "id",
        "name",
        "/firewall/servers/{id}",
    ),
    # Eine Regel hat keine eigene Seite; der Verweis führt zu den Regeln ihres Servers.
    Target(
        "firewall/rules",
        FIREWALL_APP,
        "Firewall-Regel",
        "firewall_rules f JOIN servers s ON s.id = f.server_id",
        "f.id",
        "s.name || ' ↔ ' || f.peer || CASE WHEN f.ports <> '' THEN ' (' ||"
        " trim(f.protocol || ' ' || f.ports) || ')' ELSE '' END",
        "/firewall/servers/{parent}#rules",
        extra_sql="f.server_id",
    ),
    Target(
        "software/products",
        SOFTWARE_APP,
        "Software-Produkt",
        "software_products",
        "id",
        "name",
        "/software/products/{id}",
    ),
    Target("tasks", TASKS_APP, "Aufgabe", "tasks", "id", "title", "/tasks/{id}"),
    # Seit 3.52.0: Dokumente; die Nummer bleibt beim Umbenennen der Datei.
    Target("docs", DOCS_APP, "Dokument", "docs", "id", "title", "/docs/{id}"),
    # Seit 3.56.0: Git-Repositories; die Seite führt über den Namen, der Verweis über die Nummer.
    Target(
        "git",
        GIT_APP,
        "Git-Repository",
        "git_repos",
        "id",
        "name",
        "/git/r/{parent}/",
        extra_sql="name",
    ),
    # Seit 3.57.0: Merge Requests über ihre Nummer im Portal (nicht die je Repository, die mit
    # „!“ in der Liste steht: ein Verweis muss ohne Repository eindeutig sein).
    Target(
        "git/mr",
        GIT_APP,
        "Merge Request",
        "git_merge_requests m JOIN git_repos r ON r.id = m.repo_id",
        "m.id",
        "r.name || ' !' || m.number || ' ' || m.title",
        "/git/r/{parent}",
        extra_sql="r.name || '/merge_requests/' || m.number",
    ),
    # Dateien auf main (git/files.py). Die Seite unter der Nummer leitet zur Datei weiter: Der Pfad
    # ändert sich beim Umbenennen und müsste für eine Adresse maskiert werden.
    Target(
        "git/files",
        GIT_APP,
        "Git-Datei",
        "git_files f JOIN git_repos r ON r.id = f.repo_id",
        "f.id",
        "r.name || '/' || f.path || CASE WHEN f.gone_at IS NULL THEN '' ELSE ' (gelöscht)' END",
        "/git/files/{id}",
    ),
    # Seit 3.57.0: SAP-Systeme über ihre Nummer, die Seite führt über die SID.
    Target(
        "sap",
        SAP_APP,
        "SAP-System",
        "sap_systems",
        "id",
        "sid",
        "/sap/systems/{parent}",
        extra_sql="sid",
    ),
    # Seit 3.57.0: Hosts und Schwachstellen (Plugins) aus Tenable; ein Plugin über seine
    # Tenable-Nummer, wie in der Adresse seiner Seite.
    Target(
        "vulnerabilities/hosts",
        VULNERABILITIES_APP,
        "Host (Schwachstellen)",
        "vuln_hosts",
        "id",
        "COALESCE(NULLIF(name, ''), NULLIF(dns_name, ''), ip)",
        "/vulnerabilities/hosts/{id}",
    ),
    Target(
        "vulnerabilities/plugins",
        VULNERABILITIES_APP,
        "Schwachstelle",
        "vuln_plugins",
        "plugin_id",
        "name",
        "/vulnerabilities/plugins/{id}",
    ),
    # Gemeldete Prüfungen des Monitorings (Meldungen von Skripten per API).
    Target(
        "monitoring/push",
        MONITORING_APP,
        "Gemeldete Prüfung",
        "push_checks",
        "id",
        "name",
        "/monitoring/push/{id}",
    ),
    # Beobachtete Gruppen des AD-Gruppen-Wächters; die Seite sieht nur die Rolle „Benutzer“.
    Target(
        "adwatch/gruppen",
        ADWATCH_APP,
        "Beobachtete AD-Gruppe",
        "adwatch_groups",
        "id",
        "name || '@' || domain",
        "/adwatch/gruppen/{id}",
    ),
    # Gruppen aus der Auswahl der AD-Berechtigungen. Eine Gruppe hat keine eigene Seite; der
    # Verweis öffnet das Auftragsformular mit Mandant, Applikation und Gruppe.
    Target(
        "adperm/groups",
        AD_APP,
        "AD-Gruppe (Berechtigungen)",
        "ad_groups g JOIN ad_applications a ON a.id = g.application_id",
        "g.id",
        "g.name",
        "/adperm/?{parent}",
        extra_sql="'tenant=' || a.tenant_id || '&application=' || a.id || '&group=' || g.id",
    ),
    # Punkte der Checklisten der SAP Package Bereitstellung.
    Target(
        "sappackages",
        SAPPACKAGES_APP,
        "SAP-Package-Punkt",
        "sap_package_items",
        "id",
        "title",
        "/sappackages/{id}",
    ),
)
_BY_PREFIX = {target.prefix: target for target in TARGETS}
_CANONICAL = {
    **{target.prefix: target.prefix for target in TARGETS},
    **{alias: target.prefix for target in TARGETS for alias in target.aliases},
}
# Längere Präfixe zuerst (``systems/systems`` vor ``systems``). Kein Verweis mitten im Wort, in
# einer Adresse (…/seite#systems/12) oder mit weiterem Pfad dahinter.
_TOKEN = re.compile(
    r"(?<![\w/&#])#("
    + "|".join(re.escape(prefix) for prefix in sorted(_CANONICAL, key=len, reverse=True))
    + r")/([0-9]{1,9})(?![\w/])"
)
_BARE = re.compile(r"(?<![\w/&#])#([0-9]{1,9})(?![\w/])")
"""``#12`` allein: in der Anwendung Git ein Verweis auf die Aufgabe 12 (wie Issues in GitLab)."""


@dataclass(frozen=True)
class Ref:
    prefix: str
    """Immer die Hauptform (``systems``, nie ``systems/systems``)."""
    id: int

    @property
    def token(self) -> str:
        return f"#{self.prefix}/{self.id}"

    @property
    def target(self) -> Target:
        return _BY_PREFIX[self.prefix]


@dataclass(frozen=True)
class Resolved:
    name: str
    href: str
    label: str


def _pieces(text: str) -> Iterator[str | tuple[str, Ref]]:
    """Der Text in Stücken: Text bleibt Text, ein Verweis kommt als (Schreibweise, Verweis)."""
    position = 0
    for match in _TOKEN.finditer(text):
        if match.start() > position:
            yield text[position : match.start()]
        yield match.group(0), Ref(_CANONICAL[match.group(1)], int(match.group(2)))
        position = match.end()
    if position < len(text):
        yield text[position:]


def pieces(text: str) -> Iterator[str | tuple[str, Ref]]:
    """Wie ein Text in Text und Verweise zerfällt, für Anwendungen, die den Text selbst
    darstellen (Dokumentation, seit 3.52.0): Text bleibt Text, ein Verweis kommt als
    (Schreibweise, Verweis)."""
    return _pieces(text)


def parse(*texts: str) -> list[Ref]:
    """Die Verweise der Texte, jeder einmal, in der Reihenfolge des ersten Vorkommens."""
    found: dict[Ref, None] = {}
    for text in texts:
        for piece in _pieces(text):
            if not isinstance(piece, str):
                found.setdefault(piece[1])
    return list(found)


def git_pieces(text: str) -> list[str | tuple[str, Ref]]:
    """Wie :func:`pieces`, dazu ``#12`` allein als Aufgabe 12 (Texte der Anwendung Git)."""
    out: list[str | tuple[str, Ref]] = []
    for piece in _pieces(text):
        if not isinstance(piece, str):
            out.append(piece)
            continue
        position = 0
        for match in _BARE.finditer(piece):
            if match.start() > position:
                out.append(piece[position : match.start()])
            out.append((match.group(0), Ref(TASKS_PREFIX, int(match.group(1)))))
            position = match.end()
        if position < len(piece):
            out.append(piece[position:])
    return out


def parse_git(*texts: str) -> list[Ref]:
    """Wie :func:`parse`, dazu ``#12`` allein als Aufgabe 12."""
    found: dict[Ref, None] = {}
    for text in texts:
        for piece in git_pieces(text):
            if not isinstance(piece, str):
                found.setdefault(piece[1])
    return list(found)


def ref_from(raw: str) -> Ref | None:
    """``systems/12`` oder ``#systems/12`` als Verweis, sonst None (Adresse ``?ref=``)."""
    text = raw.strip()
    match = _TOKEN.fullmatch(text if text.startswith("#") else "#" + text)
    return Ref(_CANONICAL[match.group(1)], int(match.group(2))) if match else None


class RefNames:
    """Namen und Adressen der Verweise für einen Benutzer; hält sie für die Dauer einer Seite.

    ``allowed`` sagt, ob der Benutzer eine Anwendung öffnen darf (eingeschaltet und Rolle). Alles
    andere, auch ein Eintrag eines fremden Sachgebiets, bleibt unaufgelöst.
    """

    def __init__(self, database: Database, allowed: Callable[[str], bool]) -> None:
        self._db = database
        self._allowed = allowed
        self._known: dict[Ref, Resolved | None] = {}

    def lookup(self, refs: Iterable[Ref]) -> dict[Ref, Resolved]:
        missing: dict[str, list[int]] = {}
        for ref in refs:
            if ref not in self._known:
                missing.setdefault(ref.prefix, []).append(ref.id)
        for prefix, ids in missing.items():
            target = _BY_PREFIX[prefix]
            for number in ids:
                self._known[Ref(prefix, number)] = None
            if not self._allowed(target.app):
                continue
            marks = ", ".join("?" for _ in ids)
            with self._db.connect() as conn:
                rows = conn.execute(
                    # Namen der Spalten und Tabellen stehen fest oben, nichts aus einer Eingabe.
                    f"SELECT {target.id_column}, {target.name_sql}, {target.extra_sql}"  # noqa: S608
                    f" FROM {target.table} WHERE {target.id_column} IN ({marks})",
                    ids,
                ).fetchall()
            for number, name, parent in rows:
                href = target.href.format(id=number, parent=parent)
                shown = str(name or "")
                if prefix == TASKS_PREFIX:
                    shown = self._inner(shown)
                self._known[Ref(prefix, number)] = Resolved(shown, href, target.label)
        return {ref: found for ref, found in self._known.items() if found is not None}

    def _inner(self, title: str) -> str:
        """Titel einer verwiesenen Aufgabe: Verweise darin als Namen, nach denselben Regeln.

        Nur eine Ebene: Ein Verweis auf eine weitere Aufgabe bleibt Text, damit zwei Aufgaben,
        die aufeinander verweisen, nicht im Kreis laufen."""
        pieces = list(_pieces(title))
        wanted = {
            piece[1]
            for piece in pieces
            if not isinstance(piece, str) and piece[1].prefix != TASKS_PREFIX
        }
        known = self.lookup(wanted)
        out: list[str] = []
        for piece in pieces:
            if isinstance(piece, str):
                out.append(piece)
                continue
            found = known.get(piece[1]) if piece[1] in wanted else None
            out.append(found.name if found and found.name else piece[0])
        return "".join(out)

    def html(self, text: str) -> Markup:
        """Text mit Links: erst alles maskieren, dann nur die aufgelösten Verweise verlinken."""
        pieces = list(_pieces(text))
        known = self.lookup(piece[1] for piece in pieces if not isinstance(piece, str))
        out: list[str] = []
        for piece in pieces:
            if isinstance(piece, str):
                out.append(str(escape(piece)))
                continue
            written, ref = piece
            found = known.get(ref)
            if found is None:
                out.append(str(escape(written)))
            else:
                out.append(
                    f'<a class="task-ref" href="{escape(found.href)}"'
                    f' title="{escape(found.label)} {escape(ref.token)}">'
                    f"{escape(found.name or ref.token)}</a>"
                )
        return Markup("".join(out))  # noqa: S704 - jedes Stück ist oben maskiert

    def plain(self, text: str) -> str:
        """Text mit Namen statt Verweisen, ohne Link (für Titel, die selbst ein Link sind)."""
        pieces = list(_pieces(text))
        known = self.lookup(piece[1] for piece in pieces if not isinstance(piece, str))
        out: list[str] = []
        for piece in pieces:
            if isinstance(piece, str):
                out.append(piece)
            else:
                found = known.get(piece[1])
                out.append(found.name if found and found.name else piece[0])
        return "".join(out)


# --- Verweise aus Notizen anderer Anwendungen (seit 3.57.0) ------------------------------------


@dataclass(frozen=True)
class Source:
    """Ein Feld mit freiem Text außerhalb von Aufgaben und Dokumentation, in dem ``#``-Verweise
    als Link erscheinen und auf dem Ziel als „Weitere Einträge, die hierauf verweisen“ zählen.

    ``prefix`` ist die Art des Eintrags, dem der Text gehört (aus ``TARGETS``); Name, Adresse und
    Rechte kommen von dort. Mit ``system_column`` erscheint ein Firewall-Server, der zu einem
    Server der Anwendung Server / Systeme gehört, als dieser, wenn der Benutzer sie öffnen darf
    (die Notizen pflegt man dort)."""

    prefix: str
    table: str
    columns: tuple[str, ...]
    system_column: str = ""
    id_column: str = "id"
    """Spalte mit der Nummer des Eintrags (bei Kommentaren die des Merge Requests)."""
    bare_tasks: bool = False
    """``#12`` allein zählt als Aufgabe 12 (Anwendung Git)."""


SOURCES: tuple[Source, ...] = (
    Source("firewall/servers", "servers", ("description",), system_column="system_id"),
    Source("firewall/rules", "firewall_rules", ("description",)),
    Source("certmanager/certificates", "certificates", ("notes", "workflow")),
    Source("licenses/licenses", "licenses", ("note",)),
    Source("licenses/pools", "license_pools", ("note",)),
    Source("licenses/credentials", "credentials", ("note",)),
    Source("git/mr", "git_merge_requests", ("title", "description"), bare_tasks=True),
    Source("git/mr", "git_mr_comments", ("body",), id_column="mr_id", bare_tasks=True),
)
COMMIT_LABEL = "Stand (Git)"
"""Stände zählen über die Tabelle ``git_commit_refs``, die beim Push und beim Speichern im
Portal gefüllt wird: Den Verlauf bei jedem Seitenaufruf zu lesen, wäre zu teuer."""
MAX_MENTIONS = 50
"""Höchstens so viele Einträge je Art; viele Notizen auf denselben Eintrag sind selten."""


def _written_forms(prefix: str) -> list[str]:
    return [form for form, canonical in _CANONICAL.items() if canonical == prefix]


def mention_refs(
    database: Database, wanted: Sequence[tuple[str, int]], allowed: Callable[[str], bool]
) -> list[Ref]:
    """Die Einträge (``SOURCES``), deren Notiz auf einen der ``wanted`` verweist, ohne die
    ``wanted`` selbst; in der Reihenfolge der Quellen, ohne Namen. Seit 3.65.0 auch für die
    Aufgaben nach dem Löschen eines Eintrags (``followups``)."""
    refs = {Ref(prefix, number) for prefix, number in wanted if prefix in _BY_PREFIX}
    patterns = [f"%#{form}/{ref.id}%" for ref in refs for form in _written_forms(ref.prefix)]
    bare = [f"%#{ref.id}%" for ref in refs if ref.prefix == TASKS_PREFIX]
    found: list[Ref] = []
    if not refs:
        return found
    with database.connect() as conn:
        for source in SOURCES:
            if not allowed(_BY_PREFIX[source.prefix].app):
                continue
            mine = patterns + bare if source.bare_tasks else patterns
            if not mine:
                continue
            where = " OR ".join(f"{column} LIKE ?" for column in source.columns for _ in mine)
            rows = conn.execute(
                # Tabellen und Spalten stehen fest oben, die Muster gehen als Parameter.
                f"SELECT {source.id_column}, {source.system_column or 'NULL'},"  # noqa: S608
                f" {', '.join(source.columns)} FROM {source.table} WHERE {where} LIMIT ?",
                [*(p for _ in source.columns for p in mine), MAX_MENTIONS],
            ).fetchall()
            reader = parse_git if source.bare_tasks else parse
            for row in rows:
                if not refs.intersection(reader(*(str(value or "") for value in row[2:]))):
                    continue
                system_id = row[1]
                ref = (
                    Ref("systems", int(system_id))
                    if system_id is not None and allowed(SYSTEMS_APP)
                    else Ref(source.prefix, int(row[0]))
                )
                if ref not in refs:
                    found.append(ref)
    return list(dict.fromkeys(found))


def label_of(prefix: str) -> str:
    """Bezeichnung der Art, z. B. „Server“ für ``systems``; leer, wenn es sie nicht gibt."""
    target = _BY_PREFIX.get(prefix)
    return target.label if target else ""


def app_of(prefix: str) -> str:
    target = _BY_PREFIX.get(prefix)
    return target.app if target else ""


def mentions(
    database: Database, wanted: Sequence[tuple[str, int]], allowed: Callable[[str], bool]
) -> list[Resolved]:
    """Einträge, deren Notiz auf einen der ``wanted`` verweist, sortiert nach Art und Name.

    Gesucht wird beim Öffnen der Seite (``LIKE`` über die kleinen Tabellen), nicht über eine
    eigene Tabelle der Verweise: Notizen ändern sich an vielen Stellen (Formulare,
    Massenbearbeitung, Import), und so stimmt der Stand immer. Jeder Treffer geht danach durch
    denselben Parser wie die Anzeige, damit ``#systems/12`` nicht ``#systems/120`` findet."""
    if not wanted:
        return []
    refs = {Ref(prefix, number) for prefix, number in wanted if prefix in _BY_PREFIX}
    found = mention_refs(database, wanted, allowed)
    rows: list[Any] = []
    if allowed(GIT_APP):
        with database.connect() as conn:
            rows = _commits(conn, refs)
    names = RefNames(database, allowed)
    known = names.lookup(found)
    unique = [ref for ref in dict.fromkeys(found) if ref in known]
    named = sorted((known[ref] for ref in unique), key=lambda r: (r.label, r.name.casefold()))
    # Die erste Zeile eines Stands mit Namen statt Verweisen, nach den Rechten des Lesers, wie
    # die Titel von Aufgaben (seit 3.57.0).
    commits = [
        Resolved(
            f"{repo} {str(sha)[:8]} {names.plain(str(summary))}".rstrip(),
            f"/{GIT_APP}/r/{repo}/commit/{sha}",
            COMMIT_LABEL,
        )
        for repo, sha, summary, _ in rows
    ]
    return named + commits


def _commits(conn: Any, refs: set[Ref]) -> list[Any]:
    """(Repository, Stand, erste Zeile, Zeit) der Stände, deren Kommentar auf einen der
    ``refs`` verweist, neueste zuerst."""
    if not refs:
        return []
    pairs = " OR ".join("(c.ref_prefix = ? AND c.ref_id = ?)" for _ in refs)
    return conn.execute(
        "SELECT DISTINCT r.name, c.sha, c.summary, c.at FROM git_commit_refs c"  # noqa: S608
        f" JOIN git_repos r ON r.id = c.repo_id WHERE {pairs} ORDER BY c.at DESC LIMIT ?",
        [*(value for ref in refs for value in (ref.prefix, ref.id)), MAX_MENTIONS],
    ).fetchall()


def targets_for(allowed: Callable[[str], bool]) -> list[Target]:
    """Die Arten, auf die dieser Benutzer verweisen kann: nur Anwendungen, die er öffnen darf."""
    return [target for target in TARGETS if allowed(target.app)]


_KINDS = kinds(lambda project, number: "")


def suggest(database: Database, target: Target, query: str) -> tuple[list[Hit], bool]:
    """Vorschläge für einen Verweis auf ``target``: die Portal-Suche, nur diese Art.

    Der Aufrufer hat geprüft, dass der Benutzer die Anwendung öffnen darf. Ohne Eingabe die
    ersten Einträge."""
    words = " ".join(query.split())[:MAX_QUERY].split()[:6]
    hits: dict[str, Hit] = {}
    more = False
    with database.connect() as conn:
        for _, found, further in find(conn, _KINDS, words, {target.app}, MAX_SUGGESTIONS):
            for hit in found:
                if hit.ref.rpartition("/")[0] == target.prefix:
                    hits.setdefault(hit.ref, hit)
                    more = more or further
    return list(hits.values())[:MAX_SUGGESTIONS], more or len(hits) > MAX_SUGGESTIONS


# --- Rückrichtung: „Aufgaben, die hierauf verweisen“ -------------------------------------------


@dataclass(frozen=True)
class BacklinkView:
    tasks: Sequence[Any] | None
    """Aufgaben (``tasks.models.Task``), die der Benutzer sehen darf; None, wenn er die
    Anwendung Aufgaben nicht öffnen darf oder sie aus ist."""
    new_href: str
    """Formular „Aufgabe anlegen“ mit dem Verweis; leer ohne Rolle „Benutzer“ in Aufgaben."""
    titles: Mapping[int, str] = field(default_factory=dict)
    """Titel je Aufgabe mit Namen statt Verweisen, nach den Rechten des Benutzers."""
    docs: Sequence[Any] = ()
    """Seit 3.52.0: Dokumente (``docs.repository.Doc``), deren Text auf den Eintrag verweist;
    leer ohne die Anwendung Dokumentation oder ohne Zugriff darauf."""
    others: Sequence[Resolved] = ()
    """Seit 3.57.0: Einträge anderer Anwendungen, deren Notiz auf den Eintrag verweist, und
    aktive Quittierungen im Monitoring, deren Grund ihn nennt."""


ACK_LABEL = "Quittierte Meldung"
Acknowledged = Callable[[], Sequence[tuple[str, str]]]
"""Aktive Quittierungen als (Grund, Bezeichnung), z. B. („Siehe #tasks/12“, „DiskFull · srv01“)."""


class Backlinks:
    """Für die Seiten der anderen Anwendungen: Aufgaben, die auf einen Eintrag verweisen.

    ``referring`` liefert die Aufgaben zu (Präfix, Nummer); die Einschränkung nach Sachgebiet
    gilt dort schon. Wer die Anwendung Aufgaben nicht öffnen darf, bekommt keine Aufgaben.
    ``enabled`` sagt, ob eine Anwendung eingeschaltet ist (für die Namen in den Titeln).
    ``documents`` liefert seit 3.52.0 die Dokumente, die auf einen Eintrag verweisen. Seit 3.57.0
    dazu Notizen anderer Anwendungen (``SOURCES``) und mit ``acknowledged`` die aktiven
    Quittierungen im Monitoring. Ohne all das gibt es None (kein Abschnitt).

    Seit 3.57.0 auch der Baustein für freie Texte überall: ``html`` zeigt Verweise als Link,
    ``targets`` liefert die Arten für die Hilfe und die Vorschläge beim Tippen.
    """

    def __init__(
        self,
        referring: Callable[[Sequence[tuple[str, int]]], Sequence[Any]] | None,
        database: Database,
        enabled: Callable[[str], bool],
        documents: Callable[[Sequence[tuple[str, int]]], Sequence[Any]] | None = None,
        *,
        acknowledged: Acknowledged | None = None,
        app_titles: Mapping[str, str] | None = None,
    ) -> None:
        self._referring = referring
        self._documents = documents
        self._db = database
        self._enabled = enabled
        self._acknowledged = acknowledged
        self._app_titles = dict(app_titles or {})

    def _allowed(self, request: Request) -> Callable[[str], bool] | None:
        session = request.scope.get(SESSION_SCOPE_KEY)
        if session is None:
            return None
        user = session.user
        return lambda app: self._enabled(app) and user.can_use(app)

    def names(self, request: Request) -> RefNames | None:
        """Namen der Verweise für diese Anfrage; einmal je Seite, auch bei vielen Feldern."""
        cached = getattr(request.state, "ref_names", None)
        if cached is not None:
            return cached
        allowed = self._allowed(request)
        if allowed is None:
            return None
        made = RefNames(self._db, allowed)
        request.state.ref_names = made
        return made

    def html(self, request: Request, text: str | None) -> Markup:
        """Freier Text mit Verweisen als Link, nach den Rechten des Benutzers."""
        names = self.names(request)
        return names.html(text or "") if names is not None else escape(text or "")

    def links(self, request: Request, text: str | None) -> list[tuple[Ref, Resolved]]:
        """Die aufgelösten Verweise eines Texts, für Felder, die nur im Formular stehen."""
        names = self.names(request)
        if names is None:
            return []
        refs = parse(text or "")
        known = names.lookup(refs)
        return [(ref, known[ref]) for ref in refs if ref in known]

    def targets(self, request: Request) -> list[tuple[str, str, str]]:
        """(Präfix, Bezeichnung, Anwendung) der Arten, auf die dieser Benutzer verweisen kann."""
        allowed = self._allowed(request)
        if allowed is None:
            return []
        return [
            (target.prefix, target.label, self._app_titles.get(target.app, target.app))
            for target in targets_for(allowed)
        ]

    def _acks(self, refs: set[Ref]) -> list[Resolved]:
        if self._acknowledged is None:
            return []
        try:
            active = self._acknowledged()
        except Exception:  # ohne Alertmanager fehlen nur die Quittierungen, die Seite bleibt
            return []
        found = [
            Resolved(label, f"/{MONITORING_APP}/acknowledged", ACK_LABEL)
            for comment, label in active
            if refs.intersection(parse(comment))
        ]
        return sorted(found, key=lambda r: r.name.casefold())

    def __call__(
        self,
        request: Request,
        prefix: str,
        target_id: int,
        also_prefix: str = "",
        also_ids: Sequence[int] = (),
    ) -> BacklinkView | None:
        session = request.scope.get(SESSION_SCOPE_KEY)
        if session is None or prefix not in _BY_PREFIX:
            return None
        with_tasks = self._referring is not None and sees(request, TASKS_APP)
        wanted = [(prefix, target_id)]
        if also_prefix in _BY_PREFIX:
            wanted += [(also_prefix, number) for number in also_ids]
        docs = (
            self._documents(wanted)
            if self._documents is not None and sees(request, DOCS_APP)
            else ()
        )
        allowed = self._allowed(request)
        others: list[Resolved] = mentions(self._db, wanted, allowed) if allowed else []
        if sees(request, MONITORING_APP):
            others += self._acks({Ref(p, n) for p, n in wanted if p in _BY_PREFIX})
        if self._referring is None or not with_tasks:
            return (
                BacklinkView(tasks=None, new_href="", docs=docs, others=others)
                if docs or others
                else None
            )
        user = session.user
        may_create = user.role_for(TASKS_APP) in (ROLE_ADMIN, ROLE_USER)
        tasks = self._referring(wanted)
        names = RefNames(self._db, lambda app: self._enabled(app) and user.can_use(app))
        return BacklinkView(
            tasks=tasks,
            new_href=f"/{TASKS_APP}/new?ref={prefix}/{target_id}" if may_create else "",
            titles={task.id: names.plain(task.title) for task in tasks},
            docs=docs,
            others=others,
        )


# --- Ticket aus einer Aufgabe ------------------------------------------------------------------


@dataclass(frozen=True)
class TaskTicket:
    """Ein Ticket, das aus einer Aufgabe heraus über die Anwendung Tickets angelegt wurde."""

    work_item_id: int
    url: str
    """Adresse in Azure DevOps; leer ohne Anbindung."""
    created_at: datetime
    username: str


@dataclass(frozen=True)
class TicketFacts:
    """Was eine Aufgabe zu einem ihrer Tickets zeigt (seit 3.55.0), wie die Anwendung Tickets:
    beim Öffnen der Aufgabe aus Azure DevOps gelesen und nicht gespeichert."""

    title: str
    type: str
    state: str
    tenants: tuple[str, ...]
    """Tags, die in der Vorschlagsliste „Mandant“ stehen; die Anwendung Tickets setzt den
    Mandanten als Tag."""
    assigned_to: str
    closed: bool = False
    """Seit 3.59.0: Das Ticket ist erledigt oder geschlossen (Kategorie „Resolved“ oder
    „Completed“ des Zustands in Azure DevOps, ohne Kategorie nach dem Namen). Entfernte Tickets
    zählen nicht dazu."""


AFTER_KEEP = ""
AFTER_FORM_CHOICES: tuple[tuple[str, str], ...] = (
    ("nichts", "Nichts weiter"),
    ("erledigt", "Aufgabe erledigen"),
    ("pruefung", "Aufgabe zur Prüfung (90 %)"),
)
"""Seit 3.59.0, Auswahl in den Formularen „Ticket anlegen“ und „Ticket vermerken“: was mit der
Aufgabe geschieht, wenn ein Ticket den letzten offenen Punkt ihrer Checkliste abhakt. Leer
(``AFTER_KEEP``) lässt die Einstellung der Aufgabe, wie sie ist; ``nichts`` setzt sie zurück."""


def after_choice(raw: str) -> str | None:
    """Auswahl aus dem Formular → Wert für ``tasks.after_tickets``; None lässt ihn stehen."""
    if raw == "nichts":
        return ""
    return raw if raw in {"erledigt", "pruefung"} else None


TicketFactsReader = Callable[[Sequence[int]], Mapping[int, TicketFacts] | None]
"""Nummern → Angaben. Fehlt eine Nummer, liefert Azure DevOps sie nicht (gibt es nicht oder das
Token sieht sie nicht); None heißt: Azure DevOps gerade nicht lesbar."""


# --- Eigene Tickets auf „Meine Aufgaben“ --------------------------------------------------------


@dataclass(frozen=True)
class OwnTicket:
    """Ein offenes Ticket, das der Person in Azure DevOps zugewiesen ist (nur Anzeige)."""

    id: int
    title: str
    state: str
    priority: str
    """Wert des Prioritätsfelds, das die Ticket-Übersicht einstellt; leer ohne Wert."""
    url: str
    due: date | None = None
    """Fälligkeit aus dem Feld der Anbindung (``AZDO_FIELD_DUE_DATE``); None ohne Feld oder
    ohne Wert."""
    changed_on: date | None = None
    """Tag der letzten Änderung in der Zeitzone der Anzeige."""
    stale_after: int = 0
    """Frist der Priorität aus der Ticket-Übersicht: So viele Tage ohne Änderung, und das
    Ticket gilt als liegengeblieben."""

    def days_inactive(self, today: date) -> int:
        return max((today - self.changed_on).days, 0) if self.changed_on else 0

    def stale(self, today: date) -> bool:
        """Wie in der Ticket-Übersicht: Die Tage ohne Änderung erreichen die Frist."""
        return self.changed_on is not None and self.days_inactive(today) >= self.stale_after

    def days_overdue(self, today: date) -> int:
        return (today - self.due).days if self.due is not None and self.due < today else 0


OWN_MISSING = "token"
"""Die Person hat kein eigenes Zugriffstoken hinterlegt; gefragt wurde Azure DevOps nicht."""
OWN_REJECTED = "rejected"
"""Azure DevOps hat das Zugriffstoken abgelehnt, oder es lässt sich nicht verwenden."""
OWN_FAILED = "failed"
"""Azure DevOps war nicht erreichbar oder hat mit einem Fehler geantwortet."""
OWN_DUE_UNSET = "unset"
"""In der Anbindung ist kein Feld für die Fälligkeit eingestellt."""
OWN_DUE_UNKNOWN = "unknown"
"""Das eingestellte Feld für die Fälligkeit gibt es in der Sammlung nicht."""


@dataclass(frozen=True)
class OwnTickets:
    """Die eigenen Tickets für „Meine Aufgaben“ (Wahl „Tickets“ oder „Beides“). Gelesen wird
    mit dem eigenen Zugriffstoken der Person, nie mit dem gemeinsamen: ``@Me`` wäre sonst das
    technische Konto."""

    tickets: tuple[OwnTicket, ...] = ()
    total: int = 0
    """So viele offene Tickets hat die Abfrage geliefert; ``tickets`` sind die ersten davon,
    nach Fälligkeit, Priorität und letzter Änderung."""
    capped: bool = False
    """Azure DevOps hat mehr, als das Portal je Abruf liest; ``total`` ist dann die Untergrenze."""
    problem: str = ""
    """Leer oder ``OWN_MISSING``, ``OWN_REJECTED``, ``OWN_FAILED``."""
    status: int = 0
    """HTTP-Status der Ablehnung oder des Fehlers, wenn Azure DevOps einen genannt hat."""
    read_at: datetime | None = None
    no_due: str = ""
    """Leer oder ``OWN_DUE_UNSET``, ``OWN_DUE_UNKNOWN``: warum kein Ticket ein Datum trägt."""

    @property
    def more(self) -> bool:
        return self.capped or self.total > len(self.tickets)


class OwnTicketSource(Protocol):
    """Liefert die eigenen Tickets einer Person (``web/own_tickets.py``)."""

    def __call__(self, user_id: int) -> OwnTickets: ...

    def forget(self, user_id: int) -> None:
        """Verwirft, was für die Person gemerkt ist: Der nächste Aufruf liest neu."""
        ...
