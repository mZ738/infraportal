"""API-Tokens je Client (seit 4.0.0).

Bis 3.x gab es zwei Tokens für das ganze Portal (``API_TOKEN``, ``API_READ_TOKEN``). Jetzt hat
jedes Skript sein eigenes: mit dem Namen des Clients, einer Art (nur lesen, nur schreiben, lesen
und schreiben), einer Auswahl von Anwendungen und einem optionalen Ablauf. Ein Token lässt sich
sperren und löschen, ohne dass ein anderes Skript etwas merkt, und das Änderungsprotokoll nennt
den Client.

Gespeichert wird der Wert verschlüsselt mit dem Schlüssel des Portals (``secretstore``), nicht
als Hash: Admins zeigen ein Token auf der Seite „API“ jederzeit wieder an.
Jede Anzeige steht im Änderungsprotokoll; das schreibt die Oberfläche, nicht
dieses Modul.

Dieses Modul kennt keine Anwendung: Ein Geltungsbereich ist ein Text, nämlich der erste
Abschnitt des Pfads unter ``/api/v1`` (``systems``, ``certmanager`` …) oder ``portal`` für die
Endpunkte ohne Anwendung.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .db import Database, from_db_timestamp, inserted_id, to_db_timestamp, utc_now
from .secretstore import SecretBox, SecretError

logger = logging.getLogger(__name__)

KIND_READ = "read"
KIND_WRITE = "write"
KIND_READ_WRITE = "read_write"
KIND_TITLES = {
    KIND_READ: "nur lesen",
    KIND_WRITE: "nur schreiben",
    KIND_READ_WRITE: "lesen und schreiben",
}

SCOPE_PORTAL = "portal"
"""Endpunkte ohne Anwendung: ``/overview`` und ``/suggestions/…``."""
SCOPE_PORTAL_TITLE = "Portal (Übersicht, Vorschlagslisten)"

DEFAULT_EXPIRY_DAYS = 365
"""Vorbelegung beim Anlegen; das Feld lässt sich leeren („kein Ablauf“)."""
MAX_EXPIRY_DAYS = 3650
LEGACY_EXPIRY_DAYS = 90
"""Frist der beiden übernommenen Tokens; gesetzt von Migration 113, hier nur für die Texte."""
WARN_DAYS = 14
"""So viele Tage vor dem Ablauf weisen die Seite „API“ und der Alarm darauf hin."""

ORIGIN_FULL = "API_TOKEN"
ORIGIN_READ = "API_READ_TOKEN"

MAX_CLIENT_LENGTH = 80
MAX_TOKENS = 200
TOKEN_BYTES = 48
"""Zufall je Token; ``secrets.token_urlsafe`` macht daraus 64 Zeichen."""
_USED_EVERY = timedelta(minutes=5)
"""„Zuletzt benutzt“ wird höchstens so oft fortgeschrieben: Ein Skript, das jede Minute meldet,
soll nicht bei jedem Aufruf eine Schreibtransaktion auslösen."""

STATE_ACTIVE = "active"
STATE_EXPIRING = "expiring"
STATE_EXPIRED = "expired"
STATE_REVOKED = "revoked"


class TokenError(ValueError):
    """Eine Eingabe zum Token gilt nicht; ``field`` nennt das Feld des Formulars."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class ApiToken:
    id: int
    client: str
    kind: str
    all_apps: bool
    """Gilt für jede Anwendung, auch später eingeschaltete. Nur die übernommenen Tokens."""
    apps: frozenset[str]
    origin: str
    """``API_TOKEN`` oder ``API_READ_TOKEN`` bei einem übernommenen Token, sonst leer."""
    created_at: datetime
    created_by: str
    expires_at: datetime | None
    revoked_at: datetime | None
    revoked_by: str
    last_used_at: datetime | None

    @property
    def inherited(self) -> bool:
        return bool(self.origin)

    @property
    def kind_title(self) -> str:
        return KIND_TITLES.get(self.kind, self.kind)

    def state(self, now: datetime) -> str:
        if self.revoked_at is not None:
            return STATE_REVOKED
        if self.expires_at is not None:
            if self.expires_at <= now:
                return STATE_EXPIRED
            if self.expires_at - now <= timedelta(days=WARN_DAYS):
                return STATE_EXPIRING
        return STATE_ACTIVE

    def usable(self, now: datetime) -> bool:
        return self.state(now) in (STATE_ACTIVE, STATE_EXPIRING)

    def days_left(self, now: datetime) -> int | None:
        """Volle Tage bis zum Ablauf; None ohne Ablauf, 0 am letzten Tag und danach."""
        if self.expires_at is None:
            return None
        return max(0, (self.expires_at - now).days)

    def covers(self, scope: str) -> bool:
        return self.all_apps or scope in self.apps

    def may(self, *, write: bool) -> bool:
        return self.kind == KIND_READ_WRITE or self.kind == (KIND_WRITE if write else KIND_READ)


def check_client(raw: str) -> str:
    """Name des Clients: eine Zeile, ohne Steuerzeichen, höchstens 80 Zeichen."""
    name = " ".join(raw.split())
    if not name:
        raise TokenError("client", "Bitte einen Namen für den Client angeben.")
    if len(name) > MAX_CLIENT_LENGTH:
        raise TokenError("client", f"Höchstens {MAX_CLIENT_LENGTH} Zeichen.")
    if not name.isprintable():
        raise TokenError("client", "Der Name enthält ein unzulässiges Zeichen.")
    return name


def check_kind(raw: str) -> str:
    if raw not in KIND_TITLES:
        raise TokenError("kind", "Bitte eine Art wählen.")
    return raw


def check_expiry(raw: str, now: datetime) -> datetime | None:
    """Ablauf in Tagen ab jetzt; leer = kein Ablauf."""
    text = raw.strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit()) or len(text) > 5:
        raise TokenError("expires_days", "Bitte eine Zahl von Tagen angeben oder das Feld leeren.")
    days = int(text)
    if not 1 <= days <= MAX_EXPIRY_DAYS:
        raise TokenError("expires_days", f"Zwischen 1 und {MAX_EXPIRY_DAYS} Tagen, oder leer.")
    return now + timedelta(days=days)


def new_value() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def has_tokens(database: Database) -> bool:
    """Gibt es überhaupt ein Token? Ohne eines ist die API aus (404)."""
    with database.connect() as conn:
        return conn.execute("SELECT 1 FROM api_tokens LIMIT 1").fetchone() is not None


def _optional(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


class ApiTokenStore:
    """Tokens in der Datenbank; der Wert verschlüsselt mit dem Schlüssel des Portals."""

    def __init__(self, database: Database, box: Callable[[], SecretBox]) -> None:
        self._db = database
        self._box = box
        # Chiffrat → SHA-256 des Werts. So entschlüsselt ein Aufruf der API nur, was er noch nicht
        # kennt, und im Speicher liegt kein Token im Klartext. Nach ``secret-key --rotate`` sind
        # die Chiffrate neu und werden einmal neu entschlüsselt.
        self._digests: dict[str, bytes] = {}

    # --- Lesen ------------------------------------------------------------------------------

    def _rows(self, conn: sqlite3.Connection, where: str = "", args: tuple = ()) -> list[ApiToken]:
        # ``where`` ist ein fester Text dieses Moduls, keine Eingabe.
        rows = conn.execute(
            f"SELECT * FROM api_tokens {where} ORDER BY client COLLATE NOCASE, id",  # noqa: S608
            args,
        ).fetchall()
        apps: dict[int, set[str]] = {}
        for row in conn.execute("SELECT token_id, app FROM api_token_apps"):
            apps.setdefault(row["token_id"], set()).add(row["app"])
        return [self._token(row, apps.get(row["id"], set())) for row in rows]

    @staticmethod
    def _token(row: sqlite3.Row, apps: Iterable[str]) -> ApiToken:
        return ApiToken(
            id=row["id"],
            client=row["client"],
            kind=row["kind"],
            all_apps=bool(row["all_apps"]),
            apps=frozenset(apps),
            origin=row["origin"],
            created_at=from_db_timestamp(row["created_at"]),
            created_by=row["created_by"],
            expires_at=_optional(row["expires_at"]),
            revoked_at=_optional(row["revoked_at"]),
            revoked_by=row["revoked_by"],
            last_used_at=_optional(row["last_used_at"]),
        )

    def all(self) -> list[ApiToken]:
        with self._db.connect() as conn:
            return self._rows(conn)

    def get(self, token_id: int) -> ApiToken | None:
        with self._db.connect() as conn:
            found = self._rows(conn, "WHERE id = ?", (token_id,))
        return found[0] if found else None

    def exists(self) -> bool:
        return has_tokens(self._db)

    def reveal(self, token_id: int) -> str | None:
        """Der Wert im Klartext, für die Anzeige durch einen Admin; None, wenn es das Token nicht
        gibt. ``SecretError``, wenn die Schlüsseldatei nicht passt. Protokolliert nichts."""
        with self._db.connect() as conn:
            row = conn.execute("SELECT secret FROM api_tokens WHERE id = ?", (token_id,)).fetchone()
        return self._box().decrypt(row["secret"]) if row else None

    def read_value(self, scope: str, now: datetime) -> str:
        """Wert des ältesten gültigen Tokens „nur lesen“ für ``scope``; leer, wenn es keines gibt.

        Für die Anmeldung an Prometheus (Benutzer ``token``): Bis 3.x war ihr Passwort das
        ``API_READ_TOKEN``. Ein nicht lesbares Token wird übergangen.
        """
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM api_tokens WHERE kind = ? AND revoked_at IS NULL ORDER BY id",
                (KIND_READ,),
            ).fetchall()
            apps: dict[int, set[str]] = {}
            for row in conn.execute("SELECT token_id, app FROM api_token_apps"):
                apps.setdefault(row["token_id"], set()).add(row["app"])
        for row in rows:
            token = self._token(row, apps.get(row["id"], set()))
            if not token.usable(now) or not token.covers(scope):
                continue
            try:
                return self._box().decrypt(row["secret"])
            except SecretError:
                continue
        return ""

    # --- Prüfen -----------------------------------------------------------------------------

    def match(self, presented: str | None) -> ApiToken | None:
        """Das Token mit diesem Wert, auch ein gesperrtes oder abgelaufenes; sonst None.

        Verglichen wird der SHA-256 des vorgelegten Werts mit dem jedes gespeicherten Tokens,
        jedes Mal alle und in konstanter Zeit (``hmac.compare_digest``): Die Dauer verrät weder,
        ob es ein Token gibt, noch an welcher Stelle der Vergleich abweicht.
        """
        with self._db.connect() as conn:
            secrets_by_id = {
                row["id"]: row["secret"]
                for row in conn.execute("SELECT id, secret FROM api_tokens")
            }
        wanted = _digest(presented or "")
        found: int | None = None
        current: dict[str, bytes] = {}
        for token_id, stored in secrets_by_id.items():
            digest = self._digests.get(stored)
            if digest is None:
                try:
                    digest = _digest(self._box().decrypt(stored))
                except SecretError as exc:
                    logger.error("API-Token %d nicht lesbar: %s", token_id, exc)
                    continue
            current[stored] = digest
            if hmac.compare_digest(digest, wanted) and presented:
                found = token_id
        self._digests = current
        return self.get(found) if found is not None else None

    def touch(self, token: ApiToken, now: datetime) -> None:
        """„Zuletzt benutzt“ fortschreiben, höchstens alle fünf Minuten. Eine belegte Datenbank
        lässt den Aufruf der API nicht scheitern: Der Zeitpunkt ist nur eine Hilfe."""
        if token.last_used_at is not None and now - token.last_used_at < _USED_EVERY:
            return
        try:
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                    (to_db_timestamp(now), token.id),
                )
        except sqlite3.OperationalError as exc:
            logger.info("Zuletzt benutzt nicht fortgeschrieben (%s)", type(exc).__name__)

    # --- Ändern -----------------------------------------------------------------------------

    def create(
        self,
        client: str,
        kind: str,
        apps: Iterable[str],
        expires_at: datetime | None,
        created_by: str,
        *,
        value: str | None = None,
        all_apps: bool = False,
    ) -> tuple[ApiToken, str]:
        """Legt ein Token an und gibt es mit seinem Wert zurück. ``value`` nur für Tests und die
        Prüfskripte; das Portal erzeugt den Wert immer selbst."""
        client = check_client(client)
        kind = check_kind(kind)
        chosen = sorted(set(apps))
        if not chosen and not all_apps:
            raise TokenError("apps", "Bitte mindestens eine Anwendung wählen.")
        secret = value or new_value()
        stored = self._box().encrypt(secret)
        now = utc_now()
        with self._db.transaction() as conn:
            if conn.execute("SELECT COUNT(*) FROM api_tokens").fetchone()[0] >= MAX_TOKENS:
                raise TokenError("client", f"Höchstens {MAX_TOKENS} Tokens.")
            taken = {
                row["client"].casefold() for row in conn.execute("SELECT client FROM api_tokens")
            }
            if client.casefold() in taken:
                raise TokenError("client", "Für diesen Client gibt es schon ein Token.")
            cursor = conn.execute(
                "INSERT INTO api_tokens (client, kind, all_apps, secret, origin, created_at,"
                " created_by, expires_at) VALUES (?, ?, ?, ?, '', ?, ?, ?)",
                (
                    client,
                    kind,
                    int(all_apps),
                    stored,
                    to_db_timestamp(now),
                    created_by,
                    to_db_timestamp(expires_at) if expires_at else None,
                ),
            )
            token_id = inserted_id(cursor)
            conn.executemany(
                "INSERT INTO api_token_apps (token_id, app) VALUES (?, ?)",
                [(token_id, app) for app in chosen],
            )
        token = self.get(token_id)
        if token is None:  # gleichzeitig gelöscht
            raise TokenError("client", "Das Token wurde gleichzeitig gelöscht.")
        return token, secret

    def revoke(self, token_id: int, by: str) -> bool:
        """Sperrt das Token ab sofort; True, wenn es eines gab und es noch nicht gesperrt war."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE api_tokens SET revoked_at = ?, revoked_by = ?"
                " WHERE id = ? AND revoked_at IS NULL",
                (to_db_timestamp(utc_now()), by, token_id),
            )
            return cursor.rowcount > 0

    def delete(self, token_id: int) -> bool:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM api_token_apps WHERE token_id = ?", (token_id,))
            cursor = conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
            return cursor.rowcount > 0
