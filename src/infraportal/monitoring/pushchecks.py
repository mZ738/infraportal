"""Monitoring: Push-Prüfungen (seit 3.42.0).

Ein Skript meldet per API den Stand einer eigenen Prüfung (``ok``, ``warning`` oder ``critical``
mit kurzem Text), etwa ob ein geplanter Lauf erfolgreich war. Das Portal merkt sich je Name den
letzten Stand und meldet zweierlei: den Stand selbst (warning/critical) und das Ausbleiben der
Meldung („veraltet“). Veraltet ist eine Prüfung, wenn seit der letzten Meldung mehr als das
Anderthalbfache des erwarteten Abstands vergangen ist: ein verspäteter Lauf ist noch kein Alarm.
Den Abstand nennt das Skript je Prüfung, sonst gilt die Einstellung
``MONITORING_PUSH_INTERVAL_MINUTES``.

Sachgebiet (seit 3.45.0): Schickt das Skript ``team`` mit, gilt das bei jeder Meldung. Sonst
bekommt eine neue Prüfung es aus den Zuordnungsregeln ``MONITORING_PUSH_TEAM_RULES`` nach ihrem
Namen; danach ändert es nur ein Benutzer auf der Seite der Prüfung oder ein späteres ``team``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..integrations.prometheus.exposition import Family
from ..teams import MAX_TEAM_LENGTH, TeamRule, team_for
from .external import HeartbeatError, clean_collector

STATUS_OK, STATUS_WARNING, STATUS_CRITICAL = "ok", "warning", "critical"
STATUSES = (STATUS_OK, STATUS_WARNING, STATUS_CRITICAL)
STATE_STALE = "stale"
STATE_TITLES = {
    STATUS_OK: "in Ordnung",
    STATUS_WARNING: "Warnung",
    STATUS_CRITICAL: "kritisch",
    STATE_STALE: "veraltet",
}
MAX_NAME = 200
MAX_MESSAGE = 500
MAX_CHECKS = 500
MAX_INTERVAL_MINUTES = 525_600
MAX_BYTES = 1024 * 1024
STALE_FACTOR = 1.5
MAX_LABEL = 200


class PushCheckError(HeartbeatError):
    """Meldung passt nicht; der Text nennt das Feld."""


@dataclass(frozen=True)
class ReportedCheck:
    name: str
    status: str
    message: str = ""
    interval_minutes: int | None = None
    team: str = ""


@dataclass(frozen=True)
class PushCheck:
    id: int
    name: str
    collector: str
    status: str
    message: str
    interval_minutes: int | None
    reported_at: datetime
    status_since: datetime
    created_at: datetime
    team: str = ""

    def expected_minutes(self, default_minutes: int) -> int:
        return self.interval_minutes or default_minutes

    def stale_after(self, default_minutes: int) -> timedelta:
        return timedelta(minutes=self.expected_minutes(default_minutes) * STALE_FACTOR)

    def state(self, now: datetime, default_minutes: int) -> str:
        """Veraltet geht vor dem gemeldeten Stand: Der ist dann nicht mehr aktuell."""
        if now - self.reported_at > self.stale_after(default_minutes):
            return STATE_STALE
        return self.status


def _text(raw: object, field: str, limit: int, *, required: bool) -> str:
    if raw is None and not required:
        return ""
    if not isinstance(raw, str):
        raise PushCheckError(f"{field}: Text erwartet")
    text = " ".join(raw.split())
    if any(ord(char) < 32 for char in text):
        raise PushCheckError(f"{field}: keine Steuerzeichen")
    if required and not text:
        raise PushCheckError(f"{field}: darf nicht leer sein")
    if len(text) > limit:
        raise PushCheckError(f"{field}: höchstens {limit} Zeichen")
    return text


def parse_checks(payload: object) -> tuple[str, list[ReportedCheck]]:
    """(collector, Prüfungen) aus der Meldung; PushCheckError nennt das falsche Feld."""
    if not isinstance(payload, dict):
        raise PushCheckError("Objekt erwartet")
    try:
        collector = clean_collector(payload.get("collector"))
    except HeartbeatError as exc:
        raise PushCheckError(str(exc)) from None
    raw_checks = payload.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise PushCheckError("checks: Liste mit mindestens einer Prüfung")
    if len(raw_checks) > MAX_CHECKS:
        raise PushCheckError(f"checks: höchstens {MAX_CHECKS} Prüfungen")
    found: dict[str, ReportedCheck] = {}
    for index, raw in enumerate(raw_checks):
        where = f"checks[{index}]"
        if not isinstance(raw, dict):
            raise PushCheckError(f"{where}: Objekt erwartet")
        name = _text(raw.get("name"), f"{where}.name", MAX_NAME, required=True)
        status = raw.get("status")
        if status not in STATUSES:
            raise PushCheckError(f"{where}.status: ok, warning oder critical")
        message = _text(raw.get("message"), f"{where}.message", MAX_MESSAGE, required=False)
        interval = raw.get("interval_minutes")
        if interval is not None and (
            isinstance(interval, bool)
            or not isinstance(interval, int)
            or not 1 <= interval <= MAX_INTERVAL_MINUTES
        ):
            raise PushCheckError(
                f"{where}.interval_minutes: ganze Zahl von 1 bis {MAX_INTERVAL_MINUTES}"
            )
        team = _text(raw.get("team"), f"{where}.team", MAX_TEAM_LENGTH, required=False)
        if name.casefold() in found:
            raise PushCheckError(f"{where}.name: doppelt in dieser Meldung")
        found[name.casefold()] = ReportedCheck(name, status, message, interval, team)
    return collector, list(found.values())


def _check(row: sqlite3.Row) -> PushCheck:
    return PushCheck(
        id=row["id"],
        name=row["name"],
        collector=row["collector"],
        status=row["status"],
        message=row["message"],
        interval_minutes=row["interval_minutes"],
        reported_at=from_db_timestamp(row["reported_at"]),
        status_since=from_db_timestamp(row["status_since"]),
        created_at=from_db_timestamp(row["created_at"]),
        team=row["team"],
    )


class PushCheckRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def store(
        self,
        collector: str,
        checks: Sequence[ReportedCheck],
        now: datetime | None = None,
        team_rules: Sequence[TeamRule] = (),
    ) -> tuple[int, int]:
        """(neu angelegt, aktualisiert). Der Name ist der Schlüssel (Groß-/Kleinschreibung egal);
        ``status_since`` bleibt, solange der Stand gleich ist. Ein mitgeschicktes Sachgebiet
        gilt immer; die Regeln greifen nur beim Anlegen."""
        stamp = to_db_timestamp(now or utc_now())
        added = updated = 0
        with self._db.transaction() as conn:
            for check in checks:
                row = conn.execute(
                    "SELECT id, status FROM push_checks WHERE name = ?", (check.name,)
                ).fetchone()
                if row is None:
                    team = check.team or team_for(team_rules, check.name)
                    conn.execute(
                        "INSERT INTO push_checks (name, collector, status, message,"
                        " interval_minutes, reported_at, status_since, created_at, team)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            check.name,
                            collector,
                            check.status,
                            check.message,
                            check.interval_minutes,
                            stamp,
                            stamp,
                            stamp,
                            team,
                        ),
                    )
                    added += 1
                    continue
                conn.execute(
                    "UPDATE push_checks SET collector = ?, status = ?, message = ?,"
                    " interval_minutes = ?, reported_at = ?,"
                    " status_since = CASE WHEN status = ? THEN status_since ELSE ? END,"
                    " team = CASE WHEN ? = '' THEN team ELSE ? END"
                    " WHERE id = ?",
                    (
                        collector,
                        check.status,
                        check.message,
                        check.interval_minutes,
                        stamp,
                        check.status,
                        stamp,
                        check.team,
                        check.team,
                        row["id"],
                    ),
                )
                updated += 1
        return added, updated

    def all(self) -> list[PushCheck]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM push_checks ORDER BY name COLLATE NOCASE").fetchall()
        return [_check(row) for row in rows]

    def get(self, check_id: int) -> PushCheck | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM push_checks WHERE id = ?", (check_id,)).fetchone()
        return _check(row) if row else None

    def set_team(self, check_id: int, team: str) -> bool:
        with self._db.transaction() as conn:
            return (
                conn.execute(
                    "UPDATE push_checks SET team = ? WHERE id = ?", (team, check_id)
                ).rowcount
                > 0
            )

    def apply_team_rules(self, rules: Sequence[TeamRule]) -> int:
        """Regeln auf Prüfungen ohne Sachgebiet anwenden; Zahl der zugeordneten."""
        if not rules:
            return 0
        changed = 0
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT id, name FROM push_checks WHERE team = ''").fetchall()
            for row in rows:
                team = team_for(rules, row["name"])
                if team:
                    conn.execute("UPDATE push_checks SET team = ? WHERE id = ?", (team, row["id"]))
                    changed += 1
        return changed

    def delete(self, check_id: int) -> bool:
        with self._db.transaction() as conn:
            return conn.execute("DELETE FROM push_checks WHERE id = ?", (check_id,)).rowcount > 0


def push_families(checks: Sequence[PushCheck], now: datetime, default_minutes: int) -> list[Family]:
    """Reihen nur für Prüfungen mit Befund (Label-Vielfalt), dazu die Zahl je Stand."""
    problem = Family(
        "portal_push_check_problem",
        "Gemeldete Prüfung meldet warning oder critical (1); nur aktuelle, nicht veraltete."
        " message ist der gemeldete Text (gekürzt); ändert er sich, beginnt eine neue Reihe",
    )
    stale = Family(
        "portal_push_check_stale_minutes",
        "Minuten seit der letzten Meldung einer veralteten gemeldeten Prüfung",
    )
    counts = Family(
        "portal_push_checks", "Gemeldete Prüfungen je Stand (ok, warning, critical, stale)"
    )
    tally: dict[str, int] = dict.fromkeys((*STATUSES, STATE_STALE), 0)
    for check in checks:
        state = check.state(now, default_minutes)
        tally[state] += 1
        labels = {
            "id": check.id,
            "name": check.name,
            "collector": check.collector,
            "sachgebiet": check.team,
        }
        if state == STATE_STALE:
            minutes = int((now - check.reported_at).total_seconds() // 60)
            stale.add(minutes, expected=check.expected_minutes(default_minutes), **labels)
        elif state != STATUS_OK:
            problem.add(1, status=state, message=check.message[:MAX_LABEL], **labels)
    for state, count in tally.items():
        counts.add(count, state=state)
    return [problem, stale, counts]
