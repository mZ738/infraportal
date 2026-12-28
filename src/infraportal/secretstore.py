"""Secrets der Einstellungen verschlüsselt in der Datenbank (seit 1.19.0).

Verfahren: Fernet aus ``cryptography`` (AES-128-CBC und HMAC-SHA256, laut Doku „ideal for
encrypting data that easily fits in memory“). Der Schlüssel liegt in einer eigenen Datei
(SECRET_KEY_FILE), nicht in der Datenbank: Eine kopierte Datenbank oder ein Backup allein verrät
keine Secrets. Wer die Datenbank wiederherstellt, braucht die Schlüsseldatei mit.

Gespeichert wird ``enc:v1:<Fernet-Token>``. Ein Wert ohne dieses Präfix ist kein Secret dieses
Verfahrens und wird abgelehnt, nicht durchgereicht.

Die Datei darf mehrere Schlüssel enthalten, je Zeile einen
(``MultiFernet``): Mit dem ersten wird verschlüsselt, mit jedem entschlüsselt.
``secret-key --rotate`` stellt einen neuen Schlüssel vorn an, verschlüsselt alle Werte neu und
behält die bisherigen zum Lesen. Eine Datei mit genau einem Schlüssel gilt unverändert.

Einen Kontext (Name der Einstellung) im Chiffrat gibt es nicht: Fernet kennt keine zusätzlich
authentisierten Daten, und ein neues Format (``enc:v2:``) könnte eine ältere Version nach einem
Zurückgehen nicht mehr lesen.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from .env import ConfigError, env_str

logger = logging.getLogger(__name__)

PREFIX = "enc:v1:"
KEY_FILE_NAME = "portal.key"

ENCRYPTED_COLUMNS = (
    ("app_settings", "value"),
    ("monitor_receivers", "secret"),
    ("monitor_receivers", "token"),
    ("user_receivers", "secret"),
    ("user_receivers", "token"),
    # Seit 4.0.0: API-Tokens je Client (apitokens.py).
    ("api_tokens", "secret"),
    # Seit 4.2.0: eigenes Zugriffstoken für Azure DevOps je Benutzer (devopsaccounts.py).
    ("user_devops_tokens", "secret"),
)
"""Wo verschlüsselte Werte stehen; ``secret-key --rotate`` verschlüsselt sie alle neu."""


class SecretError(Exception):
    """Ein Secret ließ sich nicht ver- oder entschlüsseln; die Meldung nennt nie einen Wert."""


def key_file_path(env: dict[str, str]) -> Path:
    """SECRET_KEY_FILE, sonst portal.key neben der Datenbank."""
    configured = env_str(env, "SECRET_KEY_FILE")
    if configured:
        return Path(configured)
    database = Path(env_str(env, "DATABASE_PATH", "data/portal.sqlite3") or "data/portal.sqlite3")
    return database.parent / KEY_FILE_NAME


def create_key_file(path: Path) -> bool:
    """Legt eine neue Schlüsseldatei an; eine vorhandene bleibt unberührt. True, wenn neu.

    Erst vollständig in eine eigene Datei schreiben, dann per Hardlink an den Zielnamen: Ein
    gleichzeitiger zweiter Start sieht nie eine halb geschriebene Datei, und keiner überschreibt
    den anderen.
    """
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(Fernet.generate_key() + b"\n")
        try:
            os.link(temporary, path)
        except FileExistsError:
            return False
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("Schlüsseldatei für Secrets angelegt: %s", path)
    return True


def read_keys(path: Path) -> list[bytes]:
    """Die Schlüssel der Datei, je Zeile einer; leere Zeilen zählen nicht."""
    return [line.strip() for line in path.read_bytes().splitlines() if line.strip()]


def _fernet_of(keys: list[bytes]) -> MultiFernet:
    """Erster Schlüssel verschlüsselt, alle entschlüsseln; ValueError ohne gültigen Schlüssel."""
    return MultiFernet([Fernet(key) for key in keys])


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


class SecretBox:
    """Ver- und entschlüsselt Secrets mit den Schlüsseln aus der Datei.

    Ändert sich die Datei (``secret-key --rotate``), liest die nächste Ver- oder Entschlüsselung
    sie neu: Ein laufendes Portal braucht dafür keinen Neustart.
    """

    def __init__(self, path: Path, *, allow_create: bool = True) -> None:
        """``allow_create=False``: Fehlt die Datei, keinen neuen Schlüssel anlegen. Das gilt, sobald
        es verschlüsselte Werte gibt; ein neuer Schlüssel machte sie endgültig unlesbar."""
        self.path = path
        self.allow_create = allow_create
        self._fernet: MultiFernet | None = None
        self._stamp: tuple[int, int] | None = None

    @classmethod
    def from_env(cls, env: dict[str, str], *, allow_create: bool = True) -> SecretBox:
        return cls(key_file_path(env), allow_create=allow_create)

    def _key(self, create: bool) -> MultiFernet:
        # Fehlt die Datei inzwischen, gilt der schon gelesene Schlüssel weiter (wie bisher).
        if self._fernet is not None and _stamp(self.path) in (None, self._stamp):
            return self._fernet
        if self._fernet is not None:
            return self._load()
        if not self.path.exists():
            if not create:
                raise SecretError(f"Schlüsseldatei fehlt: {self.path}")
            if not self.allow_create:
                raise SecretError(
                    f"Schlüsseldatei fehlt: {self.path}. Es gibt verschlüsselte Werte; ein neuer"
                    " Schlüssel machte sie unlesbar. Datei zurücklegen oder SECRET_KEY_FILE prüfen."
                )
            try:
                create_key_file(self.path)
            except OSError as exc:
                raise SecretError(
                    f"Schlüsseldatei {self.path} lässt sich nicht anlegen ({type(exc).__name__});"
                    " der Installer legt sie an, oder SECRET_KEY_FILE nennt eine vorhandene"
                ) from exc
        return self._load()

    def _load(self) -> MultiFernet:
        try:
            stamp = _stamp(self.path)
            self._fernet = _fernet_of(read_keys(self.path))
            self._stamp = stamp
        except (OSError, ValueError) as exc:
            raise SecretError(
                f"Schlüsseldatei {self.path} nicht lesbar ({type(exc).__name__})"
            ) from exc
        return self._fernet

    def encrypt(self, value: str) -> str:
        return PREFIX + self._key(create=True).encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt(self, stored: str) -> str:
        if not stored.startswith(PREFIX):
            raise SecretError("kein verschlüsselter Wert")
        try:
            return self._key(create=False).decrypt(stored[len(PREFIX) :].encode("ascii")).decode()
        except InvalidToken as exc:
            raise SecretError("passt nicht zur Schlüsseldatei") from exc

    def check(self) -> None:
        """Wirft SecretError, wenn die Schlüsseldatei fehlt oder nicht passt."""
        self._key(create=False)

    @property
    def available(self) -> bool:
        return self.path.exists()


@dataclass(frozen=True)
class Rotation:
    """Ergebnis von ``rotate_key``: neu verschlüsselte Werte und Schlüssel in der Datei."""

    values: int
    keys: int


def _write_keys(path: Path, keys: list[bytes]) -> None:
    """Schreibt die Schlüsseldatei ganz neu: erst eine eigene Datei, dann an ihren Platz."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.rotate")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(b"\n".join(keys) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _encrypted_values(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    found: list[tuple[str, str, str]] = []
    for table, column in ENCRYPTED_COLUMNS:
        if table not in tables:
            continue
        # Namen aus ENCRYPTED_COLUMNS, keine Eingabe.
        query = f'SELECT "{column}" FROM "{table}" WHERE "{column}" LIKE ?'  # noqa: S608
        found += [(table, column, row[0]) for row in conn.execute(query, (PREFIX + "%",))]
    return found


def rotate_key(path: Path, database_path: Path) -> Rotation:
    """Neuer Schlüssel vorn in der Datei, alle Werte damit neu verschlüsselt.

    Die bisherigen Schlüssel bleiben dahinter zum Lesen. Erst wird geprüft, dass jeder Wert zur
    Datei passt, dann die Datei geschrieben, dann die Datenbank: Scheitert der letzte Schritt,
    lesen die bisherigen Schlüssel die Werte weiter. Gibt nie einen Schlüssel oder Wert aus.
    """
    old = SecretBox(path, allow_create=False)
    old.check()
    keys = read_keys(path)
    if not database_path.is_file():
        raise SecretError(f"Datenbank fehlt: {database_path}")
    uri = database_path.resolve().as_uri() + "?mode=rw"
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
            found = _encrypted_values(conn)
            current = old._key(create=False)
            for table, column, value in found:
                try:
                    current.decrypt(value[len(PREFIX) :].encode("ascii"))
                except (InvalidToken, UnicodeEncodeError) as exc:
                    raise SecretError(
                        f"Ein Wert in {table}.{column} passt nicht zur Schlüsseldatei; nichts"
                        " geändert"
                    ) from exc
            fresh = Fernet.generate_key()
            try:
                _write_keys(path, [fresh, *keys])
            except OSError as exc:
                raise SecretError(
                    f"Schlüsseldatei {path} lässt sich nicht schreiben ({type(exc).__name__});"
                    " nichts geändert"
                ) from exc
            rotated = _fernet_of([fresh, *keys])
            with conn:
                for table, column, value in found:
                    token = rotated.rotate(value[len(PREFIX) :].encode("ascii"))
                    conn.execute(
                        f'UPDATE "{table}" SET "{column}" = ? WHERE "{column}" = ?',  # noqa: S608
                        (PREFIX + token.decode("ascii"), value),
                    )
    except sqlite3.Error as exc:
        raise SecretError(f"Datenbank nicht beschreibbar ({type(exc).__name__})") from exc
    logger.info("Schlüssel für Secrets gewechselt: %d Werte neu verschlüsselt", len(found))
    return Rotation(values=len(found), keys=len(keys) + 1)


def check_key_file(env: dict[str, str]) -> None:
    """Für ``check`` und den Installer: Schlüsseldatei lesbar?"""
    box = SecretBox.from_env(env)
    try:
        box.check()
    except SecretError as exc:
        raise ConfigError(str(exc)) from exc
