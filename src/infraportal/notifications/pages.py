"""Gemeinsame Teile der Seiten: wem Ziele und Abonnements gehören, Formulare lesen.

Dieselben Seiten gibt es dreimal: unter Mein Konto für sich selbst, in der Verwaltung für einen
Benutzer und in der Verwaltung für ein Ziel der Verwaltung (dann ohne eigene Ziele).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import Settings
from ..monitoring.receivers import SEVERITY_WARNING, Receiver, ReceiverInput
from .areas import AREAS, Area
from .store import MODE_NOW, Recipient, SubscriptionInput


@dataclass(frozen=True)
class Owner:
    """Wessen Ziele und Abonnements eine Seite zeigt."""

    base: str
    """Adresse der Übersicht, z. B. ``/account/notifications``."""
    title: str
    admin: bool
    """Seite der Verwaltung (Layout mit Seitenleiste)."""
    user_id: int | None = None
    username: str = ""
    recipient: Recipient | None = None
    monitor_receiver: Receiver | None = None

    @property
    def is_target(self) -> bool:
        return self.monitor_receiver is not None

    def areas(self, settings: Settings) -> list[Area]:
        """Bereiche, die dieser Besitzer abonnieren darf: Anwendung an und (bei Benutzern)
        mindestens „Nur-Lesen“ darin."""
        return [
            area
            for area in AREAS.values()
            if settings.is_enabled(area.app)
            and (self.recipient is None or self.recipient.can_see(area.app))
        ]


def receiver_input(fields: dict[str, str]) -> ReceiverInput:
    return ReceiverInput(
        name=fields.get("name", ""),
        kind=fields.get("kind", ""),
        address=fields.get("address", ""),
        url=fields.get("url", ""),
        token=fields.get("token", ""),
        min_severity=SEVERITY_WARNING,
        enabled=fields.get("enabled", "") == "1",
    )


def safe_receiver_values(fields: dict[str, str]) -> dict[str, str]:
    """Werte für das erneut gezeigte Formular: Secrets nie zurück in die Seite."""
    return {k: ("" if k in ("url", "token") else v) for k, v in fields.items()}


def subscription_input(fields: dict[str, str], objects: list[str]) -> SubscriptionInput:
    parsed: list[tuple[str, str]] = []
    for raw in objects:
        kind, sep, key = raw.partition(":")
        if sep and kind and key:
            parsed.append((kind, key))
    return SubscriptionInput(
        area=fields.get("area", ""),
        mode=fields.get("mode", "") or MODE_NOW,
        min_severity=fields.get("min_severity", "") or SEVERITY_WARNING,
        objects=tuple(parsed),
        tenants=fields.get("tenants", ""),
        team=fields.get("team", ""),
        enabled=fields.get("enabled", "") == "1",
    )


def path_id(raw: object) -> int | None:
    """Kennung aus der Adresse: nur ASCII-Ziffern, höchstens 9 Stellen, größer 0; sonst None
    (404)."""
    text = str(raw)
    if text.isascii() and text.isdigit() and 0 < len(text) < 10 and int(text) > 0:
        return int(text)
    return None


def safe_back(raw: str, fallback: str) -> str:
    """Rücksprung nur innerhalb des Portals: Pfad mit einem Schrägstrich vorn."""
    if (
        raw.startswith("/")
        and not raw.startswith("//")
        and "\\" not in raw
        and len(raw) <= 500
        and not any(ch.isspace() or ord(ch) < 32 for ch in raw)
    ):
        return raw
    return fallback
