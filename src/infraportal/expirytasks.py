"""Aufgaben aus Abläufen: was Aufgaben und die Quell-Anwendungen gemeinsam brauchen.

Läuft ein Zertifikat, eine Lizenz oder ein Zugang ab, legt das Portal eine Aufgabe an
(``tasks/expiry.py``). Die Anwendungen dürfen einander nicht importieren: Zertifikate und Lizenzen
liefern deshalb ihre Kandidaten in den Formen dieses Moduls (``certificates/expiry.py``,
``licenses/expiry.py``), und die Oberfläche setzt beides zusammen (``web/expiry_tasks.py``).
Das Modul gehört zu keiner Anwendung und importiert keine.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from .env import env_bool, env_int

KIND_CERTIFICATE = "certificate"
KIND_LICENSE = "license"
KIND_CREDENTIAL = "credential"
KIND_RULES = "rules"
"""Firewall-Regeln eines Servers, die jemand bestätigen soll (``firewall/reviews.py``)."""
KIND_TITLES = {
    KIND_CERTIFICATE: "Zertifikat",
    KIND_LICENSE: "Lizenz",
    KIND_CREDENTIAL: "Zugang",
    KIND_RULES: "Firewall-Regeln",
}
"""Arten, wie sie in ``task_expiry.kind`` stehen, mit ihrem Namen."""
KIND_PLURALS = {
    KIND_CERTIFICATE: "Zertifikate",
    KIND_LICENSE: "Lizenzen",
    KIND_CREDENTIAL: "Zugänge",
    KIND_RULES: "Firewall-Regeln",
}

DEFAULT_DAYS = 30
MAX_DAYS = 365


@dataclass(frozen=True)
class ExpiryRule:
    """Je Art: ob Aufgaben entstehen und wie viele Tage vor der Fälligkeit.

    Vorgabe aus: Nach einem Update entsteht nichts von selbst.
    """

    enabled: bool = False
    days: int = DEFAULT_DAYS


@dataclass(frozen=True)
class ExpiryTaskSettings:
    """Verwaltung → Aufgaben, Gruppe „Aufgaben aus Abläufen“."""

    certificates: ExpiryRule = field(default_factory=ExpiryRule)
    licenses: ExpiryRule = field(default_factory=ExpiryRule)
    credentials: ExpiryRule = field(default_factory=ExpiryRule)
    rules: ExpiryRule = field(default_factory=lambda: ExpiryRule(days=0))
    """An, sobald ein Abstand eingestellt ist (Verwaltung → Firewall-Management)."""

    def rule(self, kind: str) -> ExpiryRule:
        return {
            KIND_CERTIFICATE: self.certificates,
            KIND_LICENSE: self.licenses,
            KIND_CREDENTIAL: self.credentials,
            KIND_RULES: self.rules,
        }[kind]


def load_expiry_settings(source: Mapping[str, str]) -> ExpiryTaskSettings:
    def rule(name: str) -> ExpiryRule:
        return ExpiryRule(
            enabled=env_bool(source, f"TASKS_EXPIRY_{name}", False),
            days=env_int(source, f"TASKS_EXPIRY_{name}_DAYS", DEFAULT_DAYS, 1, MAX_DAYS),
        )

    return ExpiryTaskSettings(
        rule("CERTIFICATES"),
        rule("LICENSES"),
        rule("CREDENTIALS"),
        ExpiryRule(enabled=env_int(source, "FIREWALL_REVIEW_MONTHS", 0, 0, 60) > 0, days=0),
    )


@dataclass(frozen=True)
class Candidate:
    """Ein Objekt, für das jetzt eine Aufgabe fällig ist."""

    kind: str
    object_id: int
    ref: str
    """Verweis ohne ``#``, z. B. ``licenses/licenses/12`` (``tasklinks.TARGETS``)."""
    title: str
    """Titel der Aufgabe."""
    expires_on: date
    """Ablaufdatum des Objekts; mit Art und Nummer der Schlüssel „höchstens eine Aufgabe“."""
    due_on: date
    """Fälligkeit der Aufgabe: der Ablauftag oder der Kündigungstermin davor."""
    team: str
    """Sachgebiet des Objekts; ohne entsteht keine Aufgabe."""
    summary: str
    """Erster Satz der Beschreibung, hinter dem Verweis."""
    lines: tuple[str, ...] = ()
    """Weitere Angaben, je eine Zeile „Name: Wert“."""
    tenants: str = ""
    owner_ids: tuple[int, ...] = ()
    """Benutzer des Portals, die zuständig sind, in der Reihenfolge ihres Vorrangs."""
    owner_names: tuple[str, ...] = ()
    """Zuständige als freier Text (Lizenz „Zuständig“, Zugang „Besitzer“)."""
    owner_title: str = "Zuständig"
    """Wie das Feld der zuständigen Person am Objekt heißt (für den Verlauf)."""
    deputy_ids: tuple[int, ...] = ()
    """Vertretungen: Sie kommen erst dran, wenn keine zuständige Person wählbar ist."""
    deputy_title: str = ""
    """Wie die Vertretung am Objekt heißt; leer = es gibt keine."""
    occasion: str = ""
    """Anlass, wenn es kein Ablauf ist, z. B. „Firewall-Regeln bestätigen“."""
    one_open: bool = False
    """Keine weitere Aufgabe, solange zu diesem Objekt noch eine offen ist."""


@dataclass(frozen=True)
class Current:
    """Heutiger Stand eines Objekts, zu dem es eine Aufgabe gibt."""

    expires_on: date | None
    ended: str = ""
    """Grund, aus dem nichts mehr zu tun ist (ersetzt, archiviert); leer = weiter offen."""
    still_open: bool = False
    """Unabhängig vom Datum noch etwas zu tun; die Aufgabe bleibt offen."""


class Source(Protocol):
    """Eine Art von Objekten mit Ablauf; liefert die Quell-Anwendung."""

    kind: str

    def candidates(self, today: date, lead_days: int) -> list[Candidate]:
        """Objekte, deren Fälligkeit höchstens ``lead_days`` Tage entfernt und deren Ablauf
        noch nicht vorbei ist."""
        ...

    def current(self, object_ids: Sequence[int]) -> dict[int, Current]:
        """Stand der genannten Objekte; was fehlt, gibt es nicht mehr."""
        ...
