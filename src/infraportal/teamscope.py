"""Benutzer auf Sachgebiete einschränken: der zentrale Filter (seit 3.45.0).

Temp-Views je Verbindung: Ist ein Benutzer eingeschränkt, setzt die Anmeldung
(web/middleware.py) für die Dauer der Anfrage :data:`_SCOPE`. Jede Verbindung, die ``Database``
in dieser Zeit öffnet, bekommt dann zusätzlich:

* **zum Lesen** (``Database.connect``): je Tabelle mit Sachgebiet eine Temp-View gleichen Namens.
  SQLite sucht unqualifizierte Namen zuerst im Schema ``temp``; jede Abfrage, ob Liste, Suche,
  Zähler, CSV oder Bericht, sieht so nur Zeilen der erlaubten Sachgebiete, auch künftige Abfragen.
* **zum Schreiben** (``Database.transaction``): Temp-Trigger auf den echten Tabellen, die eine
  Änderung an einem fremden Eintrag oder das Setzen eines fremden Sachgebiets mit
  :data:`DENIED` abbrechen. Views gehen dort nicht, weil man in eine View nicht schreiben kann.

Ob ein Benutzer eingeschränkt ist, folgt seit Migration 134 aus den Schaltern seiner
Sachgebiete (``teamrestrictions.py``); was die Einschränkung bewirkt, steht unverändert hier.

Hintergrundaufgaben, die API und Admins laufen ohne Einschränkung. Wo eine Seite im Auftrag
eines Eingeschränkten etwas für alle abgleichen muss, hilft :func:`unrestricted`.

Welche Tabelle wie gefiltert wird, ergibt sich aus dem Schema: Tabellen mit eigenem Sachgebiet
(:data:`TEAM_TABLES`), Sonderfälle (:func:`_special`) und alles, was per Fremdschlüssel daran
hängt (Laufwerke am System, Regeln am Server, Befunde am Host …).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from functools import lru_cache

from starlette.exceptions import HTTPException as StarletteHTTPException

from .team_term import TERM
from .teams import TeamRule

DENIED = "Sachgebiet: kein Zugriff auf diesen Eintrag"
"""Text des Abbruchs durch einen Trigger;
nie auf einer Seite. Database macht daraus :class:`TeamDenied`."""


class TeamDenied(StarletteHTTPException):
    """Ein Eingeschränkter wollte einen fremden Eintrag ändern: wie ein unbekannter Eintrag (404).

    Formulare prüfen das Sachgebiet vorher (:func:`check_allowed`); das hier ist das Netz."""

    def __init__(self) -> None:
        super().__init__(status_code=404)


TEAM_TABLES = (
    "servers",
    "certificates",
    "licenses",
    "license_pools",
    "credentials",
    "software_products",
    "adwatch_groups",
    "ad_applications",
    "sap_systems",
    "push_checks",
    "alert_history",
    "tasks",
    "task_templates",
    "task_checklist_templates",
    "ticket_form_templates",
    "docs",
    "doc_folders",
    "doc_images",
    "git_repos",
    "certificate_requests",
    "report_daily",
    "report_notes",
)
"""Tabellen mit eigener Spalte ``team``. Die Zeilen von ``report_daily`` und
``report_notes`` ohne Team gelten für alle; Eingeschränkte sehen sie deshalb nicht.
``user_subscriptions.team`` und
``report_subscriptions.team`` (seit 3.68.0) sind Filter, kein Sachgebiet eines Eintrags, und
stehen deshalb nicht hier."""

SHARED_WHEN_EMPTY = frozenset({"software_products", "ticket_form_templates"})
"""Tabellen, deren Einträge ohne Sachgebiet alle sehen: Standard-Software (Entscheidung
2026-12-07). Eingeschränkte sehen und nutzen sie (Installation nur auf eigenen Servern, die
filtert ``systems``), ändern sie aber nicht: Die Trigger der Tabelle selbst bleiben streng.
Ebenso die Formularvorlagen der Anwendung Tickets, die für alle gelten."""

CLIENT_NET = "client_net"
"""``servers.kind`` eines Client-Netzes der Firewall (seit 3.37.0). Es gehört keinem Sachgebiet
und ist Gegenstelle vieler Server. Seit 4.7.0 lesen Eingeschränkte
es deshalb, mit seiner Adresse: nur lesen, die Trigger bleiben streng. Von seinen Regeln sehen
sie die, deren Gegenstück genau eine Adresse eines eigenen Servers ist; was sonst an
``servers`` hängt (Systeme, Tickets, künftige Tabellen), folgt weiter nur den Servern der
eigenen Sachgebiete. Ein Server ohne Sachgebiet bleibt verborgen."""

CLIENT_NET_PARTS = frozenset({"server_addresses"})
"""Was mit einem Client-Netz lesbar wird: seine Adresse (der Bereich des Netzes)."""

OVERALL = frozenset({"vuln_daily", "vuln_changes", "maturity_daily"})
"""Tagesverläufe, die das Portal für alle Sachgebiete zusammen festhält (ohne Spalte für das
Sachgebiet). Seit 4.7.0 sind sie für Eingeschränkte leer: Sonst sähen sie darin Summen über
fremde Sachgebiete (keine übergreifenden Zahlen). Geschrieben werden
sie nur von Abrufen und vom Zeitplan, die ohne Einschränkung laufen; deshalb keine Trigger."""


def overall_note() -> str:
    """Hinweis an der Stelle eines Verlaufs aus :data:`OVERALL`."""
    return (
        f"Den Verlauf hält das Portal für alle {TERM.many} zusammen fest; mit einer Einschränkung"
        f" auf {TERM.many} zeigt es ihn nicht."
    )


def totals_note() -> str:
    """Hinweis an einem Protokoll, dessen Zahlen über alle Sachgebiete zählen (Abrufe der
    Schwachstellen, Berichte der SAP-Skripte). Die Zeilen selbst bleiben: Ob ein Abruf gelang,
    betrifft jeden. Wann der Hinweis gilt, sagt :func:`overall_hidden`."""
    return (
        f"Die Zahlen zählen über alle {TERM.many}; mit einer Einschränkung auf {TERM.many} zeigt"
        " das Portal sie nicht."
    )


NEVER = frozenset(
    {
        "users",
        "sessions",
        "user_app_roles",
        "user_teams",
        "user_receivers",
        "user_subscriptions",
        "report_subscriptions",
        "audit_log",
        "app_settings",
        "suggestions",
        "pending_uploads",
        "notification_digests",
        "ticket_orders",
        "ticket_epics",
    }
)
"""Tabellen, die nie gefiltert werden (Konten, Protokoll, Einstellungen, eigene Uploads).

``ticket_orders`` merkt sich seit 3.47.0 per Fremdschlüssel die Aufgabe, aus der ein Ticket
entstand. Ohne den Eintrag hier hinge die Tabelle damit an ``tasks`` und würde gefiltert. Nach
Sachgebiet filtert die Seite „Angelegt“ der Anwendung Tickets nicht; seit 4.7.0 zeigt sie
jedem die Tickets, die er selbst angelegt hat, Admins alle (tickets/repository.py). ``ticket_epics``
(seit 4.4.0) wertet die Anwendung Tickets selbst aus (tickets/epics.py).

``sap_package_items`` steht bewusst nicht hier: Die Tabelle hängt per Fremdschlüssel
(``task_id``) an ``tasks``. Ein Punkt mit der Aufgabe eines fremden Sachgebiets fehlt einem
Eingeschränkten deshalb in der Anwendung, der Suche und den Verweisen (docs/suche.md)."""

AUTOMIC_TABLES = frozenset({"automic_runs", "automic_job_days"})
"""Läufe und Tageswerte je Objekt: Das Sachgebiet folgt aus dem Objektnamen (Regeln)."""

NO_TRIGGERS = frozenset({*AUTOMIC_TABLES, "monitor_targets", "vuln_hosts", "vuln_findings"})
"""Kommen aus Abrufen, nicht aus Formularen: Ein Abruf auf Knopfdruck schreibt sie für alle."""


@dataclass(frozen=True)
class TeamScope:
    teams: tuple[str, ...]
    """Erlaubte Sachgebiete, sortiert; leer = sieht keinen Eintrag mit Sachgebiet."""
    automic_rules: tuple[TeamRule, ...] = ()

    def allows(self, team: str) -> bool:
        wanted = team.strip().casefold()
        return bool(wanted) and any(wanted == own.casefold() for own in self.teams)


_SCOPE: ContextVar[TeamScope | None] = ContextVar("portal_team_scope", default=None)
_AUTOMIC_RULES: list[tuple[TeamRule, ...]] = [()]


def configure(*, automic_rules: Sequence[TeamRule] = ()) -> None:
    """Beim Start: Regeln, nach denen Automic-Läufe ihr Sachgebiet bekommen."""
    _AUTOMIC_RULES[0] = tuple(automic_rules)


def current() -> TeamScope | None:
    """Die Einschränkung der laufenden Anfrage, sonst None (alles sichtbar)."""
    return _SCOPE.get()


def activate(teams: Iterable[str]) -> Token[TeamScope | None]:
    clean = tuple(sorted({" ".join(t.split()) for t in teams if t.strip()}, key=str.casefold))
    return _SCOPE.set(TeamScope(clean, _AUTOMIC_RULES[0]))


def reset(token: Token[TeamScope | None]) -> None:
    _SCOPE.reset(token)


@contextmanager
def restricted(teams: Iterable[str]) -> Iterator[None]:
    token = activate(teams)
    try:
        yield
    finally:
        reset(token)


@contextmanager
def unrestricted() -> Iterator[None]:
    """Für Abgleiche, die alle Einträge brauchen, auch wenn ein Eingeschränkter sie anstößt."""
    token = _SCOPE.set(None)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def overall_hidden() -> bool:
    """Seit 4.7.0: Die laufende Anfrage bekommt keine Verläufe über alle Sachgebiete
    (:data:`OVERALL`); die Seite zeigt an ihrer Stelle :func:`overall_note`."""
    return current() is not None


def allows(team: str) -> bool:
    """Darf die laufende Anfrage dieses Sachgebiet setzen?"""
    scope = current()
    return scope is None or scope.allows(team)


def check_allowed(team: str) -> None:
    """ValueError, wenn ein Eingeschränkter ein fremdes Sachgebiet setzen will."""
    scope = current()
    if scope is not None and not scope.allows(team):
        own = ", ".join(scope.teams) or "keine"
        raise ValueError(f"Nur eigene {TERM.many} möglich ({own}).")


# --- SQL ---------------------------------------------------------------------------------------
#
# Eine Bedingung ist eine Funktion, die für einen Zeilen-Präfix („“, „NEW.“, „OLD.“ oder einen
# Alias) den SQL-Ausdruck liefert. So bekommen nur die Spalten der Zeile selbst das Präfix, nie
# die gleichnamigen Spalten in Unterabfragen.

Condition = Callable[[str], str]


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _team_list(scope: TeamScope) -> str:
    # Leere Liste wäre ungültiges SQL; NULL trifft nie.
    return "(" + ", ".join(_quote(team) for team in scope.teams) + ")" if scope.teams else "(NULL)"


@dataclass(frozen=True)
class _Fk:
    column: str
    parent: str
    parent_column: str
    nullable: bool


@dataclass(frozen=True)
class _Schema:
    tables: tuple[str, ...]
    fks: dict[str, tuple[_Fk, ...]]
    columns: dict[str, frozenset[str]]


def _read_schema(conn: sqlite3.Connection) -> _Schema:
    tables = tuple(
        row[0]
        for row in conn.execute(
            "SELECT name FROM main.sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    )
    fks: dict[str, tuple[_Fk, ...]] = {}
    columns: dict[str, frozenset[str]] = {}
    for table in tables:
        notnull = {
            row[1]: bool(row[3]) for row in conn.execute(f"PRAGMA main.table_info({_quote(table)})")
        }
        columns[table] = frozenset(notnull)
        found = []
        for row in conn.execute(f"PRAGMA main.foreign_key_list({_quote(table)})"):
            parent, column, parent_column = row[2], row[3], row[4] or "rowid"
            found.append(_Fk(column, parent, parent_column, not notnull.get(column, False)))
        fks[table] = tuple(found)
    return _Schema(tables, fks, columns)


def _automic_case(rules: Sequence[TeamRule], name: str) -> str:
    """Sachgebiet eines Automic-Laufs in SQL, wie teams.team_for (erste passende Regel)."""
    if not rules:
        return "''"
    parts = []
    for rule in rules:
        like = (
            rule.pattern.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
            .replace("*", "%")
        )
        parts.append(f"WHEN trim({name}) LIKE {_quote(like)} ESCAPE '\\' THEN {_quote(rule.team)}")
    return "CASE " + " ".join(parts) + " ELSE '' END"


class _Plan:
    """Bedingungen je gefilterter Tabelle für eine Einschränkung und ein Ziel (Lesen/Schreiben)."""

    def __init__(self, schema: _Schema, scope: TeamScope, *, read: bool) -> None:
        self.schema = schema
        self.read = read
        self.conditions: dict[str, Condition] = {}
        self.strict: dict[str, Condition] = {}
        """Bedingung für die Trigger der Tabelle selbst, wo sie strenger ist (SHARED_WHEN_EMPTY)."""
        self._alias = 0
        teams = _team_list(scope)
        known = set(schema.tables)
        c = self.conditions
        for table in TEAM_TABLES:
            if table in known:
                c[table] = lambda p, t=teams: f"{p}team COLLATE NOCASE IN {t}"
            if table in known and table in SHARED_WHEN_EMPTY:
                self.strict[table] = c[table]
                c[table] = lambda p, t=teams: f"({p}team COLLATE NOCASE IN {t} OR {p}team = '')"
        self._own_servers = f"team COLLATE NOCASE IN {teams}"
        nets = read and "servers" in known and "kind" in schema.columns.get("servers", ())
        if nets:
            # Ein umgestellter Eintrag (3.37.0) kann noch ein Sachgebiet tragen; es zählt nicht.
            self._own_servers += f" AND kind <> {_quote(CLIENT_NET)}"
            c["servers"] = lambda p, t=teams: (
                f"({p}team COLLATE NOCASE IN {t} OR {p}kind = {_quote(CLIENT_NET)})"
            )
        if "systems" in known:
            c["systems"] = lambda p: f"{p}id IN ({self.own_servers('system_id')})"
        if nets and {"firewall_rules", "server_addresses"} <= known:
            c["firewall_rules"] = self._firewall_rules
        if read:
            for table in OVERALL & known:
                c[table] = lambda p: "0"
        for table in AUTOMIC_TABLES & known:
            c[table] = lambda p, t=teams, rules=scope.automic_rules: (
                f"({_automic_case(rules, p + 'name')}) COLLATE NOCASE IN {t}"
            )
        if "vuln_hosts" in known:
            c["vuln_hosts"] = lambda p: f"{p}system_id IN ({self.keys('systems', 'id')})"
        if "monitor_targets" in known:
            c["monitor_targets"] = lambda p: (
                f"({p}certificate_id IN ({self.keys('certificates', 'id')})"
                f" OR ({p}served_fingerprint <> '' AND {p}served_fingerprint IN"
                f" ({self.keys('certificates', 'fingerprint_sha256')})))"
            )
        if "ad_orders" in known and "ad_groups" in known:
            c["ad_orders"] = lambda p: (
                f"{p}ad_group COLLATE NOCASE IN ({self.keys('ad_groups', 'name')})"
            )
        if "system_connections" in known:
            # Beide Server zählen; ein Client-Netz als Gegenstelle gehört keinem Team.
            c["system_connections"] = lambda p: (
                f"({p}system_id IN ({self.keys('systems', 'id')}) AND ({p}peer_system_id IS NULL"
                f" OR {p}peer_system_id IN ({self.keys('systems', 'id')})))"
            )
        # Was per Fremdschlüssel an einer gefilterten Tabelle hängt, bis nichts mehr dazukommt.
        changed = True
        while changed:
            changed = False
            for table in schema.tables:
                if table in c or table in NEVER:
                    continue
                links = tuple(
                    fk for fk in schema.fks.get(table, ()) if fk.parent in c and fk.parent != table
                )
                if links:
                    c[table] = self._linked(table, links)
                    changed = True

    def own_servers(self, column: str) -> str:
        """Unterabfrage: Werte einer Spalte der Server der eigenen Sachgebiete, ohne die nur
        lesbaren Client-Netze (:data:`CLIENT_NET`)."""
        if not self.read:  # zum Schreiben ist ``servers`` ohnehin streng
            return self.keys("servers", column)
        return f"SELECT {column} FROM main.servers WHERE {self._own_servers}"  # noqa: S608

    def _firewall_rules(self, p: str) -> str:
        """Lesen: Regeln eigener Server; von den Regeln eines Client-Netzes nur die, deren
        Gegenstück genau eine Adresse eines eigenen Servers ist. Eine Regel zu einem fremden
        Server wird nicht sichtbar, nur weil ihr Client-Netz es ist."""
        net_ids = f"SELECT id FROM main.servers WHERE kind = {_quote(CLIENT_NET)}"  # noqa: S608
        own_addresses = (
            "SELECT a.ip_address FROM main.server_addresses AS a"  # noqa: S608
            f" WHERE a.ip_address <> '' AND a.server_id IN ("
            f"SELECT s.id FROM main.servers AS s WHERE s.{self._own_servers})"
        )
        return (
            f"({p}server_id IN ({self.own_servers('id')})"
            f" OR ({p}server_id IN ({net_ids}) AND {p}peer IN ({own_addresses})))"
        )

    def _linked(self, table: str, links: tuple[_Fk, ...]) -> Condition:
        def condition(p: str) -> str:
            parts = []
            for fk in links:
                # Am Server hängt alles streng, außer der Adresse eines Client-Netzes.
                own = fk.parent == "servers" and table not in CLIENT_NET_PARTS
                keys = (
                    self.own_servers(fk.parent_column)
                    if own
                    else self.keys(fk.parent, fk.parent_column)
                )
                part = f"{p}{fk.column} IN ({keys})"
                parts.append(f"({p}{fk.column} IS NULL OR {part})" if fk.nullable else part)
            return " AND ".join(parts)

        return condition

    def keys(self, table: str, column: str) -> str:
        """Unterabfrage: die sichtbaren Werte einer Spalte einer gefilterten Tabelle."""
        if self.read:
            return f"SELECT {column} FROM temp.{table}"  # noqa: S608 - die View filtert schon
        self._alias += 1
        alias = f"z{self._alias}"
        where = self.conditions[table](alias + ".")
        # Namen aus dem Schema, Werte als SQL-Literal (_quote): nichts aus einer Eingabe.
        return f"SELECT {alias}.{column} FROM main.{table} AS {alias} WHERE {where}"  # noqa: S608

    def cascading(self, table: str) -> str:
        """Bedingung für ``OLD``: Der Eintrag, an dem die Zeile hängt, ist schon weg.

        Mit eingeschalteten Fremdschlüsseln gibt es das nur mitten in einer Kaskade (ON DELETE
        CASCADE oder SET NULL): Die Löschung darüber hat ihr eigener Trigger schon geprüft, und
        an der gelöschten Zeile lässt sich das Sachgebiet nicht mehr ablesen."""
        parts = [
            f"(OLD.{fk.column} IS NOT NULL AND NOT EXISTS (SELECT 1 FROM main.{fk.parent} AS o"  # noqa: S608
            f" WHERE o.{fk.parent_column} = OLD.{fk.column}))"
            for fk in self.schema.fks.get(table, ())
            if fk.parent in self.conditions
        ]
        return " OR ".join(parts) or "0"

    def depends(self, table: str) -> set[str]:
        parents = {fk.parent for fk in self.schema.fks.get(table, ()) if fk.parent != table}
        extra = {
            "systems": {"servers"},
            "vuln_hosts": {"systems"},
            "monitor_targets": {"certificates"},
            "ad_orders": {"ad_groups"},
        }.get(table, set())
        return (parents | extra) & set(self.conditions)

    def ordered(self) -> list[str]:
        """Eltern vor Kindern, damit eine View die View ihrer Eltern schon vorfindet."""
        pending = sorted(self.conditions)
        done: list[str] = []
        while pending:
            ready = [t for t in pending if not (self.depends(t) & set(pending))]
            if not ready:  # Zyklus: SQLite löst Namen erst beim Abfragen auf.
                done.extend(pending)
                break
            done.extend(ready)
            pending = [t for t in pending if t not in ready]
        return done


_SCHEMAS: dict[tuple[str, str], _Schema] = {}


@lru_cache(maxsize=64)
def _statements(key: tuple[str, str], scope: TeamScope, write: bool) -> tuple[str, ...]:
    plan = _Plan(_SCHEMAS[key], scope, read=not write)
    if not write:
        return tuple(
            f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table}"  # noqa: S608
            f" WHERE {plan.conditions[table]('')}"
            for table in plan.ordered()
        )
    abort = f"SELECT RAISE(ABORT, {_quote(DENIED)});"
    statements: list[str] = []
    for table in sorted(plan.conditions):
        if table in NO_TRIGGERS:
            continue
        cond = plan.strict.get(table, plan.conditions[table])
        cascade = plan.cascading(table)
        name = f"portal_team_{table}"
        statements += [
            f"CREATE TEMP TRIGGER {name}_i BEFORE INSERT ON main.{table}"
            f" WHEN NOT ({cond('NEW.')}) BEGIN {abort} END",
            f"CREATE TEMP TRIGGER {name}_u BEFORE UPDATE ON main.{table}"
            f" WHEN (NOT ({cond('OLD.')}) OR NOT ({cond('NEW.')})) AND NOT ({cascade})"
            f" BEGIN {abort} END",
            f"CREATE TEMP TRIGGER {name}_d BEFORE DELETE ON main.{table}"
            f" WHEN NOT ({cond('OLD.')}) AND NOT ({cascade}) BEGIN {abort} END",
        ]
    return tuple(statements)


def statements_for(conn: sqlite3.Connection, scope: TeamScope, *, write: bool) -> tuple[str, ...]:
    """SQL, das eine frische Verbindung für die Einschränkung vorbereitet."""
    version = conn.execute("PRAGMA main.schema_version").fetchone()[0]
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    key = (str(path), str(version))
    if key not in _SCHEMAS:
        _SCHEMAS[key] = _read_schema(conn)
    return _statements(key, scope, write)


def prepare(conn: sqlite3.Connection, *, write: bool) -> None:
    """Von Database aufgerufen: ohne Einschränkung nichts, sonst Views bzw. Trigger anlegen."""
    scope = current()
    if scope is None:
        return
    for statement in statements_for(conn, scope, write=write):
        conn.execute(statement)
