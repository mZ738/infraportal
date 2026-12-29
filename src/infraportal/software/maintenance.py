"""Wartung während einer Installation: was der Auftrag dem Monitoring sagt.

Die Anwendungen kennen einander nicht; ``web/install_maintenance.py`` erfüllt dieses Protokoll.
Beide Aufrufe werfen nie, eine Installation hängt nicht am Monitoring.
"""

from __future__ import annotations

from typing import Protocol


class Maintenance(Protocol):
    def begin(self, job_id: int, server: str, what: str, actor: str) -> None:
        """Kurz vor dem Start auf dem Server. Das Ende sieht der Takt am Zustand des Auftrags."""
        ...

    def restarting(self, job_id: int) -> None:
        """Der Server startet neu; aufrufen, bevor der Auftrag als beendet gilt."""
        ...
