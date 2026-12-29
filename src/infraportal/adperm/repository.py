"""Daten der AD-Berechtigungen: Konfiguration (Mandanten, Applikationen, Gruppen) und Aufträge."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now

MAX_NAME = 200


class ConfigEditError(ValueError):
    """Ungültige Eingabe in der Konfiguration; die Meldung ist für die Anzeige.

    ``field`` nennt das Feld im Formular "Mandant anlegen"; die Seite zeigt den Fehler dann
    am Feld (``errors`` wie bei fielderrors.FormError).
    """

    def __init__(self, message: str, field: str = "") -> None:
        super().__init__(message)
        self.errors = {field: message} if field else {}


@dataclass(frozen=True)
class Group:
    id: int
    name: str


@dataclass(frozen=True)
class Application:
    id: int
    name: str
    groups: tuple[Group, ...] = ()
    team: str = ""
    """Sachgebiet (seit 3.45.0); leer an älteren Applikationen, bis es jemand setzt."""


@dataclass(frozen=True)
class Tenant:
    id: int
    name: str
    domain: str
    number: str
    applications: tuple[Application, ...] = ()


@dataclass(frozen=True)
class Order:
    id: int
    created_at: datetime
    actor: str
    start_user: str
    tenant: str
    tenant_number: str
    ad_group: str
    action: str
    username: str
    display_name: str
    csv_file: str
    domain: str = ""
    """Domäne des Auftrags; leer, wenn sie nicht gespeichert und nicht eindeutig ist."""
    checked_at: datetime | None = None
    """Letzte gelungene Prüfung gegen das AD (adperm/verify.py)."""
    done_at: datetime | None = None
    """Wann das Portal den Auftrag zum ersten Mal umgesetzt vorfand."""
    problem: str = ""


@dataclass(frozen=True)
class DeleteImpact:
    """Was das Löschen eines Eintrags mitnimmt (Bestätigungsseite, Änderungsprotokoll)."""

    kind: str
    name: str
    parent: str = ""
    applications: int = 0
    groups: int = 0

    @property
    def title(self) -> str:
        return {"tenant": "Mandant", "application": "Applikation", "group": "AD-Gruppe"}[self.kind]

    @property
    def label(self) -> str:
        return f"{self.title} {self.name}" + (f" ({self.parent})" if self.parent else "")


def _clean(value: str | None, title: str) -> str:
    cleaned = " ".join((value or "").split())
    if not cleaned:
        raise ConfigEditError(f"{title} darf nicht leer sein.")
    if len(cleaned) > MAX_NAME:
        raise ConfigEditError(f"{title}: höchstens {MAX_NAME} Zeichen.")
    return cleaned


def clean_domain(value: str | None) -> str:
    domain = _clean(value, "Domäne").lower().rstrip(".")
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain):
        raise ConfigEditError(f"{domain!r} ist keine Domäne (z. B. firma.example).")
    return domain


class AdRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    # -- Konfiguration lesen --

    def tenants(self) -> list[Tenant]:
        with self._db.read_snapshot() as conn:
            tenants = conn.execute(
                "SELECT id, name, domain, number FROM ad_tenants ORDER BY name COLLATE NOCASE"
            ).fetchall()
            apps = conn.execute(
                "SELECT id, tenant_id, name, team FROM ad_applications ORDER BY name COLLATE NOCASE"
            ).fetchall()
            groups = conn.execute(
                "SELECT id, application_id, name FROM ad_groups ORDER BY name COLLATE NOCASE"
            ).fetchall()
        groups_by_app: dict[int, list[Group]] = {}
        for row in groups:
            groups_by_app.setdefault(row["application_id"], []).append(
                Group(row["id"], row["name"])
            )
        apps_by_tenant: dict[int, list[Application]] = {}
        for row in apps:
            apps_by_tenant.setdefault(row["tenant_id"], []).append(
                Application(
                    row["id"],
                    row["name"],
                    tuple(groups_by_app.get(row["id"], ())),
                    team=row["team"],
                )
            )
        return [
            Tenant(
                row["id"],
                row["name"],
                row["domain"],
                row["number"],
                tuple(apps_by_tenant.get(row["id"], ())),
            )
            for row in tenants
        ]

    def find(
        self, tenant_id: int | None, application_id: int | None = None, group_id: int | None = None
    ) -> tuple[Tenant | None, Application | None, Group | None]:
        """Die Auswahl nur, wenn sie zusammenpasst (Gruppe gehört zur Applikation usw.)."""
        tenant = next((t for t in self.tenants() if t.id == tenant_id), None)
        app = (
            next((a for a in tenant.applications if a.id == application_id), None)
            if tenant
            else None
        )
        group = next((g for g in app.groups if g.id == group_id), None) if app else None
        return tenant, app, group

    def impact(self, kind: str, item_id: int | None) -> DeleteImpact | None:
        """Name des Eintrags und wie viel mit ihm gelöscht würde; None, wenn es ihn nicht gibt."""
        for tenant in self.tenants():
            if kind == "tenant" and tenant.id == item_id:
                return DeleteImpact(
                    kind,
                    tenant.name,
                    applications=len(tenant.applications),
                    groups=sum(len(a.groups) for a in tenant.applications),
                )
            for app in tenant.applications:
                if kind == "application" and app.id == item_id:
                    return DeleteImpact(kind, app.name, tenant.name, groups=len(app.groups))
                for group in app.groups:
                    if kind == "group" and group.id == item_id:
                        return DeleteImpact(kind, group.name, f"{tenant.name} / {app.name}")
        return None

    # -- Konfiguration ändern --

    def add_tenant(self, name: str, domain: str, number: str) -> int:
        try:
            name = _clean(name, "Mandant")
        except ConfigEditError as exc:
            raise ConfigEditError(str(exc), "name") from exc
        if "," in name or ";" in name:
            # Gleiche Regel wie die Vorschlagsliste Mandant, deren Einträge er teilt.
            raise ConfigEditError("Mandant: kein Komma oder Semikolon im Namen.", "name")
        try:
            domain = clean_domain(domain)
        except ConfigEditError as exc:
            raise ConfigEditError(str(exc), "domain") from exc
        try:
            number = _clean(number, "Mandant-Nr")
        except ConfigEditError as exc:
            raise ConfigEditError(str(exc), "number") from exc
        try:
            with self._db.transaction() as conn:
                return (
                    conn.execute(
                        "INSERT INTO ad_tenants (name, domain, number) VALUES (?, ?, ?)",
                        (name, domain, number),
                    ).lastrowid
                    or 0
                )
        except sqlite3.IntegrityError as exc:
            raise ConfigEditError(f"Mandant {name!r} gibt es schon.", "name") from exc

    def set_tenant_number(self, tenant_id: int, number: str) -> str:
        """Berichtigt die Mandant-Nr und gibt den gespeicherten Wert zurück (seit 5.0.0).

        Sie gilt ab dem nächsten Auftrag; geschriebene Dateien und die Liste der Aufträge
        behalten die Nummer, mit der sie entstanden sind.
        """
        try:
            number = _clean(number, "Mandant-Nr")
        except ConfigEditError as exc:
            raise ConfigEditError(str(exc), f"number-t{tenant_id}") from exc
        with self._db.transaction() as conn:
            changed = conn.execute(
                "UPDATE ad_tenants SET number = ? WHERE id = ?", (number, tenant_id)
            ).rowcount
        if not changed:
            raise ConfigEditError("Den Eintrag gibt es nicht mehr.")
        return number

    def add_application(self, tenant_id: int, name: str, team: str = "") -> int:
        name = _clean(name, "Applikation")
        try:
            with self._db.transaction() as conn:
                return (
                    conn.execute(
                        "INSERT INTO ad_applications (tenant_id, name, team) VALUES (?, ?, ?)",
                        (tenant_id, name, team),
                    ).lastrowid
                    or 0
                )
        except sqlite3.IntegrityError as exc:
            raise ConfigEditError(
                f"Applikation {name!r} gibt es bei diesem Mandanten schon."
            ) from exc

    def set_application_team(self, application_id: int, team: str) -> bool:
        with self._db.transaction() as conn:
            return (
                conn.execute(
                    "UPDATE ad_applications SET team = ? WHERE id = ?", (team, application_id)
                ).rowcount
                > 0
            )

    def add_group(self, application_id: int, name: str) -> int:
        name = _clean(name, "AD-Gruppe")
        try:
            with self._db.transaction() as conn:
                return (
                    conn.execute(
                        "INSERT INTO ad_groups (application_id, name) VALUES (?, ?)",
                        (application_id, name),
                    ).lastrowid
                    or 0
                )
        except sqlite3.IntegrityError as exc:
            raise ConfigEditError(
                f"AD-Gruppe {name!r} gibt es bei dieser Applikation schon."
            ) from exc

    def delete(self, kind: str, item_id: int) -> bool:
        table = {"tenant": "ad_tenants", "application": "ad_applications", "group": "ad_groups"}[
            kind
        ]
        with self._db.transaction() as conn:
            return conn.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,)).rowcount > 0  # noqa: S608

    # -- Aufträge --

    def record_orders(self, orders: list[dict[str, str]]) -> None:
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            for o in orders:
                domain = o.get("domain", "")
                # Ein Auftrag entsteht nur, wenn er etwas ändert: Wird jemand entfernt, war er
                # Mitglied, ein offenes Hinzufügen davor ist also umgesetzt (und umgekehrt). Später
                # ließe sich das nicht mehr feststellen.
                conn.execute(
                    "UPDATE ad_order_checks SET done_at = ?, checked_at = ?, problem = ''"
                    " WHERE done_at IS NULL AND domain <> '' AND domain = ? COLLATE NOCASE"
                    " AND order_id IN (SELECT id FROM ad_orders WHERE ad_group = ? COLLATE NOCASE"
                    " AND username = ? COLLATE NOCASE AND action <> ?)",
                    (now, now, domain, o["ad_group"], o["username"], o["action"]),
                )
                order_id = conn.execute(
                    "INSERT INTO ad_orders (created_at, actor, start_user, tenant, tenant_number,"
                    " ad_group, action, username, display_name, csv_file)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        now,
                        o["actor"],
                        o["start_user"],
                        o["tenant"],
                        o["tenant_number"],
                        o["ad_group"],
                        o["action"],
                        o["username"],
                        o["display_name"],
                        o["csv_file"],
                    ),
                ).lastrowid
                conn.execute(
                    "INSERT INTO ad_order_checks (order_id, domain) VALUES (?, ?)",
                    (order_id, domain),
                )

    def orders(self, limit: int = 200) -> list[Order]:
        return self._orders("ORDER BY o.id DESC LIMIT ?", (limit,))

    def open_orders(self, since: datetime, limit: int = 5000) -> list[Order]:
        """Aufträge ab ``since``, die das Portal noch nicht umgesetzt vorfand; älteste zuerst."""
        return self._orders(
            "WHERE o.created_at >= ? AND c.done_at IS NULL ORDER BY o.id LIMIT ?",
            (to_db_timestamp(since), limit),
        )

    def _orders(self, tail: str, params: tuple[object, ...]) -> list[Order]:
        # Ohne gespeicherte Domäne zählt die des Mandanten, wenn Name und Nummer noch passen
        # (der Name ist eindeutig); sonst bleibt sie leer und der Auftrag „nicht prüfbar“.
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT o.*, COALESCE(NULLIF(c.domain, ''), t.domain, '') AS domain,"  # noqa: S608 - tail: feste Texte oben
                " c.checked_at, c.done_at, COALESCE(c.problem, '') AS problem FROM ad_orders o"
                " LEFT JOIN ad_order_checks c ON c.order_id = o.id"
                " LEFT JOIN ad_tenants t ON t.name = o.tenant AND t.number = o.tenant_number "
                + tail,
                params,
            ).fetchall()
        return [
            Order(
                id=row["id"],
                created_at=from_db_timestamp(row["created_at"]),
                actor=row["actor"],
                start_user=row["start_user"],
                tenant=row["tenant"],
                tenant_number=row["tenant_number"],
                ad_group=row["ad_group"],
                action=row["action"],
                username=row["username"],
                display_name=row["display_name"],
                csv_file=row["csv_file"],
                domain=row["domain"],
                checked_at=from_db_timestamp(row["checked_at"]) if row["checked_at"] else None,
                done_at=from_db_timestamp(row["done_at"]) if row["done_at"] else None,
                problem=row["problem"],
            )
            for row in rows
        ]

    def mark_checked(self, order_ids: list[int], at: datetime, *, problem: str = "") -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT INTO ad_order_checks (order_id, checked_at, problem) VALUES (?, ?, ?)"
                " ON CONFLICT(order_id) DO UPDATE SET checked_at = excluded.checked_at,"
                " problem = excluded.problem",
                [(order_id, to_db_timestamp(at), problem) for order_id in order_ids],
            )

    def mark_done(self, order_ids: list[int], at: datetime) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "UPDATE ad_order_checks SET done_at = ? WHERE order_id = ? AND done_at IS NULL",
                [(to_db_timestamp(at), order_id) for order_id in order_ids],
            )
