"""PKCS#12-Dateien für einen Rollout kurz im Arbeitsspeicher halten (seit 3.62.0).

Das Zertifikatsinventar verwirft beim Hochladen jeden privaten Schlüssel. Soll das Zertifikat
gleich auf Server gebracht werden („Software“, ``certdeploy``), braucht der Auftrag die Datei
samt Passwort noch einmal. Dieser Speicher überbrückt die Zeit zwischen dem Hochladen im
Zertifikatsinventar und dem Start des Auftrags:

- nur im Arbeitsspeicher dieses Prozesses, nie in der Datenbank, in einer Datei oder im Log,
- je Benutzer und Fingerabdruck, nur für den Benutzer, der hochgeladen hat,
- höchstens ``TTL`` lang, höchstens ``MAX_PER_USER`` je Benutzer und ``MAX_TOTAL`` insgesamt,
- mit dem Start des Auftrags (``take``) oder beim Abbrechen (``drop``) entfernt.

Ein Neustart des Portals verwirft alles. Python kann Zeichenketten nicht gezielt überschreiben:
Nach dem Entfernen ist der Inhalt nicht mehr erreichbar, der Speicher wird aber erst mit der
Speicherbereinigung frei.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .db import utc_now

TTL = timedelta(minutes=30)
MAX_PER_USER = 3
MAX_TOTAL = 20
MAX_BYTES = 1024 * 1024


def fingerprint_key(fingerprint: str) -> str:
    """SHA-256 als 64 Hex-Zeichen in Großbuchstaben, ohne Trenner; leer, wenn es keiner ist."""
    text = fingerprint.replace(":", "").strip().upper()
    if len(text) != 64 or any(char not in "0123456789ABCDEF" for char in text):
        return ""
    return text


@dataclass(frozen=True)
class HeldKey:
    """Eine PKCS#12-Datei mit privatem Schlüssel und das, was der Rollout von ihr zeigt."""

    data: bytes = field(repr=False)
    password: str = field(repr=False)
    fingerprint_sha256: str
    thumbprint: str
    """SHA-1 in Großbuchstaben ohne Trenner, wie IIS ein Zertifikat bindet."""
    common_name: str
    not_after: datetime
    old_thumbprint: str = ""
    """SHA-1 des Zertifikats, das dieses ersetzt; leer bei einem neuen Zertifikat."""
    expires: datetime | None = None


class KeyHold:
    """Hält Dateien je (Benutzer, Fingerabdruck) im Arbeitsspeicher."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[tuple[str, str], HeldKey] = {}
        self.clock: Callable[[], datetime] = utc_now

    @staticmethod
    def _key(user: str, fingerprint: str) -> tuple[str, str]:
        return (user.casefold(), fingerprint_key(fingerprint))

    def _purge(self) -> None:
        now = self.clock()
        for key in [k for k, item in self._items.items() if item.expires and item.expires <= now]:
            del self._items[key]

    def put(self, user: str, item: HeldKey) -> bool:
        """Legt die Datei ab; False, wenn kein Platz ist oder die Angaben nicht passen."""
        key = self._key(user, item.fingerprint_sha256)
        if not key[0] or not key[1] or not item.data or len(item.data) > MAX_BYTES:
            return False
        with self._lock:
            self._purge()
            self._items.pop(key, None)
            own = [k for k in self._items if k[0] == key[0]]
            if len(own) >= MAX_PER_USER or len(self._items) >= MAX_TOTAL:
                return False
            self._items[key] = HeldKey(
                data=item.data,
                password=item.password,
                fingerprint_sha256=item.fingerprint_sha256,
                thumbprint=item.thumbprint,
                common_name=item.common_name,
                not_after=item.not_after,
                old_thumbprint=item.old_thumbprint,
                expires=self.clock() + TTL,
            )
        return True

    def get(self, user: str, fingerprint: str) -> HeldKey | None:
        with self._lock:
            self._purge()
            return self._items.get(self._key(user, fingerprint))

    def take(self, user: str, fingerprint: str) -> HeldKey | None:
        """Liefert die Datei und entfernt sie: Sie reist nur noch im Auftrag weiter."""
        with self._lock:
            self._purge()
            return self._items.pop(self._key(user, fingerprint), None)

    def drop(self, user: str, fingerprint: str) -> None:
        with self._lock:
            self._items.pop(self._key(user, fingerprint), None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


HOLD = KeyHold()
"""Der eine Speicher des Prozesses: Zertifikatsinventar legt ab, „Software“ holt ab."""
