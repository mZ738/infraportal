"""Passwort-Hashing, Tokens und Login-Drosselung."""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

# NIST SP 800-63B-4: 15 Zeichen, wenn das Passwort der einzige Faktor ist (seit 2.10.0,
# vorher 12). Gespeicherte Passwörter bleiben gültig; die Regel gilt beim nächsten Setzen.
MIN_PASSWORD_LENGTH = 15
MIN_DISTINCT_CHARACTERS = 5
_COMMON_PASSWORDS_FILE = Path(__file__).with_name("haeufige-passwoerter.txt")
MAX_PASSWORD_LENGTH = 1024

# scrypt-Parameter nach OWASP-Empfehlung (N=2^17, r=8, p=1 ≈ 128 MiB RAM).
_SCRYPT_N = 2**17
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_MAXMEM = 256 * 1024 * 1024


class PasswordPolicyError(ValueError):
    """Passwort erfüllt die Mindestanforderungen nicht."""


@functools.lru_cache(maxsize=1)
def common_passwords() -> frozenset[str]:
    """Häufige Passwörter ab 15 Zeichen, klein geschrieben; Herkunft: Datei …-LIZENZ.txt.

    Die Liste liegt im Paket und wird nie nach außen abgefragt. Fehlt sie (beschädigte
    Installation), gilt nur die übrige Regel: Ein Passwort setzen muss möglich bleiben.
    """
    try:
        text = _COMMON_PASSWORDS_FILE.read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    return frozenset(line for line in text.split("\n") if line)


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Das Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen lang sein"
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError("Das Passwort ist zu lang")
    folded = password.casefold()
    if len(set(folded)) < MIN_DISTINCT_CHARACTERS:
        raise PasswordPolicyError(
            "Das Passwort besteht aus zu wenigen verschiedenen Zeichen. Bitte ein anderes wählen"
        )
    if folded in common_passwords():
        raise PasswordPolicyError(
            "Dieses Passwort steht auf einer Liste häufiger Passwörter. Bitte ein anderes wählen"
        )


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
        maxmem=_SCRYPT_MAXMEM,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(digest_b64, validate=True)
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
            maxmem=_SCRYPT_MAXMEM,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, expected)


# Hash für unbekannte Benutzer, damit die Antwortzeit keine Benutzernamen verrät.
_DUMMY_HASH: str | None = None
_DUMMY_LOCK = threading.Lock()


def dummy_password_check(password: str) -> None:
    global _DUMMY_HASH
    with _DUMMY_LOCK:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_urlsafe(32))
        dummy = _DUMMY_HASH
    verify_password(password, dummy)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    # UTF-8, nicht ASCII: Ein Cookie mit anderen Zeichen ist ein falsches Token, kein Absturz
    # (bis 2.6.3 ein HTTP 500 auf jeder Seite). Für echte Tokens ist das Ergebnis dasselbe.
    return hashlib.sha256(token.encode("utf-8", "surrogateescape")).hexdigest()


def tokens_equal(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class OncePer:
    """Lässt ein Ereignis je Schlüssel höchstens einmal je Zeitfenster durch (seit 3.45.0).

    Für das Änderungsprotokoll bei gedrosselten Anmeldungen: Ohne Grenze schrieb jeder
    gedrosselte Versuch einen Eintrag, ein Angreifer füllte damit das Protokoll. Prozesslokal wie
    ``LoginThrottle``; höchstens ``max_keys`` Schlüssel, ältere fallen zuerst heraus.
    """

    def __init__(
        self,
        window_seconds: float = 900.0,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window = window_seconds
        self._max_keys = max_keys
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()
        self._now = clock

    def first(self, key: str) -> bool:
        """True, wenn der Schlüssel im Zeitfenster noch nicht vorkam (und merkt ihn sich)."""
        with self._lock:
            now = self._now()
            last = self._seen.get(key)
            if last is not None and now - last < self._window:
                return False
            if len(self._seen) >= self._max_keys:
                for stale in [k for k, t in self._seen.items() if now - t >= self._window]:
                    del self._seen[stale]
                while len(self._seen) >= self._max_keys:
                    del self._seen[next(iter(self._seen))]
            self._seen.pop(key, None)
            self._seen[key] = now
            return True


class LoginThrottle:
    """Begrenzt fehlgeschlagene Logins je Schlüssel (z. B. IP + Benutzername).

    Prozesslokal; bei mehreren Worker-Prozessen gilt das Limit je Prozess.
    """

    def __init__(
        self,
        max_failures: int = 5,
        window_seconds: float = 900.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max_failures
        self._window = window_seconds
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._now = clock

    def _prune(self, key: str, now: float) -> deque[float]:
        entries = self._failures.get(key)
        if entries is None:
            return deque()
        while entries and now - entries[0] > self._window:
            entries.popleft()
        if not entries:
            del self._failures[key]
        return entries

    def is_blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, self._now())) >= self._max_failures

    def try_acquire(self, key: str) -> bool:
        """Zählt einen Versuch, falls noch erlaubt (atomar: parallele Versuche umgehen das Limit
        nicht). Bei erfolgreicher Anmeldung mit release() bzw. reset() zurücknehmen."""
        with self._lock:
            now = self._now()
            if len(self._prune(key, now)) >= self._max_failures:
                return False
            self._failures.setdefault(key, deque()).append(now)
            return True

    def release(self, key: str) -> None:
        """Nimmt den zuletzt gezählten Versuch zurück (erfolgreiche Anmeldung)."""
        with self._lock:
            entries = self._failures.get(key)
            if entries:
                entries.pop()
                if not entries:
                    del self._failures[key]

    def record_failure(self, key: str) -> None:
        with self._lock:
            now = self._now()
            self._prune(key, now)
            self._failures.setdefault(key, deque()).append(now)
            if len(self._failures) > 10_000:
                for stale in [k for k, v in self._failures.items() if now - v[-1] > self._window]:
                    del self._failures[stale]

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


class AccountPace:
    """Weicher Zähler je Konto über alle Adressen.

    ``LoginThrottle`` zählt je Adresse; wer ein Konto von vielen Adressen aus angreift, bliebe
    darunter. Hier zählen die Versuche je Konto, gleich woher. Die ersten ``free`` im Zeitfenster
    gehen sofort durch, danach höchstens einer je ``interval_seconds``. Eine harte Sperre gibt es
    mit Absicht nicht: Ein Angreifer könnte damit jedes Konto aussperren. Der Inhaber kommt nach
    wenigen Sekunden wieder dran, der Angreifer schafft nur noch wenige Versuche je Minute.

    Prozesslokal wie ``LoginThrottle``; höchstens ``max_keys`` Konten, ältere fallen heraus.
    """

    def __init__(
        self,
        free: int = 10,
        interval_seconds: float = 10.0,
        window_seconds: float = 900.0,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._free = free
        self._interval = interval_seconds
        self._window = window_seconds
        self._max_keys = max_keys
        self._attempts: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._now = clock

    def try_acquire(self, key: str) -> bool:
        """Zählt einen Versuch, falls er jetzt dran ist; bei Erfolg mit release() zurücknehmen."""
        with self._lock:
            now = self._now()
            entries = self._attempts.get(key)
            if entries is not None:
                while entries and now - entries[0] > self._window:
                    entries.popleft()
                if len(entries) >= self._free and now - entries[-1] < self._interval:
                    return False
            elif len(self._attempts) >= self._max_keys:
                for stale in [k for k, v in self._attempts.items() if now - v[-1] > self._window]:
                    del self._attempts[stale]
                while len(self._attempts) >= self._max_keys:
                    del self._attempts[next(iter(self._attempts))]
            self._attempts.setdefault(key, deque()).append(now)
            return True

    def release(self, key: str) -> None:
        """Nimmt den zuletzt gezählten Versuch zurück (erfolgreiche Anmeldung).

        Nicht alles: Sonst hätte ein Angreifer nach jeder Anmeldung des Inhabers wieder ``free``
        Versuche frei.
        """
        with self._lock:
            entries = self._attempts.get(key)
            if entries:
                entries.pop()
                if not entries:
                    del self._attempts[key]
