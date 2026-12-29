"""Formularvorlagen der Anwendung Tickets (docs/tickets.md, „Formularvorlagen“).

Eine Formularvorlage füllt das Formular „Ticket anlegen“: Titel, Beschreibung, Mandanten und
„fällig in N Tagen“. Personen trägt sie nicht, und sie gehört einem Team oder gilt für alle
(``team`` leer). Sie ist eine Kopiervorlage: Angelegte Tickets ändern sich nicht mit ihr.

Etwas anderes sind die Ticket-Vorlagen der Verwaltung (``web/ticket_templates.py``): Aus ihnen
entsteht der Text der Tickets, die Zertifikatsinventar, Firewall-Management und AD-Vergleich
anlegen.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from ..dates import parse_day
from ..db import Database, inserted_id, to_db_timestamp, utc_now
from ..integrations.azuredevops.client import MAX_TITLE_LENGTH
from ..team_term import TERM
from ..teams import check_team
from .form import MAX_DESCRIPTION, FormError, chosen_tenants

MAX_NAME = 100
MAX_DUE_DAYS = 3650
MAX_TEMPLATES = 200
"""So viele Vorlagen je Team, ebenso viele für alle."""
FIELDS = ("name", "team", "title", "description", "due_days")


class TemplateRefusedError(ValueError):
    """Name schon vergeben oder zu viele Vorlagen; die Meldung gehört an das Feld „Name“."""


@dataclass(frozen=True)
class TemplateInput:
    name: str
    team: str = ""
    title: str = ""
    description: str = ""
    tenants: tuple[str, ...] = ()
    due_days: int | None = None


@dataclass(frozen=True)
class FormTemplate(TemplateInput):
    id: int = 0


def _split(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _template(row: sqlite3.Row) -> FormTemplate:
    return FormTemplate(
        id=row["id"],
        name=row["name"],
        team=row["team"],
        title=row["title"],
        description=row["description"],
        tenants=_split(row["tenants"]),
        due_days=row["due_days"],
    )


class TemplateRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> list[FormTemplate]:
        """Alle sichtbaren Vorlagen: die für alle zuerst, dann je Team."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ticket_form_templates"
                " ORDER BY team COLLATE NOCASE, name COLLATE NOCASE"
            ).fetchall()
        return [_template(row) for row in rows]

    def get(self, template_id: int) -> FormTemplate | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM ticket_form_templates WHERE id = ?", (template_id,)
            ).fetchone()
        return _template(row) if row is not None else None

    def save(self, template_id: int | None, data: TemplateInput, *, actor: str) -> int:
        """Anlegen (``template_id`` None) oder ändern."""
        now = to_db_timestamp(utc_now())
        values = (
            data.team,
            data.name,
            data.title,
            data.description,
            ", ".join(data.tenants),
            data.due_days,
        )
        with self._db.transaction() as conn:
            same = conn.execute(
                "SELECT id FROM ticket_form_templates"
                " WHERE team = ? COLLATE NOCASE AND name = ? COLLATE NOCASE AND id IS NOT ?",
                (data.team, data.name, template_id),
            ).fetchone()
            if same is not None:
                where = f"Im {TERM.one} {data.team}" if data.team else "Für alle"
                raise TemplateRefusedError(f"{where} gibt es schon eine Vorlage „{data.name}“.")
            count = conn.execute(
                "SELECT COUNT(*) FROM ticket_form_templates"
                " WHERE team = ? COLLATE NOCASE AND id IS NOT ?",
                (data.team, template_id),
            ).fetchone()[0]
            if count >= MAX_TEMPLATES:
                raise TemplateRefusedError(f"Höchstens {MAX_TEMPLATES} Vorlagen je {TERM.one}.")
            if template_id is not None:
                conn.execute(
                    "UPDATE ticket_form_templates SET team = ?, name = ?, title = ?,"
                    " description = ?, tenants = ?, due_days = ?, updated_at = ? WHERE id = ?",
                    (*values, now, template_id),
                )
                return template_id
            return inserted_id(
                conn.execute(
                    "INSERT INTO ticket_form_templates (team, name, title, description, tenants,"
                    " due_days, created_by, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, actor, now, now),
                )
            )

    def delete(self, template_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM ticket_form_templates WHERE id = ?", (template_id,))


def grouped(
    templates: Iterable[FormTemplate], own_teams: Sequence[str]
) -> list[tuple[str, list[FormTemplate]]]:
    """Für die Auswahl im Formular: eigene Teams, dann die für alle, dann die übrigen Teams."""
    own = {team.casefold() for team in own_teams}
    groups: dict[str, tuple[str, list[FormTemplate]]] = {}
    for template in templates:
        groups.setdefault(template.team.casefold(), (template.team, []))[1].append(template)

    def rank(key: str) -> tuple[int, str]:
        return (1 if not key else 0 if key in own else 2, key)

    return [groups[key] for key in sorted(groups, key=rank)]


def read_template(
    values: dict[str, str], picked: list[str], tenant_names: list[str]
) -> TemplateInput:
    """Prüft das Formular einer Vorlage; ``FormError`` nennt das Feld."""
    name = " ".join(values["name"].split())
    if not name:
        raise FormError("Bitte einen Namen für die Vorlage angeben.", "name")
    if len(name) > MAX_NAME:
        raise FormError(f"Der Name hat höchstens {MAX_NAME} Zeichen.", "name")
    try:
        team = check_team(values["team"], required=False)
    except ValueError as exc:
        raise FormError(str(exc), "team") from None
    title = " ".join(values["title"].split())
    if len(title) > MAX_TITLE_LENGTH:
        raise FormError(f"Der Titel hat höchstens {MAX_TITLE_LENGTH} Zeichen.", "title")
    description = values["description"].replace("\r\n", "\n").replace(chr(0), "").strip()
    if len(description) > MAX_DESCRIPTION:
        raise FormError(f"Die Beschreibung hat höchstens {MAX_DESCRIPTION} Zeichen.", "description")
    raw = values["due_days"].strip()
    due_days = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 4 else None
    if raw and (due_days is None or due_days > MAX_DUE_DAYS):
        raise FormError(f"Bitte eine ganze Zahl von 0 bis {MAX_DUE_DAYS} angeben.", "due_days")
    tenants = tuple(chosen_tenants(tenant_names, picked))
    if not (title or description or tenants or due_days is not None):
        raise FormError("Die Vorlage ist leer: bitte mindestens ein Feld ausfüllen.", "title")
    return TemplateInput(name, team, title, description, tenants, due_days)


@dataclass(frozen=True)
class Filled:
    """Das Ticket-Formular, nachdem eine Vorlage die leeren Felder gefüllt hat."""

    values: dict[str, str]
    picked: list[str]
    message: str


def fill(
    template: FormTemplate,
    values: dict[str, str],
    picked: list[str],
    *,
    tenant_names: list[str],
    due_enabled: bool,
    today: date,
) -> Filled:
    """Füllt nur, was leer ist. Was schon im Formular steht, bleibt, und die Meldung nennt es."""
    result = dict(values)
    kept: list[str] = []

    def put(name: str, label: str, text: str) -> None:
        if not text or values[name].strip() == text:
            return
        if values[name].strip():
            kept.append(label)
        else:
            result[name] = text

    put("title", "Titel", template.title)
    put("description", "Beschreibung", template.description)
    known = {name.casefold(): name for name in tenant_names}
    tenants = [known[name.casefold()] for name in template.tenants if name.casefold() in known]
    if picked and tenants and set(picked) != set(tenants):
        kept.append("Mandant")
    if due_enabled and template.due_days is not None:
        due = today + timedelta(days=template.due_days)
        try:
            typed = parse_day(values["due"]) if values["due"].strip() else None
        except ValueError:
            typed = None
        if typed != due:
            put("due", "Fälligkeit", due.strftime("%d.%m.%Y"))
    message = f"Vorlage „{template.name}“ übernommen."
    if kept:
        message += f" Schon ausgefüllt und deshalb unverändert: {', '.join(kept)}."
    return Filled(result, picked or tenants, message)
