"""Wiederkehrende Wartung (seit 3.66.0): das Wartungsfenster eines Servers.

Seit 4.6.0 gilt ein Plan für einen Server, für alle Server oder für die Server eines Sachgebiets
(``maintenance_scope.py``).

Ein Plan sagt, wann ein Server regelmäßig gewartet wird: täglich, an bestimmten Wochentagen, am
n-ten Wochentag eines Monats oder am Patchday (zweiter Dienstag) plus einige Tage. Beginn und Dauer
gelten in der Zeitzone der Anzeige, auch über die Umstellung auf Sommer- oder Winterzeit hinweg.

Der Alertmanager kennt keine Wiederholung. Das Portal legt deshalb bei jedem Abgleich die
Stummschaltungen der nächsten :data:`LOOKAHEAD` an, je Termin genau eine, und merkt sie sich je
Tag. Eine solche Stummschaltung ist eine gewöhnliche Wartung: Sie steht auf der Seite „Wartung“,
schweigt die Alarme des Servers und zählt im Verfügbarkeitsbericht nicht als Ausfall.

Ein ausgesetzter Termin bekommt keine Stummschaltung (eine schon angelegte wird aufgehoben).
Wird ein Plan geändert oder gelöscht, hebt das Portal seine künftigen Stummschaltungen auf. Eine
gerade laufende bekommt nach dem Ändern das neue Ende oder endet, wenn der Termin nicht mehr
gilt; nach dem Löschen endet sie wie geplant.

Führend ist der Plan: Jeder Abgleich vergleicht ihn mit dem Alertmanager und holt nach, was beim
Ändern, Aussetzen oder Löschen nicht ging, weil der Alertmanager nicht antwortete. Dazu gehören
künftige Stummschaltungen für einen früheren Namen (Sachgebiet umbenannt) und solche, deren Plan
es nicht mehr gibt.
"""

from __future__ import annotations

import calendar
import logging
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from .. import teamscope
from ..dates import format_clock, format_day, parse_clock, parse_day
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..shared import keep
from ..team_term import TERM
from .alertmanager import AlertmanagerClient, BundleError, Silence
from .maintenance_scope import SCOPE_ALL, SCOPE_SERVER, SCOPE_TEAM, Scope

logger = logging.getLogger("infraportal.monitoring.plans")

RHYTHMS = {
    "daily": "Täglich",
    "weekly": "Wöchentlich",
    "monthly": "Monatlich",
    "patchday": "Patchday",
}
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
WEEKDAYS_SHORT = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
NTH = {1: "ersten", 2: "zweiten", 3: "dritten", 4: "vierten", 5: "letzten"}
STEP_MINUTES = 15
MAX_MINUTES = 24 * 60
MAX_OFFSET_DAYS = 27
MAX_PLANS_PER_SERVER = 10
"""Auch je Sachgebiet und für „alle Server“ (seit 4.6.0)."""
LOOKAHEAD = timedelta(days=7)
"""So weit im Voraus legt das Portal die Stummschaltungen an."""
KEEP_DAYS = 40
"""So lange bleibt die Zuordnung Tag → Stummschaltung nach dem Termin stehen."""
COMMENT_PREFIX = "Wartungsfenster: "
SAME_TIME = timedelta(minutes=1)
"""Zeiten im Alertmanager und im Plan gelten bis zu diesem Abstand als gleich."""
PATCHDAY_WEEK = 2
"""Patchday ist der zweite Dienstag eines Monats (Microsoft „Update Tuesday“)."""


def nth_weekday(year: int, month: int, nth: int, weekday: int) -> date | None:
    """n-ter Wochentag (0 = Montag) eines Monats; 5 heißt der letzte. None: gibt es nicht."""
    days = [
        date(year, month, d)
        for d in range(1, calendar.monthrange(year, month)[1] + 1)
        if date(year, month, d).weekday() == weekday
    ]
    if nth == 5:
        return days[-1]
    return days[nth - 1] if 1 <= nth <= len(days) else None


def patchday(year: int, month: int) -> date:
    # Jeder Monat hat einen zweiten Dienstag.
    return nth_weekday(year, month, PATCHDAY_WEEK, 1) or date(year, month, 8)


def _months(first: date, last: date) -> Iterator[tuple[int, int]]:
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        month += 1
        if month == 13:
            year, month = year + 1, 1


@dataclass(frozen=True)
class Plan:
    id: int
    system_id: int | None
    """Der Server; None bei einem Plan für alle Server oder ein Sachgebiet."""
    server: str
    rhythm: str
    start_time: time
    minutes: int
    valid_from: date
    comment: str
    created_by: str
    weekdays: tuple[int, ...] = ()
    nth: int = 0
    weekday: int = 0
    offset_days: int = 0
    valid_until: date | None = None
    skips: frozenset[date] = field(default_factory=frozenset)
    scope: str = SCOPE_SERVER
    """Seit 4.6.0: server, all oder team."""
    team: str = ""

    @property
    def target(self) -> Scope:
        """Wofür der Plan gilt: der Server, alle Server oder ein Sachgebiet."""
        return Scope(self.scope, server=self.server, team=self.team)

    def _candidates(self, first: date, last: date) -> Iterator[date]:
        if self.rhythm in ("daily", "weekly"):
            day = first
            while day <= last:
                if self.rhythm == "daily" or day.weekday() in self.weekdays:
                    yield day
                day += timedelta(days=1)
            return
        # Monatliche Regeln: Der Patchday plus Versatz kann in den Folgemonat fallen, deshalb
        # ab dem Vormonat rechnen.
        start = (first.replace(day=1) - timedelta(days=1)).replace(day=1)
        for year, month in _months(start, last):
            if self.rhythm == "monthly":
                found = nth_weekday(year, month, self.nth, self.weekday)
            else:
                found = patchday(year, month) + timedelta(days=self.offset_days)
            if found is not None and first <= found <= last:
                yield found

    def occurrences(self, first: date, last: date) -> Iterator[date]:
        """Termine (Tag des Beginns, Ortszeit) im Bereich, ohne ausgesetzte."""
        first = max(first, self.valid_from)
        if self.valid_until is not None:
            last = min(last, self.valid_until)
        for day in self._candidates(first, last):
            if day not in self.skips:
                yield day

    def window(self, day: date, zone: tzinfo) -> tuple[datetime, datetime]:
        """Beginn und Ende eines Termins in UTC. Die Dauer ist echte Zeit: Eine Wartung von
        01:00 bis 05:00 in der Nacht der Zeitumstellung dauert trotzdem vier Stunden."""
        start = datetime.combine(day, self.start_time, zone).astimezone(UTC)
        return start, start + timedelta(minutes=self.minutes)

    def next_windows(
        self, zone: tzinfo, *, now: datetime | None = None, count: int = 3
    ) -> list[tuple[datetime, datetime]]:
        """Die nächsten Termine, die noch nicht vorbei sind (laufender zuerst)."""
        moment = now or utc_now()
        first = moment.astimezone(zone).date() - timedelta(days=1)
        found: list[tuple[datetime, datetime]] = []
        # Höchstens 14 Monate voraus suchen; seltener als monatlich gibt es nicht.
        for day in self.occurrences(first, first + timedelta(days=430)):
            start, end = self.window(day, zone)
            if end > moment:
                found.append((start, end))
                if len(found) == count:
                    break
        return found

    def upcoming(
        self, zone: tzinfo, *, now: datetime | None = None, count: int = 5
    ) -> list[tuple[date, datetime, bool]]:
        """Die nächsten Termine samt ausgesetzten: (Tag, Beginn, ausgesetzt), zum Aussetzen."""
        moment = now or utc_now()
        first = max(moment.astimezone(zone).date() - timedelta(days=1), self.valid_from)
        last = first + timedelta(days=430)
        if self.valid_until is not None:
            last = min(last, self.valid_until)
        found: list[tuple[date, datetime, bool]] = []
        for day in self._candidates(first, last):
            start, end = self.window(day, zone)
            if end > moment:
                found.append((day, start, day in self.skips))
                if len(found) == count:
                    break
        return found

    @property
    def duration_text(self) -> str:
        hours, minutes = divmod(self.minutes, 60)
        if not minutes:
            return f"{hours} h"
        return f"{hours} h {minutes} min" if hours else f"{minutes} min"

    @property
    def describe(self) -> str:
        """Kurzbeschreibung, z. B. „Jeden 1. Montag im Monat, 22:00, 2 h“."""
        clock = self.start_time.strftime("%H:%M")
        if self.rhythm == "daily":
            text = "Täglich"
        elif self.rhythm == "weekly":
            text = "Wöchentlich " + ", ".join(WEEKDAYS_SHORT[d] for d in self.weekdays)
        elif self.rhythm == "monthly":
            text = f"Am {NTH[self.nth]} {WEEKDAYS[self.weekday]} im Monat"
        elif self.offset_days:
            text = f"Patchday + {self.offset_days} {'Tag' if self.offset_days == 1 else 'Tage'}"
        else:
            text = "Am Patchday"
        return f"{text}, {clock}, {self.duration_text}"

    @property
    def silence_comment(self) -> str:
        return f"{COMMENT_PREFIX}{self.comment}"

    def form_values(self) -> dict[str, str]:
        """Werte für das Formular „bearbeiten“."""
        hours, minutes = divmod(self.minutes, 60)
        return {
            "server": self.target.choice,
            "rhythm": self.rhythm,
            "weekdays": ",".join(str(d) for d in self.weekdays),
            "nth": str(self.nth or 1),
            "weekday": str(self.weekday),
            "offset_days": str(self.offset_days),
            "start_time": format_clock(self.start_time),
            "duration": f"{hours}:{minutes:02d}",
            "valid_from": format_day(self.valid_from),
            "valid_until": format_day(self.valid_until),
            "comment": self.comment,
        }


def default_plan_values(server: str, zone: tzinfo) -> dict[str, str]:
    """Vorgaben eines neuen Wartungsfensters: wöchentlich, ab heute, 22:00, 2 Stunden."""
    return {
        "server": server,
        "rhythm": "weekly",
        "weekdays": "",
        "nth": "1",
        "weekday": "0",
        "offset_days": "0",
        "start_time": "22:00",
        "duration": "2:00",
        "valid_from": format_day(utc_now().astimezone(zone).date()),
        "valid_until": "",
        "comment": "",
    }


@dataclass(frozen=True)
class PlanInput:
    """Geprüfte Angaben eines Formulars (siehe :func:`parse_form`)."""

    rhythm: str
    start_time: time
    minutes: int
    valid_from: date
    comment: str
    weekdays: tuple[int, ...] = ()
    nth: int = 0
    weekday: int = 0
    offset_days: int = 0
    valid_until: date | None = None


def parse_minutes(text: str) -> int:
    """Dauer als „2“, „2:30“ oder „1,5“ Stunden; Vielfaches von 15 Minuten, höchstens 24 h."""
    raw = text.strip().replace(",", ".")
    if not raw:
        raise ValueError("Bitte eine Dauer angeben.")
    try:
        if ":" in raw:
            hours_text, minutes_text = raw.split(":", 1)
            minutes = int(hours_text or "0") * 60 + int(minutes_text or "0")
        else:
            minutes = round(float(raw) * 60)
    except ValueError:
        raise ValueError("Dauer als Stunden:Minuten angeben, z. B. 2:30.") from None
    if minutes % STEP_MINUTES or not STEP_MINUTES <= minutes <= MAX_MINUTES:
        raise ValueError("Dauer in Schritten von 15 Minuten, von 0:15 bis 24:00.")
    return minutes


def parse_form(fields: dict[str, str], weekdays: Sequence[str]) -> PlanInput:
    """Formular in einen Plan übersetzen; ValueError mit Feldname vorne (``feld: Text``)."""
    rhythm = fields.get("rhythm", "")
    if rhythm not in RHYTHMS:
        raise ValueError("rhythm: Bitte einen Rhythmus wählen.")
    try:
        start_time = parse_clock(fields.get("start_time", ""))
    except ValueError as exc:
        raise ValueError(f"start_time: {exc}") from None
    if start_time.minute % STEP_MINUTES:
        raise ValueError("start_time: Beginn auf volle Viertelstunden legen.")
    try:
        minutes = parse_minutes(fields.get("duration", ""))
    except ValueError as exc:
        raise ValueError(f"duration: {exc}") from None
    try:
        valid_from = parse_day(fields.get("valid_from", ""))
    except ValueError as exc:
        raise ValueError(f"valid_from: {exc}") from None
    valid_until = None
    if fields.get("valid_until", "").strip():
        try:
            valid_until = parse_day(fields["valid_until"])
        except ValueError as exc:
            raise ValueError(f"valid_until: {exc}") from None
        if valid_until < valid_from:
            raise ValueError("valid_until: Das Ende liegt vor dem Beginn.")
    days: tuple[int, ...] = ()
    nth = weekday = offset = 0
    if rhythm == "weekly":
        try:
            days = tuple(sorted({int(d) for d in weekdays if 0 <= int(d) <= 6}))
        except ValueError:
            days = ()
        if not days:
            raise ValueError("weekdays: Mindestens einen Wochentag ankreuzen.")
    elif rhythm == "monthly":
        try:
            nth = int(fields.get("nth", ""))
            weekday = int(fields.get("weekday", ""))
        except ValueError:
            raise ValueError("nth: Woche und Wochentag wählen.") from None
        if nth not in NTH or not 0 <= weekday <= 6:
            raise ValueError("nth: Woche und Wochentag wählen.")
    elif rhythm == "patchday":
        try:
            offset = int(fields.get("offset_days", "0") or "0")
        except ValueError:
            raise ValueError("offset_days: Ganze Tage angeben.") from None
        if not 0 <= offset <= MAX_OFFSET_DAYS:
            raise ValueError(f"offset_days: 0 bis {MAX_OFFSET_DAYS} Tage nach dem Patchday.")
    return PlanInput(
        rhythm=rhythm,
        start_time=start_time,
        minutes=minutes,
        valid_from=valid_from,
        valid_until=valid_until,
        comment="",
        weekdays=days,
        nth=nth,
        weekday=weekday,
        offset_days=offset,
    )


_SELECT = (
    "SELECT p.*, COALESCE(s.name, '') AS server,"
    " (SELECT group_concat(k.day) FROM maintenance_plan_skips k WHERE k.plan_id = p.id) AS skips"
    " FROM maintenance_plans p LEFT JOIN systems s ON s.id = p.system_id"
)
# Erst „alle Server“, dann die Sachgebiete, dann die Server nach Namen.
_ORDER = (
    " ORDER BY CASE p.scope WHEN 'all' THEN 0 WHEN 'team' THEN 1 ELSE 2 END,"
    " p.scope_team COLLATE NOCASE, s.name COLLATE NOCASE, p.id"
)


def _plan(r: sqlite3.Row) -> Plan:
    return Plan(
        id=r["id"],
        system_id=r["system_id"],
        server=r["server"],
        rhythm=r["rhythm"],
        start_time=time.fromisoformat(r["start_time"]),
        minutes=r["minutes"],
        valid_from=date.fromisoformat(r["valid_from"]),
        valid_until=(date.fromisoformat(r["valid_until"]) if r["valid_until"] else None),
        comment=r["comment"],
        created_by=r["created_by"],
        weekdays=tuple(int(d) for d in r["weekdays"].split(",") if d),
        nth=r["nth"],
        weekday=r["weekday"],
        offset_days=r["offset_days"],
        skips=frozenset(date.fromisoformat(d) for d in (r["skips"] or "").split(",") if d),
        scope=r["scope"],
        team=r["scope_team"],
    )


@dataclass(frozen=True)
class Tracked:
    day: date
    silence_id: str
    starts_at: datetime
    target: str = ""
    """Seit 4.6.0: wofür die Stummschaltung angelegt ist (``Scope.choice``); leer = davor."""


class PlanLimitError(ValueError):
    """Der Server (oder das Sachgebiet, oder „alle Server“) hat schon MAX_PLANS_PER_SERVER
    Wartungsfenster."""


def _limit_text(target: Scope) -> str:
    where = {SCOPE_ALL: "für alle Server", SCOPE_TEAM: f"je {TERM.one}"}.get(
        target.kind, "je Server"
    )
    return f"Höchstens {MAX_PLANS_PER_SERVER} Wartungsfenster {where}."


def _same_target(target: int | Scope) -> tuple[str, tuple[object, ...]]:
    """Bedingung für „Pläne mit demselben Geltungsbereich“ (Obergrenze)."""
    if isinstance(target, int):
        return "scope = 'server' AND system_id = ?", (target,)
    if target.kind == SCOPE_ALL:
        return "scope = 'all'", ()
    if target.kind == SCOPE_TEAM:
        return "scope = 'team' AND scope_team = ? COLLATE NOCASE", (target.team,)
    raise ValueError("Ein Plan für einen Server braucht dessen Nummer.")


class PlanRepository:
    def __init__(self, database: Database) -> None:
        self._db = database
        self.lock = keep(database.path, "monitoring.plans", threading.Lock)
        """Für :func:`schedule`: Der Abgleich und eine Seite planen sonst zugleich doppelt."""

    def list(self, system_id: int | None = None) -> list[Plan]:
        query = _SELECT + (" WHERE p.system_id = ?" if system_id is not None else "")
        args = (system_id,) if system_id is not None else ()
        with self._db.connect() as conn:
            rows = conn.execute(query + _ORDER, args).fetchall()
        return [_plan(r) for r in rows]

    def for_system(self, system_id: int, team: str) -> list[Plan]:
        """Seit 4.6.0: alle Pläne, die für diesen Server gelten: seine eigenen, die für alle
        Server und die seines Sachgebiets (``team``; leer = der Server hat keins)."""
        plans = self.list()
        return [
            p
            for p in plans
            if (p.system_id == system_id if p.scope == SCOPE_SERVER else p.target.covers("", team))
        ]

    def get(self, plan_id: int) -> Plan | None:
        with self._db.connect() as conn:
            row = conn.execute(_SELECT + " WHERE p.id = ?", (plan_id,)).fetchone()
        return _plan(row) if row else None

    def count(self, target: int | Scope) -> int:
        """Zahl der Pläne eines Servers (Nummer) oder eines Geltungsbereichs für mehrere."""
        where, args = _same_target(target)
        with self._db.connect() as conn:
            return conn.execute(
                f"SELECT COUNT(*) FROM maintenance_plans WHERE {where}",  # noqa: S608
                args,
            ).fetchone()[0]

    def _values(self, data: PlanInput) -> tuple:
        return (
            data.rhythm,
            ",".join(str(d) for d in data.weekdays),
            data.nth,
            data.weekday,
            data.offset_days,
            data.start_time.strftime("%H:%M"),
            data.minutes,
            data.valid_from.isoformat(),
            data.valid_until.isoformat() if data.valid_until else None,
            data.comment,
        )

    def add(self, target: int | Scope, data: PlanInput, *, created_by: str) -> int:
        """Legt einen Plan an: für einen Server (seine Nummer) oder, seit 4.6.0, für alle Server
        oder ein Sachgebiet (``Scope``). PlanLimitError ab MAX_PLANS_PER_SERVER Plänen mit
        demselben Geltungsbereich.

        Die Obergrenze wird in derselben Schreibtransaktion wie die Anlage gezählt;
        vorher konnten zwei gleichzeitige Anlagen sie gemeinsam überschreiten.
        """
        now = to_db_timestamp(utc_now())
        where, args = _same_target(target)
        if isinstance(target, int):
            system_id, scope, team = target, SCOPE_SERVER, ""
        else:
            system_id, scope, team = None, target.kind, target.team
        with self._db.transaction() as conn:
            existing = conn.execute(
                f"SELECT COUNT(*) FROM maintenance_plans WHERE {where}",  # noqa: S608
                args,
            ).fetchone()[0]
            if existing >= MAX_PLANS_PER_SERVER:
                raise PlanLimitError(
                    _limit_text(Scope(SCOPE_SERVER) if isinstance(target, int) else target)
                )
            cursor = conn.execute(
                "INSERT INTO maintenance_plans (rhythm, weekdays, nth, weekday, offset_days,"
                " start_time, minutes, valid_from, valid_until, comment, system_id, scope,"
                " scope_team, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*self._values(data), system_id, scope, team, created_by, now, now),
            )
            return int(cursor.lastrowid or 0)

    def update(self, plan_id: int, data: PlanInput) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE maintenance_plans SET rhythm = ?, weekdays = ?, nth = ?, weekday = ?,"
                " offset_days = ?, start_time = ?, minutes = ?, valid_from = ?, valid_until = ?,"
                " comment = ?, updated_at = ? WHERE id = ?",
                (*self._values(data), to_db_timestamp(utc_now()), plan_id),
            )

    def delete(self, plan_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM maintenance_plans WHERE id = ?", (plan_id,))

    def skip(self, plan_id: int, day: date, *, skipped: bool) -> None:
        with self._db.transaction() as conn:
            if skipped:
                conn.execute(
                    "INSERT INTO maintenance_plan_skips (plan_id, day) VALUES (?, ?)"
                    " ON CONFLICT DO NOTHING",
                    (plan_id, day.isoformat()),
                )
            else:
                conn.execute(
                    "DELETE FROM maintenance_plan_skips WHERE plan_id = ? AND day = ?",
                    (plan_id, day.isoformat()),
                )

    # -- angelegte Stummschaltungen --

    def tracked(self, plan_id: int) -> list[Tracked]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT day, silence_id, starts_at, target FROM maintenance_plan_silences"
                " WHERE plan_id = ? ORDER BY day",
                (plan_id,),
            ).fetchall()
        return [
            Tracked(
                date.fromisoformat(r["day"]),
                r["silence_id"],
                from_db_timestamp(r["starts_at"]),
                r["target"],
            )
            for r in rows
        ]

    def record(
        self, plan_id: int, day: date, silence_id: str, starts_at: datetime, target: str = ""
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO maintenance_plan_silences (plan_id, day, silence_id, starts_at,"
                " target) VALUES (?, ?, ?, ?, ?) ON CONFLICT (plan_id, day) DO UPDATE SET"
                " silence_id = excluded.silence_id, starts_at = excluded.starts_at,"
                " target = excluded.target",
                (plan_id, day.isoformat(), silence_id, to_db_timestamp(starts_at), target),
            )

    def forget(self, plan_id: int, day: date) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM maintenance_plan_silences WHERE plan_id = ? AND day = ?",
                (plan_id, day.isoformat()),
            )

    def prune(self, before: date) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM maintenance_plan_silences WHERE day < ?", (before.isoformat(),)
            )
            conn.execute("DELETE FROM maintenance_plan_skips WHERE day < ?", (before.isoformat(),))


def _lift(client: AlertmanagerClient, silence_id: str) -> bool:
    """Eine Stummschaltung aufheben; True, wenn sie danach nicht mehr wirkt (auch, weil sie schon
    abgelaufen oder dem Alertmanager unbekannt ist). ``BundleError``, wenn er nicht antwortet."""
    try:
        client.expire_silence(silence_id)
    except BundleError as exc:
        if not exc.status:
            raise
        return client.silence_ended(silence_id)
    return True


def withdraw(
    repository: PlanRepository,
    client: AlertmanagerClient,
    plan_id: int,
    *,
    now: datetime | None = None,
    day: date | None = None,
) -> int:
    """Künftige Stummschaltungen eines Plans aufheben (alle oder die eines Tages); laufende
    bleiben, außer ein einzelner Tag wird ausgesetzt. Zahl der aufgehobenen.

    Vergessen wird eine Zuordnung nur, wenn die Stummschaltung nicht mehr wirkt. Antwortet der
    Alertmanager nicht, holt :func:`schedule` das beim nächsten Abgleich nach."""
    moment = now or utc_now()
    done = 0
    for item in repository.tracked(plan_id):
        if day is not None and item.day != day:
            continue
        if day is None and item.starts_at <= moment:
            continue
        try:
            lifted = _lift(client, item.silence_id)
        except BundleError as exc:
            logger.warning("Wartungsfenster %d: Aufheben wird nachgeholt: %s", plan_id, exc)
            break
        if lifted:
            repository.forget(plan_id, item.day)
            done += 1
    return done


def _settle(
    repository: PlanRepository,
    client: AlertmanagerClient,
    plan: Plan,
    item: Tracked,
    silence: Silence | None,
    zone: tzinfo,
    moment: datetime,
) -> bool:
    """Eine angelegte Stummschaltung mit dem Plan abgleichen; False, wenn sie vergessen ist (der
    Termin wird dann neu angelegt, falls es ihn noch gibt).

    Was jemand von Hand aufgehoben hat, bleibt aufgehoben, solange der Termin gleich bleibt."""
    wanted = next((plan.window(d, zone) for d in plan.occurrences(item.day, item.day)), None)
    renamed = bool(item.target) and item.target != plan.target.choice
    active = silence is not None and silence.state == "active"
    pending = silence is not None and silence.state == "pending"
    ends_at = silence.ends_at if silence is not None and (active or pending) else None
    if item.starts_at > moment:
        if (
            wanted is not None
            and not renamed
            and abs(item.starts_at - wanted[0]) < SAME_TIME
            and (ends_at is None or abs(ends_at - wanted[1]) < SAME_TIME)
        ):
            return True
    else:
        # Vorbei, von Hand aufgehoben oder noch für den früheren Namen: bleibt, wie es ist.
        if not active or renamed:
            return True
        if wanted is not None and wanted[0] <= moment < wanted[1]:
            if ends_at is not None and abs(ends_at - wanted[1]) >= SAME_TIME:
                changed = client.update_end(item.silence_id, wanted[1])
                if changed and changed != item.silence_id:
                    repository.record(plan.id, item.day, changed, item.starts_at, item.target)
            return True
    if not _lift(client, item.silence_id):
        logger.warning("Wartungsfenster %d: Stummschaltung nicht aufgehoben", plan.id)
        return True
    if wanted is not None and wanted[1] <= moment:
        return True  # Der Termin ist mit den neuen Zeiten schon vorbei; er bleibt zugeordnet.
    repository.forget(plan.id, item.day)
    return False


def _lift_orphans(
    repository: PlanRepository, client: AlertmanagerClient, silences: Sequence[Silence]
) -> None:
    """Geplante Stummschaltungen aufheben, deren Wartungsfenster es nicht mehr gibt: gelöscht,
    während der Alertmanager nicht antwortete, oder mit dem Server gelöscht."""
    known = {item.silence_id for plan in repository.list() for item in repository.tracked(plan.id)}
    for silence in silences:
        if (
            silence.state == "pending"
            and silence.scope is not None
            and silence.comment.startswith(COMMENT_PREFIX)
            and silence.id not in known
            and _lift(client, silence.id)
        ):
            logger.info("Stummschaltung ohne Wartungsfenster aufgehoben: %s", silence.id)


@teamscope.unrestricted()
def schedule(
    repository: PlanRepository,
    client: AlertmanagerClient,
    zone: tzinfo,
    *,
    now: datetime | None = None,
) -> int:
    """Stummschaltungen mit den Plänen abgleichen und für die Termine der nächsten
    :data:`LOOKAHEAD` anlegen; Zahl der neuen.

    Ein Termin, der schon läuft (etwa nach dem Anlegen des Plans), beginnt jetzt. Scheitert der
    Alertmanager, bricht der Lauf ab und der nächste Abgleich versucht es wieder."""
    moment = now or utc_now()
    horizon = moment + LOOKAHEAD
    created = 0
    first = moment.astimezone(zone).date() - timedelta(days=1)
    last = horizon.astimezone(zone).date()
    with repository.lock:
        silences = client.silences()
        by_id = {s.id: s for s in silences}
        for plan in repository.list():
            target = plan.target
            matchers, regex = target.matchers()
            known = {
                item.day
                for item in repository.tracked(plan.id)
                if _settle(repository, client, plan, item, by_id.get(item.silence_id), zone, moment)
            }
            for day in plan.occurrences(first, last):
                if day in known:
                    continue
                start, end = plan.window(day, zone)
                if end <= moment or start > horizon:
                    continue
                begin = max(start, moment)
                silence_id = client.create_silence(
                    matchers,
                    hours=(end - begin).total_seconds() / 3600,
                    created_by=plan.created_by,
                    comment=plan.silence_comment,
                    starts_at=begin,
                    regex=regex,
                )
                repository.record(plan.id, day, silence_id, begin, target.choice)
                created += 1
        _lift_orphans(repository, client, silences)
        repository.prune(first - timedelta(days=KEEP_DAYS))
    return created
