"""Bestätigte Regeln und akzeptierte Befunde (docs/firewall.md).

**Bestätigen:** Jede Regel soll im eingestellten Abstand (``FIREWALL_REVIEW_MONTHS``, 0 = aus)
jemand bestätigen. Der Abstand läuft ab der letzten Bestätigung, ohne eine ab dem Anlegen; eine
Änderung an der Regel zählt nicht als Bestätigung. Fällige Regeln eines Servers ergeben zusammen
eine Aufgabe (:class:`RuleReviews`, ``tasks/expiry.py``), die sich nach dem Bestätigen erledigt.

**Akzeptieren:** Ein Befund aus ``rulecheck.py`` lässt sich mit Begründung hinnehmen. Das gilt nur
für die Regel, wie sie da war (``CheckedRule.signature``).
"""

from __future__ import annotations

import calendar
import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..env import env_int
from ..expirytasks import KIND_RULES, Candidate, Current
from .models import RuleMatch, RuleRecord
from .repository import Repository
from .rulecheck import CheckedRule

MAX_MONTHS = 60
MAX_REASON = 500
TASK_DAYS = 30
"""So viele Tage bleiben ab dem Anlegen der Aufgabe zum Bestätigen."""
MAX_LINES = 20


def load_review_months(source: Mapping[str, str]) -> int:
    return env_int(source, "FIREWALL_REVIEW_MONTHS", 0, 0, MAX_MONTHS)


def add_months(day: date, months: int) -> date:
    """Derselbe Tag ``months`` Monate später; gibt es ihn nicht, der letzte des Monats."""
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True)
class Confirmation:
    at: datetime
    by: str


@dataclass(frozen=True)
class Acceptance:
    signature: str
    reason: str
    at: datetime
    by: str


@dataclass(frozen=True)
class Review:
    """Stand der Bestätigung einer Regel."""

    confirmation: Confirmation | None
    due_on: date | None
    """Wann die nächste Bestätigung fällig ist; None = Funktion aus."""
    due: bool


class ReviewStore:
    def __init__(self, database: Database, months: int, zone: ZoneInfo) -> None:
        self._db = database
        self.months = months
        self._zone = zone

    # -- bestätigen --------------------------------------------------------------------------

    def today(self) -> date:
        return utc_now().astimezone(self._zone).date()

    def confirmations(self) -> dict[int, Confirmation]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM firewall_rule_confirmations").fetchall()
        return {
            row["rule_id"]: Confirmation(
                from_db_timestamp(row["confirmed_at"]), row["confirmed_by"]
            )
            for row in rows
        }

    def reviews(self, rules: Iterable[RuleRecord], today: date | None = None) -> dict[int, Review]:
        day = today or self.today()
        known = self.confirmations()
        found = {}
        for rule in rules:
            confirmation = known.get(rule.id)
            due_on = None
            if self.months:
                since = confirmation.at if confirmation else rule.created_at
                due_on = add_months(since.astimezone(self._zone).date(), self.months)
            found[rule.id] = Review(confirmation, due_on, due_on is not None and due_on <= day)
        return found

    def confirm(self, server_id: int, stamps: Mapping[int, str], username: str) -> int:
        """Bestätigt die Regeln, die noch so aussehen wie auf der Seite; liefert ihre Zahl."""
        now = to_db_timestamp(utc_now())
        done = 0
        with self._db.transaction() as conn:
            for rule_id, stamp in stamps.items():
                row = conn.execute(
                    "SELECT 1 FROM firewall_rules WHERE id = ? AND server_id = ?"
                    " AND updated_at = ?",
                    (rule_id, server_id, stamp),
                ).fetchone()
                if row is None:
                    continue
                conn.execute(
                    "DELETE FROM firewall_rule_confirmations WHERE rule_id = ?", (rule_id,)
                )
                conn.execute(
                    "INSERT INTO firewall_rule_confirmations"
                    " (rule_id, confirmed_at, confirmed_by) VALUES (?, ?, ?)",
                    (rule_id, now, username),
                )
                done += 1
        return done

    # -- akzeptieren -------------------------------------------------------------------------

    def acceptances(self) -> dict[int, Acceptance]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM firewall_rule_accepted").fetchall()
        return {
            row["rule_id"]: Acceptance(
                row["signature"],
                row["reason"],
                from_db_timestamp(row["accepted_at"]),
                row["accepted_by"],
            )
            for row in rows
        }

    def accept(self, item: CheckedRule, reason: str, username: str) -> None:
        rule_id = item.match.rule.id
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM firewall_rule_accepted WHERE rule_id = ?", (rule_id,))
            conn.execute(
                "INSERT INTO firewall_rule_accepted"
                " (rule_id, signature, reason, accepted_at, accepted_by) VALUES (?, ?, ?, ?, ?)",
                (rule_id, item.signature, reason, to_db_timestamp(utc_now()), username),
            )

    def withdraw(self, rule_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM firewall_rule_accepted WHERE rule_id = ?", (rule_id,)
            )
        return cursor.rowcount == 1


def split_accepted(
    checked: Iterable[CheckedRule], accepted: Mapping[int, Acceptance]
) -> tuple[list[CheckedRule], list[tuple[CheckedRule, Acceptance]]]:
    """(offen, akzeptiert); eine Annahme zu einer inzwischen geänderten Regel zählt nicht."""
    still_open: list[CheckedRule] = []
    taken: list[tuple[CheckedRule, Acceptance]] = []
    for item in checked:
        found = accepted.get(item.match.rule.id)
        if found is not None and found.signature == item.signature:
            taken.append((item, found))
        else:
            still_open.append(item)
    return still_open, taken


class RuleReviews:
    """Fällige Regeln als Quelle der automatischen Aufgaben (``expirytasks.Source``).

    Eine Aufgabe je Server, solange mindestens eine Regel fällig ist. Client-Netze gehören keinem
    Team und bekommen keine; ihre fälligen Regeln stehen nur auf der Seite „Regel-Check“."""

    kind = KIND_RULES

    def __init__(self, repository: Repository, store: ReviewStore) -> None:
        self._repository = repository
        self._store = store

    def _due(
        self, today: date, server_ids: Collection[int] | None = None
    ) -> dict[int, list[tuple[RuleMatch, date]]]:
        if not self._store.months:
            return {}
        matches = self._repository.rule_matches(server_ids)
        reviews = self._store.reviews((match.rule for match in matches), today)
        found: dict[int, list[tuple[RuleMatch, date]]] = {}
        for match in matches:
            review = reviews[match.rule.id]
            if review.due and review.due_on is not None and not match.server.is_client_net:
                found.setdefault(match.server.id, []).append((match, review.due_on))
        return found

    def candidates(self, today: date, lead_days: int) -> list[Candidate]:
        due = self._due(today)
        people = self._people(due)
        return [
            self._candidate(items, today, *people.get(server_id, ((), ())))
            for server_id, items in due.items()
        ]

    def _candidate(
        self,
        items: list[tuple[RuleMatch, date]],
        today: date,
        owner_ids: tuple[int, ...],
        deputy_ids: tuple[int, ...],
    ) -> Candidate:
        server = items[0][0].server
        count = f"{len(items)} Firewall-Regel{'n' if len(items) != 1 else ''}"
        lines = [
            f"- {match.rule.source(server.own_label)} → {match.rule.destination(server.own_label)},"
            f" {match.rule.protocol.title} {match.rule.ports}"
            for match, _ in items[:MAX_LINES]
        ]
        if len(items) > MAX_LINES:
            lines.append(f"- und {len(items) - MAX_LINES} weitere")
        return Candidate(
            kind=self.kind,
            object_id=server.id,
            ref=f"firewall/servers/{server.id}",
            title=f"{count} von {server.name} bestätigen",
            expires_on=min(day for _, day in items),
            due_on=today + timedelta(days=TASK_DAYS),
            team=server.team,
            summary=(
                f"hat {count}, die länger niemand bestätigt hat. Bitte auf der Seite des Servers"
                " unter „Regeln bestätigen“ ankreuzen, was noch gebraucht wird, und löschen, was"
                " nicht mehr gebraucht wird."
            ),
            lines=tuple(lines),
            owner_ids=owner_ids,
            owner_title="verantwortliche Person des Servers",
            deputy_ids=deputy_ids,
            deputy_title="Vertretung des Servers",
            occasion="Firewall-Regeln bestätigen",
            one_open=True,
        )

    def _people(
        self, server_ids: Collection[int]
    ) -> dict[int, tuple[tuple[int, ...], tuple[int, ...]]]:
        with self._repository.database.connect() as conn:
            rows = conn.execute(
                "SELECT s.id, o.owner_user_id, o.deputy_user_id FROM servers s"
                " JOIN system_owners o ON o.system_id = s.system_id"
                " WHERE s.id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(server_ids)),),
            ).fetchall()

        def one(value: int | None) -> tuple[int, ...]:
            return () if value is None else (value,)

        return {row["id"]: (one(row["owner_user_id"]), one(row["deputy_user_id"])) for row in rows}

    def current(self, object_ids: Sequence[int]) -> dict[int, Current]:
        if not object_ids:
            return {}
        due = self._due(self._store.today(), set(object_ids))
        with self._repository.database.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM servers WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(object_ids)),),
            ).fetchall()
        done = "bestätigt oder gelöscht" if self._store.months else "nicht mehr zu bestätigen"
        return {
            row["id"]: Current(None, "" if row["id"] in due else done, still_open=row["id"] in due)
            for row in rows
        }
