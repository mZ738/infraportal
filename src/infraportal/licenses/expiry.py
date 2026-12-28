"""Lizenzen und Zugänge als Quellen der Aufgaben aus Abläufen (``expirytasks.Source``).

Regeln (docs/lizenzen.md):

- **Lizenz** mit Ablauf: fällig am Ablauftag. Mit einer Kündigungsfrist zählt der
  Kündigungstermin. Die Frist ist ein freier Text („3 Monate zum Laufzeitende“): Gerechnet wird
  nur, wenn er genau eine Dauer aus Zahl und Tag, Woche, Monat oder Jahr nennt; sonst bleibt
  der Ablauftag die Fälligkeit und der Text steht in der Beschreibung. Ist der Kündigungstermin
  schon vorbei, ist die Aufgabe ebenfalls am Ablauftag fällig.
- **Zugang** mit Ablauf: fällig am Ablauftag. Deaktivierte und nicht mehr gefundene Zugänge
  bekommen keine Aufgabe (sie melden auch sonst nichts, ``evaluate.py``).
- Zuständig ist, wer bei der Lizenz unter „Zuständig“ und beim Zugang unter „Besitzer“ steht;
  beides ist freier Text, den die Aufgaben einem Benutzer zuordnen.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from datetime import date, timedelta

from ..expirytasks import KIND_CREDENTIAL, KIND_LICENSE, Candidate, Current
from .models import Credential, License
from .repository import LicenseRepository

_PERIOD = re.compile(r"(?<![\w.,])(\d{1,3})[\s-]*(tag|woche|monat|jahr)", re.IGNORECASE)


def _months_before(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 - months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def notice_day(notice: str, ends_on: date) -> date | None:
    """Kündigungstermin aus der Kündigungsfrist: der Ablauftag minus die genannte Dauer.

    None, wenn der Text keine oder mehr als eine Dauer nennt („3 Monate, frühestens nach 12
    Monaten“): Dann rät das Portal nicht."""
    found = _PERIOD.findall(notice)
    if len(found) != 1:
        return None
    count, unit = int(found[0][0]), found[0][1].lower()
    if count == 0:
        return None
    try:
        if unit == "tag":
            return ends_on - timedelta(days=count)
        if unit == "woche":
            return ends_on - timedelta(weeks=count)
        return _months_before(ends_on, count * (12 if unit == "jahr" else 1))
    except (ValueError, OverflowError):
        return None


def _when(day: date) -> str:
    return day.strftime("%d.%m.%Y")


class LicenseExpiry:
    kind = KIND_LICENSE

    def __init__(self, repository: LicenseRepository) -> None:
        self._repository = repository

    def candidates(self, today: date, lead_days: int) -> list[Candidate]:
        found = []
        for item in self._repository.licenses():
            if item.ends_on is None or item.ends_on < today:
                continue
            cancel_by = notice_day(item.notice, item.ends_on) if item.notice else None
            due_on = cancel_by if cancel_by is not None and cancel_by >= today else item.ends_on
            if (due_on - today).days > lead_days:
                continue
            found.append(self._candidate(item, item.ends_on, due_on, cancel_by))
        return found

    def _candidate(
        self, item: License, ends_on: date, due_on: date, cancel_by: date | None
    ) -> Candidate:
        if due_on != ends_on:
            title = (
                f"Lizenz {item.label}: Kündigung bis {_when(due_on)}, Ablauf am {_when(ends_on)}"
            )
            summary = (
                f"läuft am {_when(ends_on)} ab. Kündigungstermin ist der {_when(due_on)}"
                f" (Kündigungsfrist „{item.notice}“): Bis dahin verlängern oder kündigen."
            )
        else:
            title = f"Lizenz {item.label} läuft am {_when(ends_on)} ab"
            summary = f"läuft am {_when(ends_on)} ab."
            if cancel_by is not None:
                summary += (
                    f" Der Kündigungstermin {_when(cancel_by)} (Kündigungsfrist"
                    f" „{item.notice}“) ist verstrichen."
                )
            elif item.notice:
                summary += (
                    f" Kündigungsfrist laut Eintrag: „{item.notice}“; einen Termin konnte das"
                    " Portal daraus nicht berechnen."
                )
        lines = [f"Ablauf: {_when(ends_on)}"]
        for label, value in (
            ("Hersteller", item.vendor),
            ("Lizenznummer", item.license_number),
            ("Vertragsnummer", item.contract),
            ("Kündigungsfrist", item.notice),
            ("Zuständig", item.responsible),
        ):
            if value:
                lines.append(f"{label}: {value}")
        return Candidate(
            kind=self.kind,
            object_id=item.id,
            ref=f"licenses/licenses/{item.id}",
            title=title,
            expires_on=ends_on,
            due_on=due_on,
            team=item.team,
            summary=summary,
            lines=tuple(lines),
            tenants=item.tenants,
            owner_names=(item.responsible,) if item.responsible else (),
            owner_title="Zuständig",
        )

    def current(self, object_ids: Sequence[int]) -> dict[int, Current]:
        wanted = set(object_ids)
        return {
            item.id: Current(item.ends_on)
            for item in self._repository.licenses()
            if item.id in wanted
        }


class CredentialExpiry:
    kind = KIND_CREDENTIAL

    def __init__(self, repository: LicenseRepository) -> None:
        self._repository = repository

    def candidates(self, today: date, lead_days: int) -> list[Candidate]:
        found = []
        for item in self._repository.credentials():
            if item.expires_on is None or item.disabled or item.missing:
                continue
            if item.expires_on < today or (item.expires_on - today).days > lead_days:
                continue
            found.append(self._candidate(item, item.expires_on))
        return found

    def _candidate(self, item: Credential, expires_on: date) -> Candidate:
        lines = [f"Ablauf: {_when(expires_on)}", f"Art: {item.kind_title}"]
        for label, value in (
            ("Dienst", item.service),
            ("Besitzer", item.owner),
            ("Quelle", item.source_title),
        ):
            if value:
                lines.append(f"{label}: {value}")
        return Candidate(
            kind=self.kind,
            object_id=item.id,
            ref=f"licenses/credentials/{item.id}",
            title=f"Zugang {item.name} läuft am {_when(expires_on)} ab",
            expires_on=expires_on,
            due_on=expires_on,
            team=item.team,
            summary=f"läuft am {_when(expires_on)} ab.",
            lines=tuple(lines),
            owner_names=(item.owner,) if item.owner else (),
            owner_title="Besitzer",
        )

    def current(self, object_ids: Sequence[int]) -> dict[int, Current]:
        wanted = set(object_ids)
        return {
            item.id: Current(item.expires_on)
            for item in self._repository.credentials()
            if item.id in wanted
        }
