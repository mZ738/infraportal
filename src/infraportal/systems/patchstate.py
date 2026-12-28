"""Patch- und Neustart-Stand eines Servers (seit 2.1.0).

Zwei Wege, die zusammen gelten: der Vergleich der Revision mit anderen Servern desselben Builds
und das Datum des letzten Updates gegen den Patchday. Der Patchday wird gerechnet (zweiter
Dienstag des Monats), nicht abgefragt. Beurteilt werden nur Windows-Server; alles andere weist
die Seite ehrlich als „nicht beurteilbar“ aus.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import SystemRecord
    from .updates import UpdateCount

STATE_MISSING = "missing"
STATE_REBOOT = "reboot"
STATE_PENDING = "pending"
STATE_CURRENT = "current"
STATE_UNKNOWN = "unknown"
STATES = (STATE_MISSING, STATE_REBOOT, STATE_PENDING, STATE_CURRENT, STATE_UNKNOWN)
STATE_TITLES = {
    STATE_MISSING: "Patchday fehlt",
    STATE_REBOOT: "Neustart ausstehend",
    STATE_PENDING: "Updates offen",
    STATE_CURRENT: "aktuell",
    STATE_UNKNOWN: "nicht beurteilbar",
}


def patchday(year: int, month: int) -> date:
    """Zweiter Dienstag des Monats."""
    first = date(year, month, 1)
    return first + timedelta(days=(1 - first.weekday()) % 7 + 7)


def due_patchday(today: date, grace_days: int) -> date:
    """Der jüngste Patchday, dessen Karenz abgelaufen ist."""
    year, month = today.year, today.month
    while True:
        day = patchday(year, month)
        if day + timedelta(days=grace_days) <= today:
            return day
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)


@dataclass(frozen=True)
class TopRevision:
    """Höchste Revision eines Builds unter allen Servern."""

    revision: int
    first_seen: datetime
    servers: int
    """So viele Server melden diesen Build mit einer lesbaren Revision."""


@dataclass(frozen=True)
class PatchState:
    state: str
    reasons: tuple[str, ...] = ()
    top_revision: int | None = None
    uptime_days: int | None = None
    long_uptime: bool = False
    urgent: bool = False
    """Nur bei „Updates offen“ (seit 3.59.0): ein Fehler oder eine erreichte Frist."""

    @property
    def title(self) -> str:
        return STATE_TITLES[self.state]


def _number(text: str) -> int | None:
    return int(text) if text.isdigit() else None


def top_revisions(
    systems: list, first_seen: dict[tuple[str, str], datetime], now: datetime
) -> dict[str, TopRevision]:
    """Je Build die höchste gemeldete Revision und seit wann sie bekannt ist."""
    best: dict[str, tuple[int, int]] = {}
    for system in systems:
        revision = _number(system.os_revision)
        if system.os_family != "windows" or not system.os_build or revision is None:
            continue
        top, count = best.get(system.os_build, (-1, 0))
        best[system.os_build] = (max(top, revision), count + 1)
    return {
        build: TopRevision(top, first_seen.get((build, str(top)), now), count)
        for build, (top, count) in best.items()
    }


def assess(
    system: SystemRecord,
    top: TopRevision | None,
    now: datetime,
    *,
    grace_days: int = 14,
    uptime_warn_days: int = 45,
    updates: UpdateCount | None = None,
    today: date | None = None,
) -> PatchState:
    """Stand eines Servers. ``top`` ist die höchste Revision seines Builds, falls bekannt.

    ``updates`` (seit 3.59.0) zählt die bereitgestellten Updates, die der Client des
    Configuration Manager als offen meldet; None, wenn der Server die Liste nicht meldet. Mit
    offenen Updates ist ein Server nie „aktuell“.

    ``today`` ist der Tag in der Zeitzone des Portals, an dem sich entscheidet, ob die Karenz
    eines Patchdays abgelaufen ist; ohne Angabe der Tag von ``now`` (bis 4.11.0 immer so, und
    ``now`` war UTC)."""
    uptime = (now - system.last_boot).days if system.last_boot else None
    long_uptime = uptime is not None and uptime >= uptime_warn_days
    common = {"uptime_days": uptime, "long_uptime": long_uptime}
    if not system.has_report:
        return PatchState(STATE_UNKNOWN, ("Der Server hat noch keine Daten gemeldet.",), **common)
    if system.os_family != "windows":
        if system.reboot_pending:
            return PatchState(
                STATE_REBOOT, ("Der Server meldet einen ausstehenden Neustart.",), **common
            )
        return PatchState(
            STATE_UNKNOWN, ("Kein Windows: Der Patchday wird nicht beurteilt.",), **common
        )

    reasons: list[str] = []
    revision = _number(system.os_revision)
    comparable = top is not None and revision is not None and top.servers > 1
    if comparable and top is not None and revision is not None and revision < top.revision:
        known = (now - top.first_seen).days
        if known >= grace_days:
            reasons.append(
                f"Revision {revision}, andere Server mit Build {system.os_build} haben"
                f" {top.revision} seit {known} Tagen."
            )
    updated: date | None = None
    if system.last_update:
        try:
            updated = date.fromisoformat(system.last_update)
        except ValueError:
            updated = None
    if updated is not None:
        due = due_patchday(today or now.date(), grace_days)
        if updated < due:
            reasons.append(
                f"Letztes Update am {updated:%d.%m.%Y}, der Patchday war am {due:%d.%m.%Y}."
            )
    top_value = top.revision if top is not None else None
    open_updates = updates if updates is not None and updates.total else None
    if reasons:
        if open_updates is not None:
            reasons.append(open_updates.reason)
        return PatchState(STATE_MISSING, tuple(reasons), top_revision=top_value, **common)
    if system.reboot_pending or (open_updates is not None and open_updates.restart):
        why = ["Der Server meldet einen ausstehenden Neustart."] if system.reboot_pending else []
        if open_updates is not None:
            why.append(open_updates.reason)
        return PatchState(STATE_REBOOT, tuple(why), top_revision=top_value, **common)
    if open_updates is not None:
        return PatchState(
            STATE_PENDING,
            (open_updates.reason,),
            top_revision=top_value,
            urgent=open_updates.urgent,
            **common,
        )
    if not comparable and updated is None:
        why = (
            "Kein anderer Server meldet diesen Build, und das Datum des letzten Updates"
            " ist nicht lesbar."
        )
        return PatchState(STATE_UNKNOWN, (why,), top_revision=top_value, **common)
    return PatchState(STATE_CURRENT, top_revision=top_value, **common)
