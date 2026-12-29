"""Vorschlagslisten aller Anwendungen: eine Tabelle, eine Pflegeseite im Portal.

Vorgeschlagen werden die gepflegten Einträge (in ihrer Reihenfolge) und zusätzlich alle Werte, die
bereits verwendet werden. Eingaben außerhalb der Listen bleiben immer möglich.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from . import hostnames, teamrestrictions, teamscope
from .config import (
    AD_APP,
    ADWATCH_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SAPPACKAGES_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETS_APP,
)
from .db import Database, to_db_timestamp, utc_now
from .lists import MAX_LIST_ITEM_LENGTH, normalize_list, split_list
from .team_term import filled

SYSTEM_FIELD = "system"
"""Seit 1.34.0 ist die Liste dieses Felds die Liste der Systeme (Server / Systeme)."""

MAX_VALUE_LENGTH = 200
TEAM_FIELD = "team"
MAX_IMPORT_LINES = 100_000


@dataclass(frozen=True)
class ImportResult:
    received: int
    added: int
    already_present: int


@dataclass(frozen=True)
class Source:
    """Spalte, in der die Werte eines Felds gespeichert sind. Konstanten, nie Benutzereingaben."""

    app: str
    table: str
    column: str
    touch: bool = True
    """Beim Umbenennen auch ``updated_at`` setzen (die Tabelle hat die Spalte)."""
    rename: bool = True
    """Umbenennen wirkt auf diese Spalte. Nicht bei gemeldeten Systemen: Ihren Namen bestimmt
    die Meldung, ein umbenanntes System entstünde mit der nächsten Meldung neu."""


@filled("title")
@dataclass(frozen=True)
class SuggestionField:
    name: str
    title: str
    multi: bool
    """Mehrere Werte je Datensatz, kommagetrennt gespeichert."""
    sources: tuple[Source, ...]


# Reihenfolge = Reihenfolge auf der Pflegeseite.
ALL_FIELDS: tuple[SuggestionField, ...] = (
    SuggestionField(
        "tenants",
        "Mandant",
        True,
        (
            Source(CERTIFICATES_APP, "certificates", "tenants"),
            Source(FIREWALL_APP, "firewall_rules", "tenants"),
            # Seit 3.37.0: Mandanten eines Client-Netzes.
            Source(FIREWALL_APP, "servers", "tenants"),
            Source(AD_APP, "ad_tenants", "name", touch=False),
            # Seit 3.15.0: Mandanten der über das Portal angelegten Aufgaben (ihr Tag).
            Source(TICKETS_APP, "ticket_orders", "tenants", touch=False),
            Source(TICKETS_APP, "ticket_form_templates", "tenants"),
            # Seit 3.46.0: Mandanten an Lizenzen.
            Source(LICENSES_APP, "licenses", "tenants"),
            # Seit 3.47.0: Mandanten an Aufgaben.
            Source(TASKS_APP, "tasks", "tenants"),
            # Seit 4.1.0: Mandanten an Punkten der SAP-Package-Checklisten.
            Source(SAPPACKAGES_APP, "sap_package_items", "tenants"),
        ),
    ),
    SuggestionField(
        "team",
        "{TERM.one}",
        False,
        (
            Source(CERTIFICATES_APP, "certificates", "team"),
            Source(FIREWALL_APP, "servers", "team"),
            # Seit 3.44.0: Lizenzen, Pools und Zugänge.
            Source(LICENSES_APP, "licenses", "team"),
            Source(LICENSES_APP, "license_pools", "team"),
            Source(LICENSES_APP, "credentials", "team"),
            # Seit 3.45.0 (Sachgebiet-Einschränkung); diese Tabellen haben kein updated_at.
            Source(SOFTWARE_APP, "software_products", "team", touch=False),
            Source(ADWATCH_APP, "adwatch_groups", "team", touch=False),
            Source(AD_APP, "ad_applications", "team", touch=False),
            Source(SAP_APP, "sap_systems", "team", touch=False),
            Source(MONITORING_APP, "push_checks", "team", touch=False),
            # Seit 4.6.0: Wartungsfenster für ein Sachgebiet; beim Umbenennen zieht der Plan mit.
            Source(MONITORING_APP, "maintenance_plans", "scope_team"),
            # Seit 3.47.0: Aufgaben (Sachgebiet Pflicht).
            Source(TASKS_APP, "tasks", "team"),
            # Seit 4.4.0: Sachgebiet eines Epics.
            Source(TICKETS_APP, "ticket_epics", "team", touch=False),
            Source(TICKETS_APP, "ticket_form_templates", "team"),
        ),
    ),
    SuggestionField(
        "environment",
        "Umgebung",
        False,
        (Source(FIREWALL_APP, "servers", "environment"),),
    ),
    SuggestionField(
        "products",
        "Produkte",
        True,
        (
            Source(CERTIFICATES_APP, "certificates", "products"),
            Source(FIREWALL_APP, "servers", "products"),
        ),
    ),
    SuggestionField(
        "applications",
        "Anwendungen",
        True,
        (
            Source(CERTIFICATES_APP, "certificates", "applications"),
            Source(FIREWALL_APP, "servers", "applications"),
        ),
    ),
    SuggestionField(
        "system",
        "Server / System",
        True,
        (
            Source(CERTIFICATES_APP, "certificates", "system"),
            Source(FIREWALL_APP, "servers", "name"),
            # Seit 1.33.0 die Stammtabelle: Umbenennen wirkt auch dort, damit der Name des
            # Servers im Firewall-Management und der des Systems gleich bleiben.
            Source(SYSTEMS_APP, "systems", "name", touch=False),
        ),
    ),
    SuggestionField(
        "sap_system",
        "SAP-System",
        False,
        (
            Source(SAPPACKAGES_APP, "sap_package_items", "system"),
            # Seit 4.5.0: die Checkliste je System.
            Source(SAPPACKAGES_APP, "sap_package_systems", "name", touch=False),
            # Die SID bestimmt der Bericht des Systems; Umbenennen wirkt dort nicht.
            Source(SAP_APP, "sap_systems", "sid", touch=False, rename=False),
        ),
    ),
    SuggestionField("kind", "Art", False, (Source(CERTIFICATES_APP, "certificates", "kind"),)),
    SuggestionField(
        "status", "Status", False, (Source(CERTIFICATES_APP, "certificates", "status"),)
    ),
    SuggestionField(
        "owner",
        "Verantwortlich",
        False,
        (
            Source(CERTIFICATES_APP, "certificates", "owner"),
            # Seit 3.37.0: wer ein Client-Netz betreut oder anfragt.
            Source(FIREWALL_APP, "servers", "owner"),
        ),
    ),
    SuggestionField(
        "net_type", "Art des Netzes", False, (Source(FIREWALL_APP, "servers", "net_type"),)
    ),
    SuggestionField(
        "purpose", "Zweck", False, (Source(CERTIFICATES_APP, "certificates", "purpose"),)
    ),
)


class UnknownFieldError(ValueError):
    pass


@dataclass(frozen=True)
class SuggestionEntry:
    value: str
    usage: tuple[tuple[str, int], ...]
    """Verwendung je Anwendung: (App-ID, Anzahl)."""
    managed: bool


@dataclass(frozen=True)
class FieldOverview:
    field: SuggestionField
    entries: tuple[SuggestionEntry, ...]

    @property
    def managed(self) -> tuple[SuggestionEntry, ...]:
        return tuple(e for e in self.entries if e.managed)

    @property
    def unmanaged(self) -> tuple[SuggestionEntry, ...]:
        return tuple(e for e in self.entries if not e.managed)


def normalize_value(field: SuggestionField, raw: str) -> str:
    value = " ".join(raw.split())
    if not value:
        raise ValueError("Der Wert darf nicht leer sein")
    limit = MAX_LIST_ITEM_LENGTH if field.multi else MAX_VALUE_LENGTH
    if field.name == SYSTEM_FIELD:
        limit = hostnames.MAX_LENGTH
    if len(value) > limit:
        raise ValueError(f"{field.title}: ein Eintrag darf höchstens {limit} Zeichen lang sein")
    if field.multi and ("," in value or ";" in value):
        raise ValueError(f"{field.title}: ein Eintrag darf kein Komma oder Semikolon enthalten")
    if field.name == SYSTEM_FIELD:
        # Seit 1.34.0 ist jeder Eintrag ein System; so nennt auch der Import die Zeile.
        return _fqdn_or_error(field, value)
    return value


class SystemField(Protocol):
    """Was das Feld „Server / System“ in der Anwendung Server / Systeme bewirkt.

    Die Liste dieses Felds ist die Liste der Systeme; anlegen und umbenennen kann sie nur die
    Anwendung selbst (``systems.suggestion_field``). Beide Methoden laufen in der
    Schreibtransaktion der Vorschlagslisten, auf deren Verbindung.
    """

    def add(self, conn: sqlite3.Connection, names: list[str], *, from_api: bool) -> int:
        """Legt die fehlenden Systeme an (``names`` sind geprüfte FQDN); liefert ihre Zahl."""
        ...

    def rename(self, conn: sqlite3.Connection, old: str, new: str) -> int | None:
        """Benennt das System um; liefert die Zahl der angepassten Datensätze, ``None``, wenn
        es den alten Namen nicht gibt. Ein Konflikt ist ein ``ValueError`` mit Text für die
        Seite."""
        ...


class SuggestionStore:
    def __init__(
        self,
        database: Database,
        enabled_apps: Iterable[str],
        *,
        system_field: SystemField | None = None,
    ) -> None:
        """``system_field`` übergibt, wer das Feld „Server / System“ schreiben lässt (das
        Portal). Ohne es bleibt das Feld lesbar; Ergänzen und Umbenennen scheitern dann."""
        self._db = database
        self._system_field = system_field
        self._enabled = frozenset(enabled_apps)
        # Nur Felder, die mindestens eine aktive Anwendung nutzt.
        self.fields: dict[str, SuggestionField] = {
            field.name: field
            for field in ALL_FIELDS
            if any(source.app in self._enabled for source in field.sources)
        }

    def get_field(self, name: str) -> SuggestionField:
        try:
            return self.fields[name]
        except KeyError:
            raise UnknownFieldError(f"Unbekanntes Feld: {name}") from None

    # --- Lesen ----------------------------------------------------------------------------

    def _usage(
        self, conn: sqlite3.Connection, field: SuggestionField
    ) -> tuple[dict[str, str], dict[str, Counter[str]]]:
        """Je Wert die erste Schreibweise und die Verwendung je App, ohne Groß-/Kleinschreibung."""
        spelling: dict[str, str] = {}
        usage: dict[str, Counter[str]] = {}
        for source in field.sources:
            if source.app not in self._enabled:
                continue
            rows = conn.execute(
                f"SELECT {source.column} AS value FROM {source.table}"  # noqa: S608
                f" WHERE {source.column} != ''"
            )
            for row in rows:
                values = split_list(row["value"]) if field.multi else (row["value"],)
                for value in values:
                    key = value.casefold()
                    spelling.setdefault(key, value)
                    usage.setdefault(key, Counter())[source.app] += 1
        return spelling, usage

    def overview(self) -> list[FieldOverview]:
        result: list[FieldOverview] = []
        with self._db.read_snapshot() as conn:
            managed: dict[str, list[str]] = {name: [] for name in self.fields}
            for row in conn.execute("SELECT field, value FROM suggestions ORDER BY id"):
                if row["field"] in managed:
                    managed[row["field"]].append(row["value"])
            for name, field in self.fields.items():
                spelling, usage = self._usage(conn, field)
                listed = {value.casefold() for value in managed[name]}
                entries = [
                    SuggestionEntry(
                        value=value,
                        usage=tuple(usage.get(value.casefold(), Counter()).items()),
                        managed=True,
                    )
                    for value in managed[name]
                ]
                entries.extend(
                    SuggestionEntry(value=shown, usage=tuple(usage[key].items()), managed=False)
                    for key, shown in sorted(spelling.items(), key=lambda item: item[1].casefold())
                    if key not in listed
                )
                result.append(FieldOverview(field, tuple(entries)))
        return result

    def for_forms(self) -> dict[str, list[str]]:
        """Vorschläge je Feld: gepflegte Einträge zuerst, dann weitere verwendete Werte.

        Ein auf Sachgebiete eingeschränkter Benutzer bekommt im Feld „Sachgebiet“ nur seine
        eigenen (seit 3.45.0); verwendete Werte der übrigen Felder kommen ohnehin nur aus den
        Einträgen, die er sehen darf (teamscope).
        """
        result = {item.field.name: [e.value for e in item.entries] for item in self.overview()}
        scope = teamscope.current()
        if scope is not None and "team" in result:
            result["team"] = list(scope.teams)
        return result

    def first(self, name: str) -> str:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT value FROM suggestions WHERE field = ? ORDER BY id LIMIT 1",
                (self.get_field(name).name,),
            ).fetchone()
        return row["value"] if row else ""

    # --- Schreiben ------------------------------------------------------------------------

    def add(self, name: str, raw_values: Iterable[str], *, from_api: bool = False) -> int:
        """Ergänzt Einträge (alle oder keiner); liefert die Zahl der neuen Einträge.

        ``from_api`` wirkt nur im Feld „Server / System“: Systeme, die über die API kommen,
        werden automatisch abgefragt, von Hand eingetragene nicht (seit 2.13.0).
        """
        field = self.get_field(name)
        values = [normalize_value(field, raw) for raw in raw_values if raw.strip()]
        if not values:
            raise ValueError("Der Wert darf nicht leer sein")
        if field.name == SYSTEM_FIELD:
            return self._add_systems(field, values, from_api=from_api)
        added = 0
        with self._db.transaction() as conn:
            # Vergleich in Python: SQLite kennt NOCASE nur für ASCII ("ÜBUNG" und "übung").
            known = {
                row["value"].casefold()
                for row in conn.execute("SELECT value FROM suggestions WHERE field = ?", (name,))
            }
            for value in values:
                key = value.casefold()
                if key in known:
                    continue
                known.add(key)
                conn.execute("INSERT INTO suggestions (field, value) VALUES (?, ?)", (name, value))
                added += 1
        return added

    def _systems(self) -> SystemField:
        if self._system_field is None:
            # Kein stilles Überspringen: Ein Eintrag hier wäre sonst kein System.
            raise RuntimeError(
                "Das Feld „Server / System“ lässt sich nur mit der Anwendung Server / Systeme"
                " ändern: SuggestionStore wurde ohne system_field angelegt"
            )
        return self._system_field

    def _add_systems(
        self, field: SuggestionField, values: list[str], *, from_api: bool = False
    ) -> int:
        """Feld „Server / System“ (seit 1.34.0): Ein neuer Eintrag ist ein neues System.

        Das Anlegen selbst gehört der Anwendung Server / Systeme (SystemField.add).
        """
        names = [_fqdn_or_error(field, value) for value in values]
        systems = self._systems()
        with self._db.transaction() as conn:
            return systems.add(conn, names, from_api=from_api)

    def _rename_system(
        self, field: SuggestionField, old: str, new: str, apply_to_records: bool
    ) -> int:
        """Umbenennen im Feld „Server / System“ ist Umbenennen des Systems (seit 1.34.0).

        Server und Zertifikate verweisen auf das System; ihre Namen ziehen mit, und ein schon
        vorhandener neuer Name führt beide Systeme zusammen (SystemField.rename). Ohne
        ``apply_to_records`` gibt es nichts umzubenennen: Die Liste ist die Liste der Systeme.
        """
        if not apply_to_records:
            self._add_systems(field, [new])
            return 0
        systems = self._systems()
        with self._db.transaction() as conn:
            changed = systems.rename(conn, old, new)
            if changed is None:
                raise ValueError(f"{field.title}: „{old}“ gibt es nicht")
        return changed

    def import_lines(self, name: str, text: str) -> ImportResult:
        """Ergänzt eine Liste aus einem Text mit einem Eintrag je Zeile: alles oder nichts.

        Der Weg der API (POST /api/v1/suggestions/<Liste>): Systeme, die so kommen, werden
        automatisch abgefragt (seit 2.13.0).
        """
        field = self.get_field(name)
        lines = [(number, line) for number, line in enumerate(text.splitlines(), 1) if line.strip()]
        if not lines:
            raise ValueError("Die Datei enthält keine Einträge")
        if len(lines) > MAX_IMPORT_LINES:
            raise ValueError(f"Höchstens {MAX_IMPORT_LINES} Zeilen je Aufruf")
        for number, line in lines:
            try:
                normalize_value(field, line)
            except ValueError as exc:
                raise ValueError(f"Zeile {number}: {exc}") from None
        added = self.add(name, [line for _, line in lines], from_api=True)
        return ImportResult(received=len(lines), added=added, already_present=len(lines) - added)

    def delete(self, name: str, value: str) -> bool:
        """Entfernt nur den Vorschlag; verwendete Werte bleiben unverändert."""
        field = self.get_field(name)
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM suggestions WHERE field = ? AND value = ? COLLATE NOCASE",
                (field.name, value),
            )
        return cursor.rowcount > 0

    def rename(self, name: str, old: str, raw_new: str, *, apply_to_records: bool) -> int:
        """Benennt um, in einer Transaktion über alle Anwendungen; liefert die Zahl der
        angepassten Datensätze. Steht der alte Wert nicht in der Liste, kommt der neue hinzu."""
        field = self.get_field(name)
        new = normalize_value(field, raw_new)
        if field.name == SYSTEM_FIELD:
            return self._rename_system(field, old, _fqdn_or_error(field, new), apply_to_records)
        changed = 0
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            exists = conn.execute(
                "SELECT id FROM suggestions WHERE field = ? AND value = ? COLLATE NOCASE",
                (name, old),
            ).fetchone()
            # Vergleich in Python: SQLite kennt NOCASE nur für ASCII.
            others = [
                row
                for row in conn.execute(
                    "SELECT id, value FROM suggestions WHERE field = ?", (name,)
                ).fetchall()
                if row["value"].casefold() == new.casefold()
            ]
            if exists is not None:
                for row in others:
                    if row["id"] != exists["id"]:
                        conn.execute("DELETE FROM suggestions WHERE id = ?", (row["id"],))
                conn.execute("UPDATE suggestions SET value = ? WHERE id = ?", (new, exists["id"]))
            elif not others:
                conn.execute("INSERT INTO suggestions (field, value) VALUES (?, ?)", (name, new))
            if apply_to_records:
                for source in field.sources:
                    if not source.rename:
                        continue
                    try:
                        changed += _rename_in_records(conn, field, source, old, new, now)
                    except sqlite3.IntegrityError as exc:
                        # Servernamen sind eindeutig: Die Transaktion nimmt alles zurück.
                        raise ValueError(f"{field.title}: „{new}“ gibt es bereits") from exc
                if field.name == TEAM_FIELD:
                    _rename_user_teams(conn, old, new)
                    # Der Schalter „eingeschränkt“ und offene Anfragen folgen dem Namen.
                    teamrestrictions.rename(conn, old, new)
                    _rename_team_requests(conn, old, new)
                    _rename_in_subscriptions(conn, old, new)
                    _rename_in_reports(conn, old, new)
                    _rename_in_task_templates(conn, old, new)
        return changed


def _rename_in_subscriptions(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Der Teamfilter der Abonnements (Meldungen und Berichte), Zertifikatsanfragen,
    Git-Repositories und der Verlauf der Alarme folgen dem Namen."""
    for table in (
        "user_subscriptions",
        "report_subscriptions",
        "certificate_requests",
        "alert_history",
        "git_repos",
    ):
        for row in conn.execute(f"SELECT id, team FROM {table}").fetchall():  # noqa: S608 - feste Namen
            if row["team"].casefold() == old.casefold():
                conn.execute(f"UPDATE {table} SET team = ? WHERE id = ?", (new, row["id"]))  # noqa: S608 - feste Namen


def _rename_in_task_templates(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Vorlagen der Aufgaben folgen dem Namen. Hat das Zielteam schon eine Vorlage gleichen Namens,
    trägt die hinzugekommene ihr bisheriges Team im Namen."""
    for table in ("task_templates", "task_checklist_templates"):
        rows = conn.execute(f"SELECT id, team, name FROM {table}").fetchall()  # noqa: S608 - feste Namen
        moving = [row for row in rows if row["team"].casefold() == old.casefold()]
        ids = {row["id"] for row in moving}
        taken = {
            row["name"].casefold()
            for row in rows
            if row["team"].casefold() == new.casefold() and row["id"] not in ids
        }
        for row in moving:
            base = name = row["name"]
            number = 1
            while name.casefold() in taken:
                number += 1
                name = f"{base} ({old})" if number == 2 else f"{base} ({old} {number})"
            taken.add(name.casefold())
            conn.execute(
                f"UPDATE {table} SET team = ?, name = ? WHERE id = ?",  # noqa: S608 - feste Namen
                (new, name, row["id"]),
            )


def _rename_in_reports(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Der festgehaltene Bestand der Berichte und ihre Anmerkungen folgen dem Namen; gab es
    den neuen schon, zählen beide Bestände zusammen. Vergleich in Python: SQLite
    kennt NOCASE nur für ASCII."""
    old_key = old.casefold()
    # Hat der neue Name zu Bericht und Zeitraum schon eine Anmerkung, bleibt die alte liegen.
    for row in conn.execute("SELECT id, team FROM report_notes").fetchall():
        if row["team"].casefold() == old_key:
            conn.execute(
                "UPDATE OR IGNORE report_notes SET team = ? WHERE id = ?", (new, row["id"])
            )
    names = [row["team"] for row in conn.execute("SELECT DISTINCT team FROM report_daily")]
    for name in names:
        if name.casefold() != old_key or name == new:
            continue
        rows = conn.execute(
            "SELECT day, name, value FROM report_daily WHERE team = ?", (name,)
        ).fetchall()
        conn.execute("DELETE FROM report_daily WHERE team = ?", (name,))
        conn.executemany(
            "INSERT INTO report_daily (day, team, name, value) VALUES (?, ?, ?, ?)"
            " ON CONFLICT DO UPDATE SET value = value + excluded.value",
            [(row["day"], new, row["name"], row["value"]) for row in rows],
        )


def _rename_team_requests(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Offene Anfragen auf das umbenannte Sachgebiet gelten dem neuen Namen (teamrequests.py)."""
    old_key = old.casefold()
    rows = conn.execute("SELECT id, team FROM team_requests WHERE status = 'open'").fetchall()
    for row in rows:
        if row["team"].casefold() == old_key and row["team"] != new:
            conn.execute("UPDATE team_requests SET team = ? WHERE id = ?", (new, row["id"]))


def _rename_user_teams(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Eingeschränkte Benutzer behalten ihr umbenanntes Sachgebiet (seit 3.45.0).

    Vergleich in Python wie oben: NOCASE kennt nur ASCII.
    """
    old_key = old.casefold()
    rows = conn.execute("SELECT user_id, team, leads FROM user_teams").fetchall()
    for row in rows:
        if row["team"].casefold() != old_key or row["team"] == new:
            continue
        conn.execute(
            "DELETE FROM user_teams WHERE user_id = ? AND team = ?", (row["user_id"], row["team"])
        )
        conn.execute(
            # Mit ``leads``: Bis 4.3.0 verlor eine Leitung beim Umbenennen ihren Haken.
            "INSERT INTO user_teams (user_id, team, leads) VALUES (?, ?, ?)"
            " ON CONFLICT DO UPDATE SET leads = max(leads, excluded.leads)",
            (row["user_id"], new, row["leads"]),
        )


def _fqdn_or_error(field: SuggestionField, value: str) -> str:
    name = hostnames.normalize(value)
    if not hostnames.is_fqdn(name):
        raise ValueError(
            f"{field.title}: „{name}“ ist kein vollständiger Name (FQDN),"
            " z. B. server01.example.org"
        )
    return name


def _rename_in_records(
    conn: sqlite3.Connection,
    field: SuggestionField,
    source: Source,
    old: str,
    new: str,
    now: str,
) -> int:
    old_key = old.casefold()
    updates: list[tuple[str, str, int]] = []
    rows = conn.execute(
        f"SELECT id, {source.column} AS value FROM {source.table}"  # noqa: S608
        f" WHERE {source.column} != ''"
    )
    for row in rows:
        current = row["value"]
        if field.multi:
            items = split_list(current)
            if not any(item.casefold() == old_key for item in items):
                continue
            replaced = ", ".join(new if item.casefold() == old_key else item for item in items)
            updated = normalize_list(replaced, field.title)
        else:
            if current.casefold() != old_key:
                continue
            updated = new
        if updated != current:
            updates.append((updated, now, row["id"]))
    if source.touch:
        conn.executemany(
            f"UPDATE {source.table} SET {source.column} = ?, updated_at = ? WHERE id = ?",  # noqa: S608
            updates,
        )
    else:
        conn.executemany(
            f"UPDATE {source.table} SET {source.column} = ? WHERE id = ?",  # noqa: S608
            [(value, row_id) for value, _now, row_id in updates],
        )
    return len(updates)


def team_choices_for(database: Database, enabled_apps: Iterable[str]) -> Callable[[], list[str]]:
    """Vorschläge für das Feld „Sachgebiet“ einer Anwendung (seit 3.45.0).

    Für Anwendungen, die das Feld neu bekommen und sonst keine Vorschlagslisten nutzen; liest bei
    jedem Aufruf neu, damit eine Änderung der Liste sofort im Formular steht.
    """
    store = SuggestionStore(database, enabled_apps)
    return lambda: store.for_forms().get("team", [])
