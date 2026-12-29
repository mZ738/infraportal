"""AD-Sollvorlagen (seit 3.69.0, docs/ad-vergleich.md).

Eine Vorlage nennt die Gruppen, die ein Benutzer für eine Aufgabe haben soll. Der AD-Vergleich
gleicht einen Benutzer dagegen ab; fehlende Gruppen gehen als **ein** Ticket nach Azure DevOps. Das
Portal schreibt nicht ins AD.
Wer im AD die Gruppen tatsächlich setzt, entscheidet der Ablauf hinter dem Ticket.

- Eine Gruppe zählt als vorhanden, wenn der Benutzer direkt oder über eine andere Gruppe Mitglied
  ist; verglichen wird der Name ohne Groß- und Kleinschreibung.
- Jede Anlage steht in ``ad_target_requests`` mit Ticketnummer, damit die Seite zeigt, was schon
  beantragt ist.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path

from ..db import Database, from_db_timestamp, to_db_timestamp
from ..env import env_str
from ..integrations.azuredevops.client import WorkItemDraft
from ..integrations.azuredevops.config import load_parent_id, load_project
from ..integrations.azuredevops.target import TicketTarget, due_in
from ..integrations.azuredevops.template import TicketTemplate, parse_template, read_template_file
from ..integrations.ldap.directory import AdGroup, UserGroups

DEFAULT_TEMPLATE = Path(__file__).with_name("ad-soll-ticket.txt")
HEAD_PLACEHOLDERS = frozenset(
    {"konto", "name", "domaene", "vorlage", "anzahl", "beantragt_von", "link"}
)
ROW_PLACEHOLDERS = frozenset({"gruppe"})
MAX_NAME = 100
MAX_DESCRIPTION = 500
MAX_GROUPS = 100
MAX_GROUP_NAME = 256
MAX_COMBINED = 10
"""So viele Vorlagen lassen sich zugleich wählen; ihre Gruppen zählen zusammen."""
MAX_COMBINED_NAME = 120
DUE_DAYS = 14
STATE_DIRECT, STATE_INHERITED, STATE_MISSING = "direkt", "geerbt", "fehlt"


class TargetError(ValueError):
    """Eingabe einer Vorlage ungültig; der Text nennt den Grund."""


@dataclass(frozen=True)
class TargetTicketSettings(TicketTarget):
    """Ohne Projekt gibt es keine Tickets für fehlende Gruppen."""


def default_text() -> str:
    return read_template_file(DEFAULT_TEMPLATE)


def load_target_template(text: str | None = None) -> TicketTemplate:
    """Prüft die Vorlage; ohne Text die mitgelieferte."""
    source = default_text() if text is None else text
    return parse_template(source, HEAD_PLACEHOLDERS, ROW_PLACEHOLDERS)


def load_target_tickets(env: dict[str, str]) -> TargetTicketSettings:
    template_text = env_str(env, "ADCOMPARE_TICKETS_TEMPLATE")
    if template_text is not None:
        load_target_template(template_text)
    return TargetTicketSettings(
        project=load_project(env, "ADCOMPARE_TICKETS_PROJECT"),
        assigned_to=env_str(env, "ADCOMPARE_TICKETS_ASSIGNED_TO"),
        parent_id=load_parent_id(env, "ADCOMPARE_TICKETS_PARENT_ID"),
        template_text=template_text,
    )


@dataclass(frozen=True)
class Target:
    id: int
    name: str
    description: str
    groups: tuple[str, ...]
    updated_at: datetime


@dataclass(frozen=True)
class TargetRequest:
    id: int
    template_name: str
    account: str
    domain: str
    groups: tuple[str, ...]
    work_item_id: int | None
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class TargetRow:
    group: str
    state: str
    via: str = ""


@dataclass(frozen=True)
class TargetCheck:
    """Abgleich eines Benutzers mit einer Vorlage."""

    target: Target
    rows: tuple[TargetRow, ...]
    extra: tuple[AdGroup, ...] = ()
    """Gruppen des Benutzers, die nicht in der Vorlage stehen, direkte zuerst."""

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(row.group for row in self.rows if row.state == STATE_MISSING)


def parse_groups(raw: str) -> tuple[str, ...]:
    """Eine Gruppe je Zeile; Leerzeilen und Dopplungen (ohne Groß-/Kleinschreibung) fallen weg."""
    found: list[str] = []
    seen: set[str] = set()
    for line in raw.replace("\r\n", "\n").split("\n"):
        name = line.strip()
        if not name:
            continue
        if len(name) > MAX_GROUP_NAME:
            raise TargetError(f"Ein Gruppenname darf höchstens {MAX_GROUP_NAME} Zeichen haben.")
        if name.casefold() not in seen:
            seen.add(name.casefold())
            found.append(name)
    if not found:
        raise TargetError("Bitte mindestens eine Gruppe eintragen, eine je Zeile.")
    if len(found) > MAX_GROUPS:
        raise TargetError(f"Höchstens {MAX_GROUPS} Gruppen je Vorlage.")
    return tuple(found)


def combine(targets: Sequence[Target]) -> Target:
    """Mehrere Vorlagen als eine: Ihre Gruppen zählen zusammen, jede einmal. Nummer und
    Zeitpunkt sind die der ersten, der Name nennt alle oder, wird er zu lang, ihre Zahl."""
    first, *others = targets
    if not others:
        return first
    groups: dict[str, str] = {}
    for target in targets:
        for name in target.groups:
            groups.setdefault(name.casefold(), name)
    title = " + ".join(target.name for target in targets)
    if len(title) > MAX_COMBINED_NAME:
        title = f"{first.name} + {len(others)} weitere"
    return Target(first.id, title, "", tuple(groups.values()), first.updated_at)


def check(target: Target, found: UserGroups) -> TargetCheck:
    """Je Gruppe der Vorlage: direkt, geerbt (mit der Gruppe, über die) oder fehlt. Dazu die
    Gruppen des Benutzers, die nicht in der Vorlage stehen."""
    have: dict[str, AdGroup] = {}
    for group in found.groups:
        key = group.name.casefold()
        if key not in have or (have[key].indirect and not group.indirect):
            have[key] = group
    rows = []
    for name in target.groups:
        group = have.get(name.casefold())
        if group is None:
            rows.append(TargetRow(name, STATE_MISSING))
        elif group.indirect:
            rows.append(TargetRow(name, STATE_INHERITED, group.via))
        else:
            rows.append(TargetRow(name, STATE_DIRECT))
    wanted = {name.casefold() for name in target.groups}
    extra = sorted(
        (group for key, group in have.items() if key not in wanted),
        key=lambda group: (group.indirect, group.name.casefold()),
    )
    return TargetCheck(target, tuple(rows), tuple(extra))


def build_draft(
    settings: TargetTicketSettings,
    result: TargetCheck,
    found: UserGroups,
    *,
    actor: str,
    link: str,
    now: datetime,
    zone: tzinfo,
) -> WorkItemDraft:
    """``zone``: Zeitzone des Portals; in ihr zählt die Frist ab heute (bis 4.11.0 in UTC)."""
    missing = result.missing
    title, description = load_target_template(settings.template_text).render(
        {
            "konto": found.user.sam,
            "name": found.user.display_name or found.user.sam,
            "domaene": found.domain,
            "vorlage": result.target.name,
            "anzahl": str(len(missing)),
            "beantragt_von": actor,
            "link": link,
        },
        [{"gruppe": name} for name in missing],
    )
    return settings.draft(title, description, due_in(DUE_DAYS, now, zone))


class TargetStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @staticmethod
    def _target(row) -> Target:
        return Target(
            row["id"],
            row["name"],
            row["description"],
            tuple(line for line in row["groups"].split("\n") if line),
            from_db_timestamp(row["updated_at"]),
        )

    def all(self) -> list[Target]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ad_target_templates ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [self._target(row) for row in rows]

    def get(self, target_id: int) -> Target | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM ad_target_templates WHERE id = ?", (target_id,)
            ).fetchone()
        return None if row is None else self._target(row)

    def _validate(self, name: str, description: str) -> tuple[str, str]:
        name, description = " ".join(name.split()), description.strip()
        if not name:
            raise TargetError("Bitte einen Namen eingeben.")
        if len(name) > MAX_NAME:
            raise TargetError(f"Der Name darf höchstens {MAX_NAME} Zeichen haben.")
        if len(description) > MAX_DESCRIPTION:
            raise TargetError(f"Die Beschreibung darf höchstens {MAX_DESCRIPTION} Zeichen haben.")
        return name, description

    def save(
        self,
        target_id: int | None,
        name: str,
        description: str,
        groups: Sequence[str],
        *,
        now: datetime,
    ) -> int:
        name, description = self._validate(name, description)
        stamp = to_db_timestamp(now)
        text = "\n".join(groups)
        with self._db.transaction() as conn:
            other = conn.execute(
                "SELECT id FROM ad_target_templates WHERE name = ? AND id IS NOT ?",
                (name, target_id),
            ).fetchone()
            if other is not None:
                raise TargetError("Eine Vorlage mit diesem Namen gibt es schon.")
            if target_id is None:
                cursor = conn.execute(
                    "INSERT INTO ad_target_templates"
                    " (name, description, groups, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (name, description, text, stamp, stamp),
                )
                return int(cursor.lastrowid or 0)
            conn.execute(
                "UPDATE ad_target_templates SET name = ?, description = ?, groups = ?,"
                " updated_at = ? WHERE id = ?",
                (name, description, text, stamp, target_id),
            )
            return target_id

    def delete(self, target_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM ad_target_templates WHERE id = ?", (target_id,))

    def record(
        self,
        result: TargetCheck,
        found: UserGroups,
        work_item_id: int | None,
        actor: str,
        now: datetime,
    ) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO ad_target_requests (template_id, template_name, account, domain,"
                " groups, work_item_id, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    result.target.id,
                    result.target.name,
                    found.user.sam,
                    found.domain,
                    "\n".join(result.missing),
                    work_item_id,
                    actor,
                    to_db_timestamp(now),
                ),
            )
            return int(cursor.lastrowid or 0)

    def requests_for(self, account: str, domain: str, limit: int = 10) -> list[TargetRequest]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ad_target_requests WHERE account = ? COLLATE NOCASE"
                " AND domain = ? ORDER BY id DESC LIMIT ?",
                (account, domain, limit),
            ).fetchall()
        return [
            TargetRequest(
                row["id"],
                row["template_name"],
                row["account"],
                row["domain"],
                tuple(line for line in row["groups"].split("\n") if line),
                row["work_item_id"],
                row["created_by"],
                from_db_timestamp(row["created_at"]),
            )
            for row in rows
        ]


def requested(requests: Iterable[TargetRequest]) -> set[str]:
    """Gruppen, die für dieses Konto schon in einem Ticket stehen, gleich über welche Vorlage
    (ohne Groß-/Kleinschreibung)."""
    return {group.casefold() for request in requests for group in request.groups}
