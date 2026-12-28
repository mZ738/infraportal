"""Eigenes Zugriffstoken (PAT) je Benutzer für Azure DevOps (seit 4.2.0).

Wer unter „Konto“ ein Token hinterlegt, legt Tickets unter seinem Namen an: in Tickets, Firewall,
Zertifikaten und AD-Vergleich. Ohne eigenes Token legt eine angemeldete Person kein Ticket an
(``own_client``, ``OwnTokenRequired``); es gibt dafür keinen Rückfall auf das gemeinsame Token.
Das gemeinsame des technischen Kontos (``AZDO_PAT``) gilt nur noch für das Lesen und für alles,
was ohne Person läuft (Zeitplan, API für Skripte).

Ein hinterlegtes, aber abgelehntes Token fällt ebenso wenig auf das gemeinsame zurück: Das Ticket
trüge sonst einen anderen Ersteller, als die Person erwartet. Azure DevOps lehnt dann ab, und die
Meldung nennt das Konto als Ort zum Nachsehen.

Es geht nur an die Adresse, für die es eingetragen wurde: Sonst bekäme ein Admin, der die Adresse
der Anbindung ändert, die Token aller Benutzer.

Gespeichert wird der Wert verschlüsselt (``secretstore``); das Portal zeigt ihn nie wieder an.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .db import Database, from_db_timestamp, to_db_timestamp, utc_now
from .integrations.azuredevops.client import AzureDevOpsError
from .secretstore import SecretBox, SecretError

logger = logging.getLogger(__name__)

STAGES = (14, 3, 0)
"""Erinnerungen so viele Tage vor dem Ablauf, absteigend (devopsreminder.py, seit 4.3.0)."""
NOTICE_DAYS = STAGES[0]
"""So viele Tage vor dem Ablauf beginnt der Hinweis im Portal (seit 4.3.0)."""
MAX_PAT_LENGTH = 200

# Seit 4.10.0 steht im verschlüsselten Wert, wem das Token gehört und für welche Adresse es gilt:
# „azdo-pat|<Benutzer>|<Adresse>|<Token>“. Ein Token selbst besteht nur aus Buchstaben und
# Ziffern, beginnt also nie so.
_BOUND = "azdo-pat"
_UNREADABLE = "Dein Zugriffstoken lässt sich nicht lesen; bitte unter „Konto“ neu eintragen"
"""Heute 52 (Server) oder 84 Zeichen (Services); mit Reserve."""


class OwnTokenRequired(AzureDevOpsError):  # noqa: N818 - gehört zu den Fehlern der Anbindung
    """Die Person hat kein eigenes Zugriffstoken; damit entsteht in ihrem Namen kein Ticket."""

    def __init__(self) -> None:
        super().__init__(
            "Dafür brauchst du ein eigenes Zugriffstoken für Azure DevOps. Hinterlege es unter"
            " „Konto“, Abschnitt „Azure DevOps“"
        )


def is_secure_url(url: str) -> bool:
    """Persönliche Token gehen nur über ``https://`` an Azure DevOps (seit 4.10.0)."""
    return url.lower().startswith("https://")


def check_pat(raw: str) -> str:
    """Das Token ohne Leerraum am Rand; ``ValueError`` mit einer Meldung ohne den Wert."""
    value = raw.strip()
    if not value:
        raise ValueError("Bitte ein Zugriffstoken eintragen.")
    if len(value) > MAX_PAT_LENGTH or not value.isascii() or not value.isalnum():
        raise ValueError("Das ist kein Zugriffstoken: erwartet sind nur Buchstaben und Ziffern.")
    return value


@dataclass(frozen=True)
class DevopsAccount:
    """Was das Portal über ein hinterlegtes Token anzeigt; nie der Wert."""

    since: datetime
    expires_on: date | None = None


def stage_for(days: int) -> int | None:
    """Die Stufe, die bei so vielen Tagen bis zum Ablauf erreicht ist; None, wenn noch keine."""
    return min((stage for stage in STAGES if days <= stage), default=None)


def expiry_text(expires_on: date, today: date) -> str:
    """„läuft in 5 Tagen ab (26.12.2026)“, für Hinweis und Erinnerung."""
    days = (expires_on - today).days
    if days < 0:
        return f"ist am {expires_on:%d.%m.%Y} abgelaufen"
    when = {0: "heute", 1: "morgen"}.get(days, f"in {days} Tagen")
    return f"läuft {when} ab ({expires_on:%d.%m.%Y})"


class DevopsAccounts:
    def __init__(
        self, database: Database, box: Callable[[], SecretBox], url: str, zone: ZoneInfo
    ) -> None:
        self._db = database
        self._box = box
        self._url = url
        self._zone = zone
        self._bind_lock = threading.Lock()
        self._bound = False

    @property
    def secure(self) -> bool:
        """Persönliche Token gehen nur über ``https://`` an Azure DevOps (seit 4.10.0)."""
        return is_secure_url(self._url)

    @staticmethod
    def _seal(user_id: int, url: str, value: str) -> str:
        return f"{_BOUND}|{user_id}|{url}|{value}"

    @staticmethod
    def _unseal(user_id: int, url: str, plain: str) -> str | None:
        """Das Token aus einem gebundenen Wert; None, wenn er nicht zu Person und Adresse passt
        oder gar nicht gebunden ist."""
        head = f"{_BOUND}|{user_id}|{url}|"
        return plain[len(head) :] if plain.startswith(head) else None

    def _bind_once(self) -> None:
        """Bindet einmal je Lauf des Portals die Werte von vor 4.10.0 an ihre Zeile. Danach gilt
        ein ungebundener Wert nicht mehr: Wer nur die Datenbank schreiben kann, kopiert kein
        fremdes Token und nicht das gemeinsame in seine Zeile."""
        with self._bind_lock:
            if self._bound:
                return
            try:
                box = self._box()
                with self._db.transaction() as conn:
                    rows = conn.execute(
                        "SELECT user_id, secret, url FROM user_devops_tokens"
                    ).fetchall()
                    for row in rows:
                        try:
                            plain = box.decrypt(row["secret"])
                        except SecretError:
                            continue  # nicht lesbar: bleibt, wie es ist, und wird abgelehnt
                        if plain.startswith(f"{_BOUND}|"):
                            continue
                        conn.execute(
                            "UPDATE user_devops_tokens SET secret = ? WHERE user_id = ?",
                            (
                                box.encrypt(self._seal(row["user_id"], row["url"], plain)),
                                row["user_id"],
                            ),
                        )
            except SecretError as exc:
                # Ohne Schlüsseldatei ist nichts lesbar; beim nächsten Aufruf noch einmal.
                logger.error("Zugriffstoken nicht gebunden: %s", exc)
                return
            self._bound = True

    def today(self) -> date:
        return utc_now().astimezone(self._zone).date()

    def get(self, user_id: int) -> DevopsAccount | None:
        """Seit wann und bis wann ein eigenes Token gilt; None ohne."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT updated_at, expires_on FROM user_devops_tokens WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return None
        day = date.fromisoformat(row["expires_on"]) if row["expires_on"] else None
        return DevopsAccount(from_db_timestamp(row["updated_at"]), day)

    def has(self, user_id: int) -> bool:
        return self.get(user_id) is not None

    def notice(self, user_id: int) -> str:
        """Hinweis für die Person, sobald ihr Token in ``NOTICE_DAYS`` Tagen abläuft; sonst leer."""
        account = self.get(user_id) if self._url else None
        if account is None or account.expires_on is None:
            return ""
        today = self.today()
        if (account.expires_on - today).days > NOTICE_DAYS:
            return ""
        return f"Dein Zugriffstoken für Azure DevOps {expiry_text(account.expires_on, today)}."

    def _expiry_values(self, expires_on: date | None) -> tuple[str | None, int | None]:
        """Datum und erledigte Stufe: Wer ein nahes Datum einträgt, kennt es gerade und bekommt
        erst die nächste Erinnerung."""
        if expires_on is None:
            return None, None
        return expires_on.isoformat(), stage_for((expires_on - self.today()).days)

    def set_expiry(self, user_id: int, expires_on: date | None) -> bool:
        """Ändert nur das Datum; die Erinnerungen richten sich danach neu aus."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE user_devops_tokens SET expires_on = ?, reminded = ? WHERE user_id = ?",
                (*self._expiry_values(expires_on), user_id),
            )
            return cursor.rowcount == 1

    def set(self, user_id: int, value: str, expires_on: date | None = None) -> None:
        secret = self._box().encrypt(self._seal(user_id, self._url, value))
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO user_devops_tokens (user_id, secret, url, updated_at,"
                " expires_on, reminded)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET"
                " secret = excluded.secret, url = excluded.url, updated_at = excluded.updated_at,"
                " expires_on = excluded.expires_on, reminded = excluded.reminded",
                (
                    user_id,
                    secret,
                    self._url,
                    to_db_timestamp(utc_now()),
                    *self._expiry_values(expires_on),
                ),
            )

    def remove(self, user_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM user_devops_tokens WHERE user_id = ?", (user_id,))

    def own_client[C](self, user_id: int, shared: C) -> C:
        """Der Client zum Anlegen und Ändern im Namen der Person: nur mit ihrem eigenen Token.
        Ohne eines ``OwnTokenRequired``, nie der gemeinsame."""
        return self._client(user_id, shared, required=True)

    def client_for[C](self, user_id: int, shared: C) -> C:
        """Zum Lesen: der Client mit dem eigenen Token der Person, ohne eines der gemeinsame.

        Kann der Client das nicht (ein nachgebauter in Tests), gilt der gemeinsame. Lässt sich
        das Token nicht entschlüsseln, ist das ein Fehler und kein stiller Wechsel des Kontos."""
        return self._client(user_id, shared, required=False)

    def _client[C](self, user_id: int, shared: C, *, required: bool) -> C:
        # Ein einziger Blick in die Tabelle: Zwischen zwei Abfragen könnte die Person ihr Token
        # entfernen, und ein Ticket entstünde dann doch unter dem gemeinsamen Konto.
        self._bind_once()
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT secret, url FROM user_devops_tokens WHERE user_id = ?", (user_id,)
            ).fetchone()
        if row is None:
            if required:
                raise OwnTokenRequired
            return shared
        renewed = getattr(shared, "with_pat", None)
        if renewed is None:
            return shared
        if row["url"] != self._url:
            raise AzureDevOpsError(
                "Die Adresse von Azure DevOps ist seit dem Eintragen eine andere; bitte dein"
                " Zugriffstoken unter „Konto“ neu eintragen"
            )
        if not self.secure:
            raise AzureDevOpsError(
                "Azure DevOps ist ohne https eingetragen; persönliche Zugriffstoken verwendet"
                " das Portal dann nicht. Bitte wende dich an einen Admin"
            )
        try:
            plain = self._box().decrypt(row["secret"])
        except SecretError as exc:
            logger.error("Zugriffstoken von Benutzer %d nicht lesbar: %s", user_id, exc)
            raise AzureDevOpsError(_UNREADABLE) from None
        value = self._unseal(user_id, row["url"], plain)
        if value is None:
            logger.error("Zugriffstoken von Benutzer %d gehört nicht zu dieser Zeile", user_id)
            raise AzureDevOpsError(_UNREADABLE)
        return renewed(value)
