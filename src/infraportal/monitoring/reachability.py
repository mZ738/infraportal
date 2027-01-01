"""Erreichbarkeit eines Servers für seine Seite in Server / Systeme.

Stellt zusammen, was die Seite eines Servers in den Abschnitten „Erreichbarkeit“ und
„Wartungsfenster“ zeigt: eingetragene Prüfungen, Abhängigkeit, Zulieferer und Wartungsfenster.
Die Oberfläche (``web/apps.py``) reicht :func:`for_system` an Server / Systeme weiter; diese
Anwendung importiert das Monitoring damit nicht selbst.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .. import edits
from ..config import Settings
from ..db import Database
from ..systems.repositories import SystemRepository
from .external import ExternalProbes
from .plans import Plan, PlanRepository
from .probes import KIND_TITLES, Check, ProbeRepository


def parent_values(parent_id: int | None) -> dict[str, str]:
    """Das Formular „Hängt ab von“ mit dem gespeicherten Stand."""
    return {"parent": str(parent_id or "")}


@dataclass(frozen=True)
class Reachability:
    """Was die Vorlage ``systems/templates/detail.html`` unter ``reachability`` liest."""

    enabled: bool
    """Der Blackbox Exporter ist eingerichtet: Das Portal prüft selbst."""
    checks: list[Check]
    parent_id: int | None
    """Server, von dem dieser abhängt."""
    parent_form: dict[str, str]
    """Die Abhängigkeit als Formular, mit dem Stand beim Öffnen (``edits``)."""
    collector: str
    """Seit 3.10.0: wer den Server prüft, wenn er auf „extern“ steht."""
    choices: list[tuple[int, str]]
    """Alle anderen Server (Nummer, Name) für die Wahl der Abhängigkeit."""
    winrm_port: int
    ssh_port: int
    kinds: dict[str, str]
    plans: list[tuple[Plan, list[tuple[datetime, datetime]]]]
    """Seit 3.66.0: Wartungsfenster (wiederkehrende Wartung) mit den nächsten Terminen. Seit
    4.6.0 auch die für alle Server und für das Sachgebiet des Servers (``plan.target``)."""

    @property
    def parent_hidden(self) -> bool:
        """Hängt ab von einem Server, den die Person nicht sieht."""
        return self.parent_id is not None and all(i != self.parent_id for i, _ in self.choices)


def for_system(database: Database, settings: Settings, system_id: int) -> Reachability:
    """Liest aus der Datenbank; der Aufrufer läuft im Threadpool, nicht im Event-Loop."""
    probes = ProbeRepository(database)
    parent_id = probes.parents().get(system_id)
    systems = SystemRepository(database)
    return Reachability(
        enabled=settings.monitoring.probes,
        checks=probes.for_system(system_id),
        parent_id=parent_id,
        parent_form=edits.marked(parent_values(parent_id)),
        collector=ExternalProbes(database).owners().get(system_id, ""),
        choices=[
            (other.id, other.name) for other in systems.list_systems() if other.id != system_id
        ],
        winrm_port=settings.inventory.port,
        ssh_port=settings.inventory.ssh_port,
        kinds=KIND_TITLES,
        plans=[
            (plan, plan.next_windows(settings.display_timezone))
            for plan in PlanRepository(database).for_system(
                system_id, systems.teams().get(system_id, "")
            )
        ],
    )
