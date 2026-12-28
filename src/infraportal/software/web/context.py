"""Software: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from fastapi import Request

from ...config import Settings
from ...followups import Followups
from ...repository import Session
from ...systems.models import SystemRecord
from ...systems.repositories import SystemRepository
from ...ui.kit import Render
from ..certdeploy import CertificateRollout
from ..clientscan import ClientScan
from ..deploy import Installer
from ..patchdeploy import PatchInstaller
from ..repository import Product, SoftwareRepository
from ..required import ServerFacts
from ..scanner import Scanner


class Note(Protocol):
    """Eintrag im Änderungsprotokoll und im Log: Aktion, Ziel und Ausgang."""

    def __call__(
        self, request: Request, session: Session, action: str, target: str, outcome: str = ...
    ) -> None: ...


@dataclass(frozen=True)
class SoftwareContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    settings: Settings
    repository: SoftwareRepository
    scanner: Scanner
    render: Render
    note: Note
    load: Callable[[int], Product]
    local_datetime: Callable[[datetime], str]
    installer: Installer
    """Installation auf einem Server (seit 2.2.0)."""
    install_targets: Callable[[], list[SystemRecord]]
    """Server, auf denen installiert werden kann: Windows mit einer Meldung."""
    environments: Callable[[], dict[int, str]]
    """Umgebung je System, wie am Server eingetragen (Installationsfenster, seit 3.45.0)."""
    patch_installer: PatchInstaller
    """Installation eines bereitgestellten Updates über den SCCM-Client (seit 3.59.0)."""
    systems: SystemRepository
    """Bereitgestellte Updates je Server (seit 3.59.0)."""
    client_scan: ClientScan
    """Den SCCM-Client eines Servers neu abfragen lassen (seit 3.62.0)."""
    certificate_rollout: CertificateRollout
    """Zertifikat importieren und IIS-Bindungen umstellen (seit 3.62.0)."""
    followups: Followups | None = None
    """Verweise vor dem Löschen zeigen, danach Aufgaben anlegen (seit 3.65.0)."""
    server_facts: Callable[[], dict[int, ServerFacts]] = dict
    """Sachgebiet und Produkte je System für das Soll (seit 3.69.0)."""
