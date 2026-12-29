"""Gemeinsame Abhängigkeiten der Router (in create_app erzeugt)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import tzinfo

from fastapi import Request
from fastapi.responses import Response

from ...audit import Pending
from ...db import Database
from ...followups import Followups
from ...repository import Session
from ...ui.kit import recorded
from .. import forms
from ..accounts import InventorySource
from ..config import LicenseSettings
from ..evaluate import Evaluation
from ..repository import LicenseRepository
from ..sync import LicenseSync

Render = Callable[..., Response]
Note = Callable[[Request, Session, str, str, str], None]
# Derselbe Logger wie für ``note`` in app.py, damit die Zeile gleich bleibt.
logger = logging.getLogger("infraportal.licenses.web")


@dataclass(frozen=True, slots=True)
class WebContext:
    """Einstellungen, Datenzugriff und Hilfsfunktionen, die alle Router teilen."""

    config: LicenseSettings
    zone: tzinfo
    database: Database
    repository: LicenseRepository
    sync: LicenseSync
    current: Callable[[], Evaluation]
    """Bewertung aller Lizenzen, Zugänge und Pools für heute."""
    render: Render
    note: Note
    """Fachlicher Eintrag im Änderungsprotokoll: (request, session, Aktion, Ziel, Ergebnis)."""
    team_choices: Callable[[], Sequence[str]]
    """Vorschläge für das Sachgebiet (gemeinsame Vorschlagsliste, seit 3.44.0)."""
    tenant_choices: Callable[[], Sequence[str]]
    """Vorschläge für den Mandanten einer Lizenz (seit 3.46.0)."""
    followups: Followups | None = None
    """Verweise vor dem Löschen zeigen, danach Aufgaben anlegen (seit 3.65.0)."""
    inventory: InventorySource | None = None
    """Dienste und Aufgaben mit ihren Konten; None ohne „Server / Systeme“."""

    @property
    def defaults(self) -> tuple[int, int]:
        """Vorwarnzeit und kritische Zeit in Tagen, wenn ein Eintrag keine eigene hat."""
        return (self.config.warn_days, self.config.critical_days)

    def team_filter(self, team: str) -> str:
        """Sachgebiet aus der Adresse: nur ein Wert, der vorkommt (Liste oder ein Eintrag)."""
        value = team.strip()[:200]
        return value if value in self.team_options() else ""

    def team_options(self) -> list[str]:
        used = {view.item.team for view in self.current().licenses if view.item.team}
        used |= {view.item.team for view in self.current().credentials if view.item.team}
        used |= {pool.team for pool in self.repository.pools() if pool.team}
        listed = list(self.team_choices())
        return listed + sorted(used - set(listed), key=str.casefold)

    @contextmanager
    def recorded(
        self, request: Request, session: Session, action: str, target: str
    ) -> Iterator[Pending]:
        """Seit 3.71.0: ``ui.kit.recorded`` mit dem Ergebnis „ok“ wie
        ``note``; der Eintrag steht in der Transaktion der Aktion im Block. Die Logzeile, die
        sonst ``note`` schreibt, kommt danach hier."""

        def ok(request: Request, session: Session, action: str, target: str) -> None:
            self.note(request, session, action, target, "ok")

        with recorded(ok, request, session, action, target) as entry:
            yield entry
        if entry.written:
            logger.info("%s: %s von %s (%s)", action, entry.target, session.user.username, "ok")

    def system_choices(self) -> list[str]:
        return [ref.name for ref in self.repository.systems()]

    def resolve_systems(self, raw: str, errors: dict[str, str]) -> tuple[int, ...]:
        ids, unknown = self.repository.system_ids(forms.names(raw))
        if unknown:
            errors["systems"] = (
                "nicht im Inventar: " + ", ".join(unknown[:5]) + (" …" if len(unknown) > 5 else "")
            )
        return ids
