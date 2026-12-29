"""Server / Systeme: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from fastapi import APIRouter
from fastapi.responses import Response

from ...bulkedit import BulkField, Change, Item, Row
from ...config import Settings
from ...followups import Followups, Gone
from ...saphosts import SapHost
from ...suggestions import SuggestionStore
from ...ui.kit import Note, ReadForm, Render
from ..autostart import AutoStarter
from ..checks import CheckService, WeaknessSource
from ..cleared import ClearedStore
from ..connections import ConnectionSources
from ..dependencies import DependencyReader
from ..health import HealthService
from ..inventory import InventoryService
from ..models import SystemRecord
from ..repositories import SystemRepository
from ..watch import WatchStore
from .common import ListView


class MonitorTarget(Protocol):
    @property
    def host(self) -> str: ...
    @property
    def address(self) -> str: ...


class MonitorView(Protocol):
    """Was Server und Firewall von einem Überwachungsziel der Zertifikate lesen (seit 3.71.0).

    Die Vorlagen bekommen das Objekt selbst; hier steht nur, woran der Code das Ziel einem
    Server zuordnet. So braucht keine der beiden Anwendungen den Typ aus ``certificates``.
    """

    @property
    def target(self) -> MonitorTarget: ...


class ServerRow(Protocol):
    @property
    def id(self) -> int: ...


class ServerBulk[S: ServerRow](Protocol):
    """Was die Sammelbearbeitung der Übersicht von den Stammdaten der Server braucht.

    Die Stammdaten liegen in den Tabellen des Firewall-Managements; die Oberfläche
    (``web/server_bridge.py``) übergibt das Objekt, auch wenn jene Anwendung ausgeschaltet ist.
    Den Server selbst reicht diese Anwendung nur weiter; sie liest von ihm die Nummer.
    """

    def fields(self, choices: Callable[[str], Sequence[str]]) -> tuple[BulkField, ...]: ...
    def server_ids_by_system(self) -> dict[int, int]: ...
    def list_servers(self) -> Sequence[S]: ...
    def item(self, change: Change, server: S, name: str) -> Item: ...
    def write(self, change: Change, rows: list[Row], servers: dict[int, S]) -> None: ...
    def check(self, change: Change) -> None: ...


class ServerForm(Protocol):
    """Baut den Router des Serverformulars (seit 3.71.0).

    Das Formular gehört dem Firewall-Management (``firewall/web/serverform.py``). Die
    Oberfläche (``web/server_bridge.py``) setzt die Repositories ein und übergibt die Fabrik,
    auch wenn jene Anwendung ausgeschaltet ist. Diese Anwendung nennt nur, wo das Formular
    hängt und wohin es führt: ``saved_url`` bekommt (Server, System, back, Meldung,
    DNS-Hinweis), ``cancel_url`` (Server oder None, System, back); vom Server liest sie nur
    die Nummer.
    """

    def __call__(
        self,
        *,
        settings: Settings,
        suggestion_store: SuggestionStore,
        render: Render,
        read_form: ReadForm,
        note: Note,
        prefix: str,
        saved_url: Callable[[int, int | None, str, str, str], str],
        cancel_url: Callable[[ServerRow | None, int | None, str], str],
        system_fields: bool,
    ) -> APIRouter: ...


@dataclass(frozen=True)
class MaturitySources:
    """Was der Reifegrad aus anderen Anwendungen braucht (``web/maturity_bridge.py``).

    Beide Rückrufe antworten für jeden Benutzer gleich, auch für einen auf Teams Eingeschränkten:
    Sie liefern Nummern und Mängel, nie den Namen eines Dokuments."""

    documented: Callable[[], Collection[int]] | None = None
    """Systeme, zu denen es ein Dokument gibt; None ohne die Anwendung Dokumentation."""
    weaknesses: WeaknessSource | None = None
    """Mängel schwacher Zertifikate nach Fingerabdruck."""


@dataclass(frozen=True)
class AkteSources:
    """Was die Reiter „Schwachstellen“ und „Firewall“ der Server-Akte lesen.

    Die Oberfläche (``web/akte_bridge.py``) setzt die Rückrufe; ``None`` heißt, die Anwendung
    läuft nicht. Die Vorlage liest die Felder der gelieferten Objekte, diese Anwendung kennt
    ihre Typen nicht. Wer auf Sachgebiete eingeschränkt ist, bekommt von jeder Abfrage nur,
    was er auch in der Anwendung selbst sieht (``teamscope``).
    """

    vulnerabilities: Callable[[int, int], tuple[Sequence[object], Sequence[object]]] | None = None
    """(System, Höchstzahl) → (offene Funde, dringendste zuerst; zugeordnete Rechner)."""
    firewall: Callable[[int], tuple[int, Sequence[object]] | None] | None = None
    """System → (Nummer des Servers im Firewall-Management, seine Regeln); None ohne Server."""
    firewall_referencing: Callable[[int], Sequence[tuple[object, int | None]]] | None = None
    """System → Regeln anderer Server, die diesen Server als Gegenstück nennen, je mit der
    Nummer des Systems jenes anderen Servers (None: kein System, oder der Benutzer sieht es
    nicht)."""
    connections: ConnectionSources = field(default_factory=ConnectionSources)
    """Server, Client-Netze und Regeln für die Verbindungen der Server; die Stammdaten auch,
    wenn das Firewall-Management nicht läuft."""
    maturity: MaturitySources = MaturitySources()


@dataclass(frozen=True)
class SystemsContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    repository: SystemRepository
    inventory: InventoryService
    render: Render
    note: Note
    load: Callable[[int], SystemRecord]
    local_datetime: Callable[[datetime], str]
    filtered: Callable[[str, str], ListView]
    health: HealthService
    """Patch-Stand und Speicherplatz-Prognose (seit 2.1.0)."""
    proposal: Callable[[SystemRecord, bool], str]
    names_page: Callable[..., Response]
    firewall_server_id: Callable[[str], int | None] | None
    certificate_count: Callable[[str], int] | None
    monitor_views: Callable[[], Sequence[MonitorView]] | None
    software_updates: Callable[[int], list] | None
    vulnerability_counts: Callable[[], dict[int, dict[int, int]]] | None = None
    """Offene Schwachstellen je System und Schweregrad (seit 3.5.0)."""
    licenses_for_system: Callable[[int], tuple[list, list]] | None = None
    """(Lizenzen, Zugänge) eines Systems aus der Anwendung Lizenzen und Zugänge (seit 3.41.0)."""
    reachability: Callable[[int], object] | None = None
    """Prüfungen, Zulieferer und Wartungsfenster eines Systems aus dem Monitoring (seit 3.9.0);
    die Vorlage liest die Felder von ``monitoring.reachability.Reachability``."""
    server_of: Callable[[int], object | None] | None = None
    """Angaben des Servers (Formular) zu einem System, ServerRecord oder None (seit 2.6.3)."""
    server_parts: Callable[[int], Sequence[Gone]] = lambda system_id: ()
    """Was mit dem System gelöscht wird: seine Stammdaten zuerst, dann ihre Firewall-Regeln."""
    checks: CheckService | None = None
    """Prüfungen je Server (seit 2.15.0)."""
    autostart: AutoStarter | None = None
    """Automatischer Start von Diensten (seit 3.51.0)."""
    watch: WatchStore | None = None
    """Was je Server nicht überwacht wird (seit 3.51.0)."""
    cleared: ClearedStore | None = None
    """Was je Server als geklärt markiert ist (seit 3.63.0)."""
    dependencies: DependencyReader | None = None
    """Gepflegte Abhängigkeiten zwischen Diensten als Baum (seit 3.62.0)."""
    followups: Followups | None = None
    """Verweise vor dem Löschen zeigen, danach Aufgaben anlegen (seit 3.65.0)."""
    akte: AkteSources = AkteSources()
    """Reiter anderer Anwendungen in der Server-Akte."""
    sap_links: Callable[[], list[SapHost]] | None = None
    """SAP-Datenbanken und ihre Server (``saphosts.links``); None ohne die Anwendung SAP."""
