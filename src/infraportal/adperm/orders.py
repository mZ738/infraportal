"""Aufträge: Eingaben auflösen, gegen die Mitglieder abgleichen, als CSV ablegen.

Die CSV hat das Format, das das abnehmende Skript liest: UTF-8 mit BOM, alle Werte in
Anführungszeichen, CRLF, Spalten ``UserName, Mandant, Mandant-Nr, ADGroup, Action, StartUser``
(wie ``Export-Csv -NoTypeInformation -Encoding UTF8`` der Windows PowerShell 5.1). Der Name ist
der konfigurierte Dateiname mit Zeitstempel: ``<name>_JJJJMMTT_hhmmss.csv`` im selben Ordner.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from zoneinfo import ZoneInfo

from ..integrations.ldap.directory import AdUser, Directory, DirectoryError, Resolution
from ..integrations.ldap.settings import AdSettings
from .repository import AdRepository, Group, Tenant
from .sink import CsvSink, SinkError, csv_target

logger = logging.getLogger(__name__)

ACTIONS = ("ADD", "REMOVE")
MAX_LINES = 200
MEMBER_CACHE_SECONDS = 60


class OrderError(Exception):
    """Auftrag nicht ausführbar; die Meldung ist für die Anzeige.

    ``field`` nennt das Formularfeld, wenn der Fehler an einer Eingabe liegt (Fehler am Feld).
    """

    def __init__(self, message: str, field: str = "") -> None:
        super().__init__(message)
        self.errors = {field: message} if field else {}

    """Der Auftrag konnte nicht abgelegt werden; die Meldung ist für die Anzeige."""


@dataclass
class OrderResult:
    action: str
    resolutions: list[Resolution] = field(default_factory=list)
    changed: list[AdUser] = field(default_factory=list)
    unchanged: list[AdUser] = field(default_factory=list)
    nested: list[AdUser] = field(default_factory=list)
    """Entfernen: nur über eine verschachtelte Gruppe Mitglied, hier nicht entfernbar."""
    csv_file: str | None = None

    @property
    def problems(self) -> list[Resolution]:
        return [r for r in self.resolutions if r.status != "found"]


def input_lines(text: str) -> list[str]:
    """Ein Eintrag pro Zeile; Kommas gehören zur Eingabe (z. B. "Mustermann, Max")."""
    lines = [line.strip() for line in text.replace("\r", "\n").split("\n")]
    return [line for line in lines if line][:MAX_LINES]


def resolve_all(directory: Directory, lines: list[str], domain: str) -> list[Resolution]:
    return [directory.resolve(line, domain) for line in lines]


class OrderService:
    def __init__(
        self,
        directory: Directory,
        repository: AdRepository,
        settings: AdSettings,
        timezone: ZoneInfo,
    ) -> None:
        self.directory = directory
        self._repository = repository
        self._settings = settings
        self._timezone = timezone
        self.sink = CsvSink(settings)
        self._member_cache: dict[tuple[str, str], tuple[float, Mapping[str, str]]] = {}
        self._cache_lock = threading.Lock()

    def member_names(self, group: str, domain: str) -> Mapping[str, str]:
        """Kontonamen der Mitglieder (klein) → Weg über verschachtelte Gruppen (leer = direkt).

        Für die Anzeige kurz zwischengespeichert.

        Nur für die Prüfung beim Tippen: Beim Senden fragt submit() das AD immer frisch.
        """
        key = (domain.lower(), group.lower())
        now = time.monotonic()
        with self._cache_lock:
            cached = self._member_cache.get(key)
            if cached and now - cached[0] < MEMBER_CACHE_SECONDS:
                return cached[1]
        names = MappingProxyType(
            {m.sam.lower(): m.via for m in self.directory.members(group, domain)}
        )
        with self._cache_lock:
            if len(self._member_cache) > 200:
                self._member_cache.clear()
            self._member_cache[key] = (now, names)
        return names

    def submit(
        self,
        tenant: Tenant,
        group: Group,
        action: str,
        text: str,
        *,
        actor: str,
        start_user: str,
        now: datetime | None = None,
    ) -> OrderResult:
        if action not in ACTIONS:
            raise OrderError("Unbekannte Aktion.", "action")
        lines = input_lines(text)
        if not lines:
            raise OrderError("Keine Benutzer eingegeben.", "users")
        target = self._settings.csv_path(action)
        if target is None:
            raise OrderError(
                f"Ablage für {action} ist nicht eingerichtet "
                f"(AD_CSV_PATH_{'ADD' if action == 'ADD' else 'REMOVE'})."
            )
        try:
            members = {
                m.sam.lower(): m.via for m in self.directory.members(group.name, tenant.domain)
            }
            resolutions = resolve_all(self.directory, lines, tenant.domain)
        except DirectoryError as exc:
            raise OrderError(str(exc)) from exc
        result = OrderResult(action=action, resolutions=resolutions)
        seen: set[str] = set()
        for resolution in resolutions:
            user = resolution.user
            if resolution.status != "found" or user is None or user.sam.lower() in seen:
                continue
            seen.add(user.sam.lower())
            is_member = user.sam.lower() in members
            via = members.get(user.sam.lower(), "")
            if action == "REMOVE" and via:
                # Mitglied nur über eine Untergruppe: Ein Auftrag an dieser Gruppe wirkt nicht.
                result.nested.append(replace(user, via=via))
            elif (action == "ADD") != is_member:
                result.changed.append(user)
            else:
                result.unchanged.append(user)
        if not result.changed:
            return result
        moment = (now or datetime.now(self._timezone)).astimezone(self._timezone)
        path = csv_target(target, moment)
        rows = [
            {
                "UserName": user.sam,
                "Mandant": tenant.name,
                "Mandant-Nr": tenant.number,
                "ADGroup": group.name,
                "Action": action,
                "StartUser": start_user,
            }
            for user in result.changed
        ]
        try:
            self.sink.append(path, rows)
        except SinkError as exc:
            raise OrderError(str(exc)) from exc
        result.csv_file = path
        self._repository.record_orders(
            [
                {
                    "actor": actor,
                    "start_user": start_user,
                    "tenant": tenant.name,
                    "tenant_number": tenant.number,
                    "ad_group": group.name,
                    "action": action,
                    "username": user.sam,
                    "display_name": user.display_name,
                    "csv_file": path,
                    "domain": tenant.domain,
                }
                for user in result.changed
            ]
        )
        logger.info(
            "AD-Auftrag %s durch %s: %d Benutzer, Gruppe %s, Datei %s",
            action,
            actor,
            len(result.changed),
            group.name,
            path,
        )
        return result
