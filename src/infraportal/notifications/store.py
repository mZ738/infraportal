"""Eigene Ziele und Abonnements (seit 3.44.0).

Ziele eines Benutzers liegen wie die der Verwaltung verschlüsselt (``enc:v1:``); die Prüfung der
Eingaben ist dieselbe (``monitoring.receivers``). Ein Abonnement gehört entweder einem Benutzer
und geht an eines seiner Ziele oder hängt an einem Ziel der Verwaltung (``user_id`` leer).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from .. import teamscope
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..lists import normalize_list, split_list
from ..monitoring.receivers import (
    SEVERITY_TITLES,
    SEVERITY_WARNING,
    Receiver,
    ReceiverError,
    ReceiverInput,
    ReceiverStore,
)
from ..repository import ROLE_ADMIN
from ..secretstore import SecretBox
from ..team_term import TERM
from ..teamrestrictions import restricted_sql
from .areas import AREAS

MODE_NOW = "sofort"
MODE_WEEKLY = "woechentlich"
MODE_TITLES = {MODE_NOW: "sofort", MODE_WEEKLY: "wöchentlich"}
MAX_OBJECTS = 200
MAX_RECEIVERS_PER_USER = 20
MAX_SUBSCRIPTIONS_PER_OWNER = 200


class SubscriptionError(ValueError):
    """Eingabe eines Abonnements ungültig; ``field`` nennt das Feld."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name


@dataclass(frozen=True)
class UserReceiver(Receiver):
    user_id: int = 0
    is_default: bool = False


@dataclass(frozen=True)
class Subscription:
    id: int
    user_id: int | None
    user_receiver_id: int | None
    monitor_receiver_id: int | None
    area: str
    mode: str
    min_severity: str
    objects: tuple[tuple[str, str], ...]
    """(Art, Kennung), z. B. ("lizenz", "12"); leer = der ganze Bereich."""
    tenants: tuple[str, ...]
    team: str
    enabled: bool
    created_by: str
    updated_at: datetime
    receiver_name: str = ""
    owner: str = ""
    """Benutzername des Besitzers; leer bei einem Ziel der Verwaltung."""
    owner_teams: tuple[str, ...] | None = None
    """Seit 3.45.0: Sachgebiete eines eingeschränkten Besitzers; None = nicht eingeschränkt.
    Routing und Wochenübersicht lassen dann nur Einträge dieser Sachgebiete durch."""

    @property
    def area_title(self) -> str:
        area = AREAS.get(self.area)
        return area.title if area else self.area

    @property
    def mode_title(self) -> str:
        return MODE_TITLES.get(self.mode, self.mode)

    @property
    def severity_title(self) -> str:
        return SEVERITY_TITLES.get(self.min_severity, self.min_severity)

    def covers(self, area: str, kind: str, key: str) -> bool:
        """Ob dieses Abonnement einen Eintrag ganz trifft (ohne Filter nach Mandant/Sachgebiet)."""
        if self.area != area or not self.enabled or self.tenants or self.team:
            return False
        return not self.objects or (kind, key) in self.objects


@dataclass(frozen=True)
class SubscriptionInput:
    area: str
    mode: str = MODE_NOW
    min_severity: str = SEVERITY_WARNING
    objects: tuple[tuple[str, str], ...] = ()
    tenants: str = ""
    team: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class Recipient:
    """Was das Routing über den Besitzer eines Abonnements wissen muss."""

    username: str
    is_admin: bool
    disabled: bool
    apps: frozenset[str] = field(default_factory=frozenset)

    def can_see(self, app: str) -> bool:
        return not self.disabled and (self.is_admin or app in self.apps)


def users_with_receiver(database: Database) -> set[int]:
    """Benutzer mit eingeschaltetem Standardziel (seit 3.47.0, Anwendung Aufgaben: Hinweis
    „erhält keine Benachrichtigung“). Die Aufgaben schicken nur an das Standardziel
    (``UserReceiverStore.default_for``); bis zur Stufe 2 zählte jedes eingeschaltete Ziel. Ob das
    Ziel zustellt, prüft das nicht."""
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT user_id FROM user_receivers WHERE enabled = 1 AND is_default = 1"
        )
        return {row[0] for row in rows}


class UserReceiverStore(ReceiverStore):
    """Ziele der Benutzer; Prüfung und Verschlüsselung wie bei den Zielen der Verwaltung."""

    def __init__(self, database: Database, box: Callable[[], SecretBox]) -> None:
        super().__init__(database, box)

    @staticmethod
    def _user_row(row: sqlite3.Row) -> UserReceiver:
        return UserReceiver(
            id=row["id"],
            name=row["name"],
            kind=row["kind"],
            address=row["address"],
            has_secret=bool(row["secret"]),
            has_token=bool(row["token"]),
            min_severity=SEVERITY_WARNING,
            watchdog=False,
            enabled=bool(row["enabled"]),
            updated_at=from_db_timestamp(row["updated_at"]),
            secret=row["secret"],
            token=row["token"],
            user_id=row["user_id"],
            is_default=bool(row["is_default"]),
        )

    def for_user(self, user_id: int) -> list[UserReceiver]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM user_receivers WHERE user_id = ? ORDER BY name", (user_id,)
            ).fetchall()
        return [self._user_row(r) for r in rows]

    def everything(self) -> list[UserReceiver]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM user_receivers ORDER BY user_id, name").fetchall()
        return [self._user_row(r) for r in rows]

    def get_for(self, user_id: int, receiver_id: int) -> UserReceiver | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_receivers WHERE id = ? AND user_id = ?",
                (receiver_id, user_id),
            ).fetchone()
        return self._user_row(row) if row else None

    def default_for(self, user_id: int) -> UserReceiver | None:
        return next((r for r in self.for_user(user_id) if r.is_default and r.enabled), None)

    def add_for(self, user_id: int, data: ReceiverInput) -> int:
        values = self._validated(data, None)
        now = to_db_timestamp(utc_now())
        try:
            with self._db.transaction() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM user_receivers WHERE user_id = ?", (user_id,)
                ).fetchone()[0]
                if count >= MAX_RECEIVERS_PER_USER:
                    raise ReceiverError("name", f"Höchstens {MAX_RECEIVERS_PER_USER} Ziele.")
                cursor = conn.execute(
                    "INSERT INTO user_receivers (user_id, name, kind, address, secret, token,"
                    " is_default, enabled, created_at, updated_at) VALUES (:user_id, :name, :kind,"
                    " :address, :secret, :token, :is_default, :enabled, :now, :now)",
                    {
                        **{k: values[k] for k in ("name", "kind", "address", "secret", "token")},
                        "enabled": values["enabled"],
                        "user_id": user_id,
                        # Das erste Ziel ist gleich das Standardziel der Glocke.
                        "is_default": int(count == 0),
                        "now": now,
                    },
                )
        except sqlite3.IntegrityError:
            raise ReceiverError("name", "Ein Ziel mit diesem Namen gibt es schon.") from None
        return int(cursor.lastrowid or 0)

    def update_for(
        self, user_id: int, receiver_id: int, data: ReceiverInput, *, drop_token: bool = False
    ) -> None:
        existing = self.get_for(user_id, receiver_id)
        if existing is None:
            raise KeyError(receiver_id)
        values = self._validated(data, existing)
        if drop_token:
            values["token"] = ""
        try:
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE user_receivers SET name = :name, kind = :kind, address = :address,"
                    " secret = :secret, token = :token, enabled = :enabled, updated_at = :now"
                    " WHERE id = :id AND user_id = :user_id",
                    {
                        **{k: values[k] for k in ("name", "kind", "address", "secret", "token")},
                        "enabled": values["enabled"],
                        "now": to_db_timestamp(utc_now()),
                        "id": receiver_id,
                        "user_id": user_id,
                    },
                )
        except sqlite3.IntegrityError:
            raise ReceiverError("name", "Ein Ziel mit diesem Namen gibt es schon.") from None

    def delete_for(self, user_id: int, receiver_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM user_receivers WHERE id = ? AND user_id = ?", (receiver_id, user_id)
            )
            if (
                cursor.rowcount
                and not conn.execute(
                    "SELECT 1 FROM user_receivers WHERE user_id = ? AND is_default = 1", (user_id,)
                ).fetchone()
            ):
                # Ohne Standardziel nimmt die Glocke das nächste vorhandene.
                conn.execute(
                    "UPDATE user_receivers SET is_default = 1 WHERE id = (SELECT id FROM"
                    " user_receivers WHERE user_id = ? ORDER BY name LIMIT 1)",
                    (user_id,),
                )
        return cursor.rowcount > 0

    def set_default(self, user_id: int, receiver_id: int) -> bool:
        with self._db.transaction() as conn:
            if not conn.execute(
                "SELECT 1 FROM user_receivers WHERE id = ? AND user_id = ?",
                (receiver_id, user_id),
            ).fetchone():
                return False
            conn.execute(
                "UPDATE user_receivers SET is_default = (id = ?) WHERE user_id = ?",
                (receiver_id, user_id),
            )
        return True


def _objects_json(objects: Iterable[tuple[str, str]]) -> str:
    return json.dumps([f"{kind}:{key}" for kind, key in objects], ensure_ascii=False)


def _objects(raw: str) -> tuple[tuple[str, str], ...]:
    try:
        items = json.loads(raw)
    except ValueError:
        return ()
    result: list[tuple[str, str]] = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str) and ":" in item:
            kind, _, key = item.partition(":")
            result.append((kind, key))
    return tuple(result)


_SELECT = (
    "SELECT s.*, COALESCE(ur.name, mr.name, '') AS receiver_name, COALESCE(u.username, '')"  # noqa: S608 - fester Ausdruck
    " AS owner, u.role AS owner_role,"
    f" CASE WHEN u.id IS NULL THEN 0 ELSE {restricted_sql('u')} END AS owner_restricted,"
    " (SELECT group_concat(t.team, char(31)) FROM user_teams t WHERE t.user_id = s.user_id)"
    " AS owner_teams FROM user_subscriptions s"
    " LEFT JOIN user_receivers ur ON ur.id = s.user_receiver_id"
    " LEFT JOIN monitor_receivers mr ON mr.id = s.monitor_receiver_id"
    " LEFT JOIN users u ON u.id = s.user_id"
)


def _owner_teams(row: sqlite3.Row) -> tuple[str, ...] | None:
    if not row["owner_restricted"] or row["owner_role"] == ROLE_ADMIN:
        return None
    return tuple(sorted(filter(None, (row["owner_teams"] or "").split(chr(31)))))


class SubscriptionStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @staticmethod
    def _row(row: sqlite3.Row) -> Subscription:
        return Subscription(
            id=row["id"],
            user_id=row["user_id"],
            user_receiver_id=row["user_receiver_id"],
            monitor_receiver_id=row["monitor_receiver_id"],
            area=row["area"],
            mode=row["mode"],
            min_severity=row["min_severity"],
            objects=_objects(row["objects"]),
            tenants=split_list(row["tenants"]),
            team=row["team"],
            enabled=bool(row["enabled"]),
            created_by=row["created_by"],
            updated_at=from_db_timestamp(row["updated_at"]),
            receiver_name=row["receiver_name"],
            owner=row["owner"],
            owner_teams=_owner_teams(row),
        )

    def everything(self) -> list[Subscription]:
        with self._db.connect() as conn:
            rows = conn.execute(f"{_SELECT} ORDER BY owner, s.area, s.id").fetchall()
        return [self._row(r) for r in rows]

    def for_user(self, user_id: int) -> list[Subscription]:
        with self._db.connect() as conn:
            rows = conn.execute(
                f"{_SELECT} WHERE s.user_id = ? ORDER BY s.area, s.id",
                (user_id,),
            ).fetchall()
        return [self._row(r) for r in rows]

    def for_monitor_receiver(self, receiver_id: int) -> list[Subscription]:
        with self._db.connect() as conn:
            rows = conn.execute(
                f"{_SELECT} WHERE s.monitor_receiver_id = ? ORDER BY s.area, s.id",
                (receiver_id,),
            ).fetchall()
        return [self._row(r) for r in rows]

    def get(self, subscription_id: int) -> Subscription | None:
        with self._db.connect() as conn:
            row = conn.execute(
                f"{_SELECT} WHERE s.id = ?",
                (subscription_id,),
            ).fetchone()
        return self._row(row) if row else None

    def choices(self, area: str) -> dict[str, list[tuple[str, str]]]:
        """Auswahl je Art des Bereichs: (Kennung, Anzeige)."""
        found = AREAS.get(area)
        if found is None:
            return {}
        with self._db.connect() as conn:
            return {sel.kind: sel.choices(conn) for sel in found.selections}

    def _validated(self, data: SubscriptionInput) -> dict[str, object]:
        area = AREAS.get(data.area)
        if area is None:
            raise SubscriptionError("area", "Bitte einen Bereich wählen.")
        if data.mode not in MODE_TITLES:
            raise SubscriptionError("mode", "Unbekannte Art.")
        if area.event and data.mode != MODE_NOW:
            raise SubscriptionError(
                "mode", "Diesen Bereich gibt es nur „sofort“: eine Nachricht je Ereignis."
            )
        if data.min_severity not in SEVERITY_TITLES:
            raise SubscriptionError("min_severity", "Unbekannte Stufe.")
        if len(data.objects) > MAX_OBJECTS:
            raise SubscriptionError("objects", f"Höchstens {MAX_OBJECTS} Einträge.")
        known = self.choices(data.area)
        objects: list[tuple[str, str]] = []
        for kind, key in data.objects:
            if area.selection(kind) is None or key not in {k for k, _ in known.get(kind, [])}:
                raise SubscriptionError("objects", "Ein gewählter Eintrag existiert nicht mehr.")
            if (kind, key) not in objects:
                objects.append((kind, key))
        try:
            tenants = normalize_list(data.tenants, "Mandant") if area.tenants else ""
        except ValueError as exc:
            raise SubscriptionError("tenants", str(exc)) from None
        team = " ".join(data.team.split())
        if len(team) > 200:
            raise SubscriptionError("team", "Höchstens 200 Zeichen.")
        if team and not teamscope.allows(team):
            raise SubscriptionError("team", f"Nur eigene {TERM.many} möglich.")
        return {
            "area": data.area,
            "mode": data.mode,
            "min_severity": data.min_severity,
            "objects": _objects_json(objects),
            "tenants": tenants,
            "team": team,
            "enabled": int(data.enabled),
        }

    def add(
        self,
        data: SubscriptionInput,
        *,
        created_by: str,
        user_id: int | None = None,
        user_receiver_id: int | None = None,
        monitor_receiver_id: int | None = None,
    ) -> int:
        """Für einen Benutzer (``user_id`` und eines seiner Ziele) oder ein Ziel der Verwaltung."""
        values = self._validated(data)
        if (user_receiver_id is None) == (monitor_receiver_id is None):
            raise SubscriptionError("receiver", "Bitte ein Ziel wählen.")
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            if (
                user_receiver_id is not None
                and not conn.execute(
                    "SELECT 1 FROM user_receivers WHERE id = ? AND user_id = ?",
                    (user_receiver_id, user_id),
                ).fetchone()
            ):
                raise SubscriptionError("receiver", "Bitte ein eigenes Ziel wählen.")
            if (
                monitor_receiver_id is not None
                and not conn.execute(
                    "SELECT 1 FROM monitor_receivers WHERE id = ?", (monitor_receiver_id,)
                ).fetchone()
            ):
                raise SubscriptionError("receiver", "Das Ziel gibt es nicht mehr.")
            owner_count = conn.execute(
                "SELECT COUNT(*) FROM user_subscriptions WHERE user_id IS ?"
                " AND monitor_receiver_id IS ?",
                (user_id, monitor_receiver_id),
            ).fetchone()[0]
            if owner_count >= MAX_SUBSCRIPTIONS_PER_OWNER:
                raise SubscriptionError(
                    "area", f"Höchstens {MAX_SUBSCRIPTIONS_PER_OWNER} Abonnements."
                )
            cursor = conn.execute(
                "INSERT INTO user_subscriptions (user_id, user_receiver_id, monitor_receiver_id,"
                " area, mode, min_severity, objects, tenants, team, enabled, created_by,"
                " created_at, updated_at) VALUES (:user_id, :user_receiver_id,"
                " :monitor_receiver_id, :area, :mode, :min_severity, :objects, :tenants, :team,"
                " :enabled, :created_by, :now, :now)",
                {
                    **values,
                    "user_id": user_id if user_receiver_id is not None else None,
                    "user_receiver_id": user_receiver_id,
                    "monitor_receiver_id": monitor_receiver_id,
                    "created_by": created_by,
                    "now": now,
                },
            )
        return int(cursor.lastrowid or 0)

    def update(self, subscription_id: int, data: SubscriptionInput, receiver_id: int) -> None:
        """Bereich, Filter, Stufe, Art und Ziel ändern. Das Ziel bleibt in derselben Art
        (eigenes Ziel des Besitzers bzw. Ziel der Verwaltung)."""
        values = self._validated(data)
        existing = self.get(subscription_id)
        if existing is None:
            raise KeyError(subscription_id)
        with self._db.transaction() as conn:
            if existing.user_receiver_id is not None:
                if not conn.execute(
                    "SELECT 1 FROM user_receivers WHERE id = ? AND user_id = ?",
                    (receiver_id, existing.user_id),
                ).fetchone():
                    raise SubscriptionError("receiver", "Bitte ein eigenes Ziel wählen.")
            else:
                if not conn.execute(
                    "SELECT 1 FROM monitor_receivers WHERE id = ?", (receiver_id,)
                ).fetchone():
                    raise SubscriptionError("receiver", "Das Ziel gibt es nicht mehr.")
            params = {
                **values,
                "now": to_db_timestamp(utc_now()),
                "receiver": receiver_id,
                "id": subscription_id,
            }
            conn.execute(
                "UPDATE user_subscriptions SET area = :area, mode = :mode,"
                " min_severity = :min_severity, objects = :objects, tenants = :tenants,"
                " team = :team, enabled = :enabled, updated_at = :now,"
                " user_receiver_id = CASE WHEN user_receiver_id IS NULL THEN NULL"
                " ELSE :receiver END,"
                " monitor_receiver_id = CASE WHEN monitor_receiver_id IS NULL THEN NULL"
                " ELSE :receiver END WHERE id = :id",
                params,
            )

    def set_enabled(self, subscription_id: int, enabled: bool) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE user_subscriptions SET enabled = ?, updated_at = ? WHERE id = ?",
                (int(enabled), to_db_timestamp(utc_now()), subscription_id),
            )

    def delete(self, subscription_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM user_subscriptions WHERE id = ?", (subscription_id,))
        return cursor.rowcount > 0

    def single(self, user_id: int, area: str, kind: str, key: str) -> Subscription | None:
        """Das Abonnement der Glocke: genau dieser eine Eintrag, ohne weitere Filter."""
        for item in self.for_user(user_id):
            if (
                item.area == area
                and item.objects == ((kind, key),)
                and not item.tenants
                and not item.team
            ):
                return item
        return None

    def recipients(self) -> dict[int, Recipient]:
        """Besitzer der Abonnements mit Rolle und Anwendungen, für das Routing."""
        with self._db.connect() as conn:
            users = conn.execute("SELECT id, username, role, disabled_at FROM users").fetchall()
            roles: dict[int, set[str]] = {}
            for row in conn.execute("SELECT user_id, app FROM user_app_roles"):
                roles.setdefault(row["user_id"], set()).add(row["app"])
        return {
            row["id"]: Recipient(
                username=row["username"],
                is_admin=row["role"] == ROLE_ADMIN,
                disabled=row["disabled_at"] is not None,
                apps=frozenset(roles.get(row["id"], set())),
            )
            for row in users
        }


def allowed(subscription: Subscription, recipients: dict[int, Recipient]) -> bool:
    """Ob ein Abonnement ausgeliefert wird: an, und der Besitzer darf den Bereich sehen."""
    if not subscription.enabled:
        return False
    if subscription.user_id is None:
        return True
    area = AREAS.get(subscription.area)
    owner = recipients.get(subscription.user_id)
    return area is not None and owner is not None and owner.can_see(area.app)
