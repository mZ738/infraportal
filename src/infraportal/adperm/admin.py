"""Verwaltung der AD-Berechtigungen (Mandanten, Applikationen, AD-Gruppen, AD-Prüfung).

Seit 1.12.0 unter Verwaltung → AD-Berechtigungen im Portal, wie die Einstellungen der übrigen
Anwendungen; die Anwendung selbst zeigt nur noch Auftrag und Aufträge.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..integrations.ldap.directory import DirectoryError
from ..suggestions import SuggestionStore
from ..team_term import TERM
from ..teams import check_team
from .orders import OrderService
from .repository import AdRepository, ConfigEditError, DeleteImpact

logger = logging.getLogger(__name__)

_OPEN = re.compile(r"[ta][0-9]{1,9}|all")


def open_item(value: str | None) -> str:
    """Aufgeklappter Eintrag der Liste: t<id> (Mandant), a<id> (Applikation), all; sonst leer."""
    value = (value or "").strip()
    return value if _OPEN.fullmatch(value) else ""


KINDS = frozenset(
    {"tenant", "tenant-number", "application", "application-team", "group", "delete", "check"}
)


@dataclass
class ActionResult:
    message: str | None = None
    """Kennung der Erfolgsmeldung für die Weiterleitung (saved, deleted)."""
    error: ConfigEditError | None = None
    """Für die Anzeige; trägt bei "Mandant anlegen" das Feld (Fehler am Feld)."""
    check: tuple[str, bool, str] | None = None
    target: str = ""
    """Was geändert wurde, für das Änderungsprotokoll."""
    open: str = ""
    """Danach aufgeklappter Eintrag der Liste (t<id>, a<id>), seit 1.25.0."""
    extra: dict[str, object] = field(default_factory=dict)


def _int(value: str | None) -> int | None:
    return int(value) if value and value.isascii() and value.isdigit() and len(value) < 10 else None


class AdAdmin:
    def __init__(
        self,
        repository: AdRepository,
        service: OrderService,
        suggestion_store: SuggestionStore | None,
    ) -> None:
        self.repository = repository
        self.service = service
        self._suggestions = suggestion_store

    def tenant_suggestions(self) -> list[str]:
        """Die gemeinsame Vorschlagsliste Mandant (gepflegte zuerst, dann verwendete)."""
        if self._suggestions is None:
            return []
        return self._suggestions.for_forms().get("tenants", [])

    def team_suggestions(self) -> list[str]:
        """Die gemeinsame Vorschlagsliste Sachgebiet (seit 3.45.0)."""
        if self._suggestions is None:
            return []
        return self._suggestions.for_forms().get("team", [])

    def _remember_tenant(self, name: str) -> None:
        """Ein neuer Mandant steht auch in der Vorschlagsliste, die alle Anwendungen nutzen."""
        if self._suggestions is None:
            return
        try:
            self._suggestions.add("tenants", [name])
        except ValueError as exc:
            logger.warning("Vorschlagsliste Mandant nicht ergänzt: %s", exc)

    def impact(self, what: str, item: str | None) -> DeleteImpact | None:
        """Für die Bestätigungsseite; None bei unbekanntem Eintrag."""
        if what not in {"tenant", "application", "group"}:
            return None
        return self.repository.impact(what, _int(item))

    def run(self, kind: str, values: dict[str, str]) -> ActionResult:
        try:
            return self._run(kind, values)
        except ConfigEditError as exc:
            # Der Eintrag, an dem der Fehler passierte, bleibt aufgeklappt (Formularfeld "open").
            return ActionResult(error=exc, open=open_item(values.get("open")))

    def _run(self, kind: str, values: dict[str, str]) -> ActionResult:
        repository = self.repository
        if kind == "tenant":
            name = " ".join(values.get("name", "").split())
            try:
                new = repository.add_tenant(
                    name, values.get("domain", ""), values.get("number", "")
                )
            except ConfigEditError as exc:
                # Felder heißen auf der Seite tenant-name usw. (eigene ids, neben den
                # Einstellungen, deren ids die Schlüssel sind).
                field = next(iter(exc.errors), "")
                raise ConfigEditError(str(exc), f"tenant-{field}" if field else "") from exc
            self._remember_tenant(name)
            return ActionResult(message="saved", target=f"Mandant {name}", open=f"t{new}")
        if kind == "tenant-number":
            tenant, _, _ = repository.find(_int(values.get("tenant")))
            if tenant is None:
                raise ConfigEditError("Den Eintrag gibt es nicht mehr.")
            number = repository.set_tenant_number(tenant.id, values.get("number", ""))
            return ActionResult(
                message="saved",
                target=f"Mandant {tenant.name}: Mandant-Nr {tenant.number} → {number}",
                open=f"t{tenant.id}",
            )
        if kind == "application":
            parent = _int(values.get("tenant"))
            if parent is None:
                raise ConfigEditError("Mandant fehlt.")
            team = _team(values, f"team-t{parent}")
            new = repository.add_application(parent, values.get("name", ""), team)
            return ActionResult(
                message="saved",
                target=f"Applikation {values.get('name', '')} ({team})",
                open=f"a{new}",
            )
        if kind == "application-team":
            item = _int(values.get("application"))
            if item is None:
                raise ConfigEditError("Applikation fehlt.")
            team = _team(values, f"team-a{item}")
            if not repository.set_application_team(item, team):
                raise ConfigEditError("Den Eintrag gibt es nicht mehr.")
            return ActionResult(
                message="saved", target=f"Applikation #{item}: {TERM.one} {team}", open=f"a{item}"
            )
        if kind == "group":
            parent = _int(values.get("application"))
            if parent is None:
                raise ConfigEditError("Applikation fehlt.")
            repository.add_group(parent, values.get("name", ""))
            return ActionResult(
                message="saved", target=f"AD-Gruppe {values.get('name', '')}", open=f"a{parent}"
            )
        if kind == "delete":
            item = _int(values.get("id"))
            what = values.get("what", "")
            if item is None or what not in {"tenant", "application", "group"}:
                raise ConfigEditError("Unbekannter Eintrag.")
            impact = repository.impact(what, item)
            if impact is None:
                raise ConfigEditError("Den Eintrag gibt es nicht mehr.")
            # Seit 1.24.0 nur mit Bestätigung: Seite (Mandant, Applikation) oder Checkbox (Gruppe).
            if values.get("confirm") != "1":
                raise ConfigEditError(f"{impact.label}: Bitte das Löschen bestätigen.")
            if not repository.delete(what, item):
                raise ConfigEditError("Den Eintrag gibt es nicht mehr.")
            return ActionResult(
                message="deleted", target=impact.label, open=open_item(values.get("open"))
            )
        if kind == "check":
            tenant, _, _ = repository.find(_int(values.get("tenant")))
            if tenant is None:
                raise ConfigEditError("Mandant fehlt.")
            try:
                self.service.directory.check(tenant.domain)
            except DirectoryError as exc:
                return ActionResult(
                    check=(tenant.name, False, str(exc)), target=tenant.name, open=f"t{tenant.id}"
                )
            return ActionResult(
                check=(tenant.name, True, ""), target=tenant.name, open=f"t{tenant.id}"
            )
        raise ConfigEditError("Unbekannte Aktion.")


def _team(values: dict[str, str], field: str) -> str:
    """Sachgebiet einer Applikation (seit 3.45.0 Pflicht); ``field`` ist die id auf der Seite."""
    try:
        return check_team(values.get("team", ""))
    except ValueError as exc:
        raise ConfigEditError(str(exc), field) from exc
