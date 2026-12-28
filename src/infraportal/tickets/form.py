"""Prüfung der Eingaben im Formular der Anwendung Tickets (ausgelagert aus web.py, 3.58.0)."""

from __future__ import annotations

import html
from collections.abc import Callable

from ..integrations.azuredevops.client import MAX_TAG_LENGTH

MAX_DESCRIPTION = 20000
MAX_ASSIGNED = 200
MAX_TENANTS = 100
"""Azure DevOps nimmt höchstens 100 Tags je Arbeitselement."""
People = Callable[[], list[tuple[str, str]]]
"""(Anzeige, Konto in Azure DevOps) der Benutzer, die unter „Zugewiesen an“ wählbar sind:
alle nicht gesperrten mit Konto unter Verwaltung → Benutzer (seit 3.58.0)."""


class FormError(Exception):
    """Eingabe oder Anlage nicht möglich; ``field`` nennt das Formularfeld (Fehler am Feld)."""

    def __init__(self, message: str, field: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.field = field
        self.errors = {field: message} if field else {}


def chosen_tenants(names: list[str], picked: list[str], *, required: bool = False) -> list[str]:
    """Die gewählten Mandanten in der Schreibweise der Vorschlagsliste, als Tags der Aufgabe."""
    known = {name.casefold(): name for name in names}
    tags: list[str] = []
    for raw in picked:
        name = known.get(raw.casefold())
        if name is None:
            raise FormError("Unbekannter Mandant; bitte aus der Liste wählen.", "tenants")
        if ";" in name or "," in name or len(name) > MAX_TAG_LENGTH:
            raise FormError(
                f"Der Mandant „{name}“ taugt nicht als Tag (Komma, Semikolon oder zu lang).",
                "tenants",
            )
        if name not in tags:
            tags.append(name)
    if required and not tags:
        raise FormError("Bitte mindestens einen Mandanten wählen.", "tenants")
    if len(tags) > MAX_TENANTS:
        raise FormError(f"Höchstens {MAX_TENANTS} Mandanten je Aufgabe.", "tenants")
    return tags


def assignee(raw: str, people: list[tuple[str, str]]) -> str:
    """Konto für „Zugewiesen an“, leer = niemand. Gibt es wählbare Benutzer, nur eines von
    ihnen, in der eingetragenen Schreibweise (Groß- und Kleinschreibung egal); sonst der Text,
    wie eingegeben (bis 3.57 immer so)."""
    assigned = " ".join(raw.split())
    if len(assigned) > MAX_ASSIGNED:
        raise FormError(f"„Zugewiesen an“ hat höchstens {MAX_ASSIGNED} Zeichen.", "assigned_to")
    offered = {name.casefold(): name for _, name in people}
    if not assigned or not offered:
        return assigned
    if assigned.casefold() not in offered:
        raise FormError("Unbekannte Person; bitte aus der Liste wählen.", "assigned_to")
    return offered[assigned.casefold()]


def description_html(text: str) -> str:
    """Freitext als HTML: jede Zeile ein ``div``, nichts aus der Eingabe wird als HTML gelesen."""
    lines = [html.escape(line.rstrip()) for line in text.replace("\r\n", "\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return "".join(f"<div>{line or '<br>'}</div>" for line in lines)
