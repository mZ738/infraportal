"""Ziele der Benachrichtigung: E-Mail, Teams (Workflow) und Webhook (seit 3.0.0).

Workflow-URL, Webhook-Adresse und Token sind Secrets. Sie liegen verschlüsselt in der Datenbank
(``enc:v1:``, dieselbe Schlüsseldatei wie die Einstellungen) und verlassen das Portal nur als
Datei für den Alertmanager, nie Richtung Seite.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..secretstore import SecretBox

KIND_EMAIL = "email"
KIND_TEAMS = "teams"
KIND_WEBHOOK = "webhook"
KIND_TITLES = {KIND_EMAIL: "E-Mail", KIND_TEAMS: "Teams (Workflow)", KIND_WEBHOOK: "Webhook"}
SEVERITY_WARNING = "warning"
SEVERITY_CRITICAL = "critical"
SEVERITY_TITLES = {SEVERITY_WARNING: "Warnung und kritisch", SEVERITY_CRITICAL: "nur kritisch"}
MAX_NAME = 80
MAX_ADDRESSES = 20
MAX_URL = 2000
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


class ReceiverError(ValueError):
    """Eingabe eines Ziels ungültig; die Meldung nennt das Feld, nie einen Secret-Wert."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name


@dataclass(frozen=True)
class Receiver:
    id: int
    name: str
    kind: str
    address: str
    """Empfänger bei E-Mail (mit Komma getrennt); sonst leer."""
    has_secret: bool
    has_token: bool
    min_severity: str
    watchdog: bool
    enabled: bool
    updated_at: datetime
    secret: str = field(default="", repr=False)
    """Verschlüsselt gespeicherte URL; entschlüsselt nur über ``ReceiverStore.secrets``."""
    token: str = field(default="", repr=False)

    @property
    def kind_title(self) -> str:
        return KIND_TITLES.get(self.kind, self.kind)

    @property
    def severity_title(self) -> str:
        return SEVERITY_TITLES.get(self.min_severity, self.min_severity)


@dataclass(frozen=True)
class ReceiverInput:
    name: str
    kind: str
    address: str = ""
    url: str = field(default="", repr=False)
    """Leer heißt beim Bearbeiten: bisherige URL behalten."""
    token: str = field(default="", repr=False)
    min_severity: str = SEVERITY_WARNING
    watchdog: bool = False
    enabled: bool = True


def normalize_addresses(raw: str) -> str:
    parts = [p.strip() for p in re.split(r"[,;\s]+", raw) if p.strip()]
    if not parts:
        raise ReceiverError("address", "Bitte mindestens eine E-Mail-Adresse angeben.")
    if len(parts) > MAX_ADDRESSES:
        raise ReceiverError("address", f"Höchstens {MAX_ADDRESSES} Adressen.")
    bad = [p for p in parts if not _EMAIL.match(p)]
    if bad:
        raise ReceiverError("address", f"Keine gültige E-Mail-Adresse: {bad[0]}")
    seen: list[str] = []
    for part in parts:
        if part.lower() not in (s.lower() for s in seen):
            seen.append(part)
    return ", ".join(seen)


def check_url(raw: str) -> str:
    url = raw.strip()
    if len(url) > MAX_URL:
        raise ReceiverError("url", f"Höchstens {MAX_URL} Zeichen.")
    if not url.startswith("https://") and not url.startswith("http://"):
        raise ReceiverError("url", "Adresse mit https:// angeben.")
    if any(ch.isspace() for ch in url):
        raise ReceiverError("url", "Die Adresse enthält Leerzeichen.")
    return url


class ReceiverStore:
    def __init__(self, database: Database, box: Callable[[], SecretBox]) -> None:
        """``box`` erst bei Bedarf: Beim Aufbau der Anwendung ist die Datenbank noch nicht
        migriert, und ob ein neuer Schlüssel angelegt werden darf, hängt von ihr ab."""
        self._db = database
        self._box_factory = box
        self._box_instance: SecretBox | None = None

    @property
    def box_factory(self) -> Callable[[], SecretBox]:
        """Für die eigenen Ziele der Benutzer (seit 3.44.0): derselbe Schlüssel."""
        return self._box_factory

    @property
    def _box(self) -> SecretBox:
        if self._box_instance is None:
            self._box_instance = self._box_factory()
        return self._box_instance

    @staticmethod
    def _row(row: sqlite3.Row) -> Receiver:
        return Receiver(
            id=row["id"],
            name=row["name"],
            kind=row["kind"],
            address=row["address"],
            has_secret=bool(row["secret"]),
            has_token=bool(row["token"]),
            min_severity=row["min_severity"],
            watchdog=bool(row["watchdog"]),
            enabled=bool(row["enabled"]),
            updated_at=from_db_timestamp(row["updated_at"]),
            secret=row["secret"],
            token=row["token"],
        )

    def list(self) -> list[Receiver]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM monitor_receivers ORDER BY name").fetchall()
        return [self._row(r) for r in rows]

    def get(self, receiver_id: int) -> Receiver | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM monitor_receivers WHERE id = ?", (receiver_id,)
            ).fetchone()
        return self._row(row) if row else None

    def secrets(self, receiver: Receiver) -> tuple[str, str]:
        """(URL, Token) entschlüsselt; nur für die Konfiguration des Alertmanagers."""
        url = self._box.decrypt(receiver.secret) if receiver.secret else ""
        token = self._box.decrypt(receiver.token) if receiver.token else ""
        return url, token

    def _validated(self, data: ReceiverInput, existing: Receiver | None) -> dict[str, object]:
        name = " ".join(data.name.split())
        if not name:
            raise ReceiverError("name", "Bitte einen Namen angeben.")
        if len(name) > MAX_NAME:
            raise ReceiverError("name", f"Höchstens {MAX_NAME} Zeichen.")
        if data.kind not in KIND_TITLES:
            raise ReceiverError("kind", "Unbekannte Art.")
        if data.min_severity not in SEVERITY_TITLES:
            raise ReceiverError("min_severity", "Unbekannte Stufe.")
        address = ""
        secret = existing.secret if existing and existing.kind == data.kind else ""
        token = existing.token if existing and existing.kind == data.kind else ""
        if data.kind == KIND_EMAIL:
            address = normalize_addresses(data.address)
            secret = token = ""
        else:
            if data.url.strip():
                secret = self._box.encrypt(check_url(data.url))
            elif not secret:
                raise ReceiverError("url", "Bitte die Adresse angeben.")
            if data.kind == KIND_WEBHOOK:
                if data.token.strip():
                    token = self._box.encrypt(data.token.strip())
            else:
                token = ""
        return {
            "name": name,
            "kind": data.kind,
            "address": address,
            "secret": secret,
            "token": token,
            "min_severity": data.min_severity,
            "watchdog": int(data.watchdog),
            "enabled": int(data.enabled),
        }

    def add(self, data: ReceiverInput) -> int:
        values = self._validated(data, None)
        now = to_db_timestamp(utc_now())
        try:
            with self._db.transaction() as conn:
                cursor = conn.execute(
                    "INSERT INTO monitor_receivers (name, kind, address, secret, token,"
                    " min_severity, watchdog, enabled, created_at, updated_at)"
                    " VALUES (:name, :kind, :address, :secret, :token, :min_severity, :watchdog,"
                    " :enabled, :now, :now)",
                    {**values, "now": now},
                )
        except sqlite3.IntegrityError:
            raise ReceiverError("name", "Ein Ziel mit diesem Namen gibt es schon.") from None
        return int(cursor.lastrowid or 0)

    def update(self, receiver_id: int, data: ReceiverInput, *, drop_token: bool = False) -> None:
        existing = self.get(receiver_id)
        if existing is None:
            raise KeyError(receiver_id)
        values = self._validated(data, existing)
        if drop_token:
            values["token"] = ""
        try:
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE monitor_receivers SET name = :name, kind = :kind, address = :address,"
                    " secret = :secret, token = :token, min_severity = :min_severity,"
                    " watchdog = :watchdog, enabled = :enabled, updated_at = :now WHERE id = :id",
                    {**values, "now": to_db_timestamp(utc_now()), "id": receiver_id},
                )
        except sqlite3.IntegrityError:
            raise ReceiverError("name", "Ein Ziel mit diesem Namen gibt es schon.") from None

    def delete(self, receiver_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM monitor_receivers WHERE id = ?", (receiver_id,))
        return cursor.rowcount > 0
