"""Automatisches Update: Einstellungen, Stand der Windows-Aufgabe, Termin und Plan-Datei.

Das Portal installiert nichts selbst. Es tauscht mit der Aufgabe der Aufgabenplanung zwei Dateien
im Ordner ``AUTO_UPDATE_DIR`` aus (der Installer trägt ihn ein; ohne ihn, etwa unter Docker, gibt
es die Funktion nicht):

* ``status/status.json`` schreibt die Aufgabe, das Portal liest nur: welches Paket bereitliegt,
  was gerade läuft und wie das letzte Update ausging.
* ``plan/plan.json`` schreibt nur das Portal: ob und wann das Paket mit dieser Prüfsumme
  installiert werden darf. Der Ordner der Pakete steht nie darin, denn die Aufgabe läuft mit mehr
  Rechten als das Portal; er kommt allein aus der Konfiguration der Aufgabe.

Dieses Modul kennt weder Datenbank noch Oberfläche. Den Ablauf hält ``autoupdateplan.py``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time as clock_time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .env import ConfigError, env_bool, env_int, env_str, parse_clock

FORMAT = 1
MAX_STATUS_BYTES = 64 * 1024
DEFAULT_TIME = "20:00"
DEFAULT_NOTICE_HOURS = 24
MIN_NOTICE_HOURS, MAX_NOTICE_HOURS = 1, 336
WINDOW = timedelta(hours=2)
"""So lange nach dem Termin beginnt die Aufgabe das Update noch; danach plant das Portal neu."""
STALE_AFTER = timedelta(minutes=30)
"""Die Aufgabe meldet sich alle 5 Minuten; ein älterer Stand heißt, dass sie nicht läuft."""
WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
WEEKDAY_NAMES = (
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
)

READY = "bereit"
FAILED = "fehlgeschlagen"
PACKAGE_STATES = {
    READY: "bereit",
    "unvollstaendig": "unvollständig, die Prüfsummendatei oder ein Teil der ZIP-Datei fehlt noch",
    "pruefsumme": "abgelehnt, die Prüfsumme stimmt nicht",
    "aelter": "nicht neuer als die installierte Version",
    FAILED: "fehlgeschlagen, das Update mit diesem Paket ist nicht gelungen",
}
OK = "ok"
RESULTS = {
    OK: "erfolgreich",
    "zurueckgerollt": "fehlgeschlagen, die vorherige Version läuft wieder",
    "nicht_begonnen": "nicht begonnen, die vorherige Version läuft weiter",
    "kaputt": "fehlgeschlagen, das Portal bitte von Hand prüfen",
}

_VERSION = re.compile(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


# --- Einstellungen --------------------------------------------------------------------------------


@dataclass(frozen=True)
class AutoUpdateSettings:
    directory: Path | None = None
    """Austauschordner aus ``portal.env``; None = die Funktion gibt es hier nicht."""
    enabled: bool = True
    at: str = DEFAULT_TIME
    """Uhrzeit (HH:MM) in der Zeitzone des Portals."""
    days: tuple[int, ...] = tuple(range(7))
    """Erlaubte Wochentage, 0 = Montag."""
    notice_hours: int = DEFAULT_NOTICE_HOURS

    @property
    def available(self) -> bool:
        return self.directory is not None


def parse_days(raw: str, key: str = "AUTO_UPDATE_DAYS") -> tuple[int, ...]:
    """Wochentage als Kürzel oder Name, mit Komma getrennt; leer = alle."""
    names = {name.casefold(): i for i, name in enumerate(WEEKDAYS)}
    names |= {name.casefold(): i for i, name in enumerate(WEEKDAY_NAMES)}
    found = set()
    for part in raw.split(","):
        word = part.strip().casefold()
        if not word:
            continue
        if word not in names:
            raise ConfigError(f"{key}: Wochentage als {', '.join(WEEKDAYS)}")
        found.add(names[word])
    return tuple(sorted(found)) or tuple(range(7))


def load_auto_update(source: Mapping[str, str]) -> AutoUpdateSettings:
    folder = (env_str(source, "AUTO_UPDATE_DIR") or "").strip()
    return AutoUpdateSettings(
        directory=Path(folder) if folder else None,
        enabled=env_bool(source, "AUTO_UPDATE_ENABLED", True),
        at=parse_clock(env_str(source, "AUTO_UPDATE_TIME"), "AUTO_UPDATE_TIME", DEFAULT_TIME),
        days=parse_days(env_str(source, "AUTO_UPDATE_DAYS") or ""),
        notice_hours=env_int(
            source,
            "AUTO_UPDATE_NOTICE_HOURS",
            DEFAULT_NOTICE_HOURS,
            MIN_NOTICE_HOURS,
            MAX_NOTICE_HOURS,
        ),
    )


# --- Stand der Aufgabe ----------------------------------------------------------------------------


class StatusError(ValueError):
    """Die Datei der Aufgabe fehlt oder ist nicht lesbar; die Meldung ist für die Anzeige."""


@dataclass(frozen=True)
class Package:
    version: str
    file: str
    sha256: str
    state: str
    problem: str

    @property
    def label(self) -> str:
        return PACKAGE_STATES[self.state]


@dataclass(frozen=True)
class Running:
    version: str
    started_at: datetime


@dataclass(frozen=True)
class LastRun:
    id: str
    from_version: str
    to_version: str
    started_at: datetime | None
    finished_at: datetime | None
    result: str
    message: str

    @property
    def label(self) -> str:
        return RESULTS[self.result]


@dataclass(frozen=True)
class Status:
    checked_at: datetime
    directory: str
    directory_problem: str
    installed: str
    package: Package | None
    running: Running | None
    last: LastRun | None

    def stale(self, now: datetime) -> bool:
        return now - self.checked_at > STALE_AFTER


def version_key(version: str) -> tuple[int, ...]:
    """Zum Vergleichen; ein unlesbarer Text ist älter als jede Version."""
    return tuple(int(part) for part in version.split(".")) if _VERSION.fullmatch(version) else ()


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise StatusError(f"„{name}“ hat nicht das erwartete Format")
    return value


def _text(data: Mapping[str, Any], key: str, limit: int = 300) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise StatusError(f"„{key}“ ist kein Text")
    return " ".join(_CONTROL.sub(" ", value).split())[:limit]


def _version(data: Mapping[str, Any], key: str, *, needed: bool = True) -> str:
    value = _text(data, key)
    if not value and not needed:
        return ""
    if not _VERSION.fullmatch(value):
        raise StatusError(f"„{key}“ ist keine Versionsnummer")
    return value


def _moment(data: Mapping[str, Any], key: str, *, needed: bool = True) -> datetime | None:
    value = data.get(key)
    if value is None and not needed:
        return None
    if not isinstance(value, str):
        raise StatusError(f"„{key}“ ist kein Zeitpunkt")
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        raise StatusError(f"„{key}“ ist kein Zeitpunkt") from None
    # Grenzen, damit jede Umrechnung in eine Zeitzone gelingt.
    if found.tzinfo is None or not 2000 <= found.year <= 2200:
        raise StatusError(f"„{key}“ ist kein Zeitpunkt in UTC")
    return found.astimezone(UTC)


def _needed_moment(data: Mapping[str, Any], key: str) -> datetime:
    found = _moment(data, key)
    assert found is not None  # noqa: S101 - needed=True
    return found


def _choice(data: Mapping[str, Any], key: str, known: Mapping[str, str]) -> str:
    value = _text(data, key)
    if value not in known:
        raise StatusError(f"„{key}“ hat einen unbekannten Wert")
    return value


def _package(raw: object) -> Package | None:
    if raw is None:
        return None
    data = _object(raw, "package")
    state = _choice(data, "state", PACKAGE_STATES)
    digest = _text(data, "sha256").lower()
    if (digest or state in (READY, FAILED)) and not _SHA256.fullmatch(digest):
        raise StatusError("„sha256“ ist keine Prüfsumme")
    return Package(
        # Ein unvollständiges Paket hat noch keine geprüfte Version.
        version=_version(data, "version", needed=state in (READY, FAILED)),
        file=_text(data, "file"),
        sha256=digest,
        state=state,
        problem=_text(data, "problem"),
    )


def _running(raw: object) -> Running | None:
    if raw is None:
        return None
    data = _object(raw, "running")
    return Running(_version(data, "version"), _needed_moment(data, "started_at"))


def _last(raw: object) -> LastRun | None:
    if raw is None:
        return None
    data = _object(raw, "last")
    identifier = _text(data, "id", 100)
    if not identifier:
        raise StatusError("„id“ des letzten Updates fehlt")
    return LastRun(
        id=identifier,
        from_version=_version(data, "from", needed=False),
        to_version=_version(data, "to", needed=False),
        started_at=_moment(data, "started_at", needed=False),
        finished_at=_moment(data, "finished_at", needed=False),
        result=_choice(data, "result", RESULTS),
        message=_text(data, "message"),
    )


def parse_status(text: str) -> Status:
    """Prüft den Inhalt von ``status.json``; alles Unerwartete ist ein ``StatusError``."""
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):
        raise StatusError("die Datei ist kein gültiges JSON") from None
    data = _object(raw, "status.json")
    if data.get("format") != FORMAT or isinstance(data.get("format"), bool):
        raise StatusError("das Format der Datei ist unbekannt")
    return Status(
        checked_at=_needed_moment(data, "checked_at"),
        directory=_text(data, "directory", 500),
        directory_problem=_text(data, "directory_problem"),
        installed=_version(data, "installed", needed=False),
        package=_package(data.get("package")),
        running=_running(data.get("running")),
        last=_last(data.get("last")),
    )


def read_status(directory: Path) -> Status:
    """Liest den Stand der Aufgabe; fehlt er oder ist er kaputt, wirft es ``StatusError``."""
    try:
        with (directory / "status" / "status.json").open("rb") as source:
            data = source.read(MAX_STATUS_BYTES + 1)
    except FileNotFoundError:
        raise StatusError("die Datei fehlt, die Aufgabe hat noch nichts gemeldet") from None
    except OSError as exc:
        raise StatusError(f"die Datei ist nicht lesbar ({type(exc).__name__})") from None
    if len(data) > MAX_STATUS_BYTES:
        raise StatusError("die Datei ist zu groß")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise StatusError("die Datei ist kein UTF-8") from None
    return parse_status(text)


# --- Termin ---------------------------------------------------------------------------------------


def next_due(settings: AutoUpdateSettings, zone: ZoneInfo, now: datetime) -> datetime:
    """Der nächste erlaubte Termin (UTC) mit mindestens dem eingestellten Vorlauf.

    Gerechnet wird mit der Uhr an der Wand: 20:00 bleibt 20:00, auch wenn die Uhr dazwischen
    umgestellt wird; der Vorlauf zählt echte Stunden. Eine Uhrzeit, die es am Tag der Umstellung
    nicht gibt, rückt um die übersprungene Stunde nach hinten; gibt es sie zweimal, gilt die erste.
    """
    earliest = now.astimezone(UTC) + timedelta(hours=settings.notice_hours)
    clock = time.fromisoformat(settings.at)
    day = earliest.astimezone(zone).date()
    for offset in range(9):
        wanted = day + timedelta(days=offset)
        due = datetime.combine(wanted, clock, tzinfo=zone).astimezone(UTC)
        if wanted.weekday() in settings.days and due >= earliest:
            return due
    raise AssertionError("kein erlaubter Wochentag")  # days ist nie leer


def day_words(day: date, today: date) -> str:
    """„Heute“, „Morgen“ oder „Am Montag, 04.01.“."""
    distance = (day - today).days
    if distance == 0:
        return "Heute"
    if distance == 1:
        return "Morgen"
    return f"Am {WEEKDAY_NAMES[day.weekday()]}, {day:%d.%m.}"


def notice_text(due: datetime, zone: ZoneInfo, now: datetime, version: str = "") -> str:
    """Die Meldung an die Benutzer; ohne ``version`` für die Anmeldeseite."""
    what = f"das Portal automatisch auf Version {version}" if version else "das Portal automatisch"
    rest = f"wird {what} aktualisiert und ist kurz nicht erreichbar."
    if due <= now:
        return f"In wenigen Minuten {rest}"
    local = due.astimezone(zone)
    return f"{day_words(local.date(), now.astimezone(zone).date())} um {local:%H:%M} Uhr {rest}"


# --- Plan-Datei -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    enabled: bool = False
    due_at: datetime | None = None
    version: str = ""
    sha256: str = ""
    retry: bool = False

    def text(self) -> str:
        due = self.due_at.astimezone(UTC) if self.due_at else None
        return json.dumps(
            {
                "format": FORMAT,
                "enabled": self.enabled,
                "due_at": due.strftime("%Y-%m-%dT%H:%M:%SZ") if due else None,
                "version": self.version,
                "sha256": self.sha256,
                "retry": self.retry,
            }
        )


def write_plan(directory: Path, plan: Plan) -> None:
    """Ersetzt ``plan.json`` in einem Schritt, wenn sich etwas ändert.

    Den Ordner legt der Installer mit seinen Rechten an; fehlt er, ist das ein ``OSError``.
    """
    target = directory / "plan" / "plan.json"
    data = plan.text().encode("utf-8")
    try:
        with target.open("rb") as source:
            if source.read(len(data) + 1) == data:
                return
    except OSError:
        pass  # fehlt noch oder ist nicht lesbar: neu schreiben
    draft = target.with_name(f"plan-{secrets.token_hex(8)}.tmp")
    try:
        with draft.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        for wait in (0.1, 0.4, None):
            try:
                draft.replace(target)
                break
            except PermissionError:
                # Unter Windows, solange die Aufgabe die Datei gerade liest.
                if wait is None:
                    raise
                clock_time.sleep(wait)
    finally:
        draft.unlink(missing_ok=True)
