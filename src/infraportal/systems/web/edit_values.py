"""Server / Systeme: kleine Formulare so, wie sie den gespeicherten Stand zeigen.

Die Seite, die ein Formular zeigt, und die Route, die es speichert, vergleichen damit dieselbe
Darstellung (``infraportal.edits``).
"""

from __future__ import annotations

from ...edits import Field
from ..autostart import DEFAULT_WAIT_MINUTES, AutoStart
from ..load import Load
from ..owners import Owners

LIMIT_TITLES = {
    "cpu_warn": "CPU, Warnung",
    "cpu_critical": "CPU, kritisch",
    "memory_warn": "Arbeitsspeicher, Warnung",
    "memory_critical": "Arbeitsspeicher, kritisch",
}
LOAD_TITLES = {**LIMIT_TITLES, "off": "Auslastung nicht überwachen"}
OWNER_TITLES = {"owner": "Person", "deputy": "Vertretung", "note": "Weitere (Text)"}
AUTOSTART_TITLES: dict[str, Field | str] = {
    "attempts": Field("Versuche", {"0": "keiner"}),
    "wait": "Wartezeit",
    "mode": Field(
        "Abhängigkeiten beim Start",
        {"all": "alle müssen laufen", "any": "eine genügt", "none": "nicht abwarten"},
    ),
}


def _text(value: int | None) -> str:
    return "" if value is None else str(value)


def load_values(load: Load) -> dict[str, str]:
    limits = {name: _text(getattr(load, name)) for name in LIMIT_TITLES}
    return {**limits, "off": "1" if load.off else ""}


def owner_values(owners: Owners) -> dict[str, str]:
    return {
        "owner": _text(owners.owner_id),
        "deputy": _text(owners.deputy_id),
        "note": owners.note,
    }


def autostart_values(current: AutoStart | None) -> dict[str, str]:
    """Ohne Einstellung die Vorgabe: kein Versuch."""
    if current is None:
        return {"attempts": "0", "wait": str(DEFAULT_WAIT_MINUTES), "mode": "all"}
    mode = "none" if current.ignore_requirements else "any" if current.require_any else "all"
    return {"attempts": str(current.attempts), "wait": str(current.wait_minutes), "mode": mode}
