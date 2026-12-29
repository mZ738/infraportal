"""Zugang zum Active Directory: Konto, Bind-Methode, TLS, Zeitgrenze.

Bis 3.70.x in ``adperm/config.py``. Die Felder ``csv_*`` gehören fachlich zur Anwendung
AD-Berechtigungen; sie ziehen mit der Registry (plugin.py) dorthin zurück.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

BIND_METHODS = ("negotiate", "simple")


@dataclass(frozen=True)
class AdSettings:
    bind_user: str | None = None
    """AD-Benutzer für das Lesen: UPN (benutzer@domaene) oder DOMÄNE\\Benutzer."""
    bind_method: str = "negotiate"
    """negotiate (Kerberos, sonst NTLM, mit Channel Binding) oder simple (Simple Bind)."""
    bind_password: str | None = field(default=None, repr=False)
    ca_file: Path | None = None
    """Zertifikate der ausstellenden CA im PEM-Format; ohne Angabe gilt der Speicher des Systems."""
    tls_verify: bool = True
    timeout_seconds: int = 10
    csv_add_path: str | None = None
    """Vorlage für den Dateinamen; ein UNC-Pfad wird per SMB mit dem AD-Benutzer beschrieben."""
    csv_remove_path: str | None = None
    order_late_hours: int = 24
    """Ab wann ein Auftrag als nicht umgesetzt gilt; 0 = Aufträge nicht prüfen."""

    @property
    def configured(self) -> bool:
        return bool(self.bind_user and self.bind_password)

    def csv_path(self, action: str) -> str | None:
        return self.csv_add_path if action == "ADD" else self.csv_remove_path
