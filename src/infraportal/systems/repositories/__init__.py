"""Daten der Anwendung „Server / Systeme“: Systeme, ihre Adressen, Software und der Verlauf.

Seit 1.33.0 ist ``systems`` die Stammtabelle für alle Anwendungen: Ein System entsteht durch
eine Meldung oder dadurch, dass es im Firewall-Management angelegt wird (dann ohne Daten). Der
Name ist ein FQDN (hostnames.py); ältere Kurznamen bleiben, bis sie bereinigt sind.

Eine Meldung ersetzt den Bestand eines Systems vollständig. Was sich gegenüber dem bisherigen
Bestand geändert hat, steht danach im Verlauf (system_changes). Die erste Meldung eines Systems
erzeugt keinen Verlauf.

``SystemRepository`` setzt sich aus den Bereichen
dieses Pakets zusammen (``systems``, ``reports``, ``runtime``, ``patches``, ``assets``,
``changes``, seit 3.72.0 ``installed_runtimes``); vorher stand alles in ``repository.py``.
"""

from __future__ import annotations

from .assets import AssetsMixin
from .changes import ChangesMixin
from .installed_runtimes import InstalledRuntimesMixin
from .patches import PatchesMixin
from .reports import ReportsMixin
from .runtime import RuntimeMixin
from .systems import SystemsMixin


class SystemRepository(
    SystemsMixin,
    ReportsMixin,
    RuntimeMixin,
    PatchesMixin,
    AssetsMixin,
    ChangesMixin,
    InstalledRuntimesMixin,
):
    """Zugriff auf die Systeme; die Methoden stehen in den Bereichen."""
