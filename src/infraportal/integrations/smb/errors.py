"""Gemeinsames für Zugriffe auf Windows-Freigaben (seit 1.42.0).

Bis 1.41 stand der Fehlertext wortgleich in den AD-Berechtigungen (Ablage der Aufträge) und in
Software (Einlesen der Installer).
"""

from __future__ import annotations

import errno


class DeadlineExceeded(TimeoutError):  # noqa: N818 - Name nach Bedeutung, wie TimeoutError
    """Ein SMB-Vorgang kam nicht innerhalb der Frist voran; die Verbindungen sind geschlossen."""

    def __init__(self, seconds: float) -> None:
        super().__init__(errno.ETIMEDOUT, f"Zeitüberschreitung nach {seconds:g} s")
        self.seconds = seconds


def qualified(username: str, server: str) -> str:
    """Benutzername mit Domänenteil für die Anmeldung an ``server`` (seit 3.54.1).

    Unter Windows meldet smbprotocol über SSPI an, und SSPI lehnt ein Konto ohne Domäne schon
    auf dem Client ab (``SEC_E_UNKNOWN_CREDENTIALS``, 0x8009030D), bevor der Server gefragt
    wird; unter Linux ging es. Ein Name ohne ``\\`` und ohne ``@`` ist ein lokales Konto des
    Zielservers, deshalb kommt dessen Name davor (``server\\benutzer``), wie bei ``net use``.
    Ein SMB-Server kann die Anmeldung ohne Domäne ablehnen und mit Servername oder
    Arbeitsgruppe davor annehmen.
    """
    name = username.strip()
    if not name or "\\" in name or "@" in name or not server:
        return name
    return f"{server}\\{name}"


def reason(exc: Exception) -> str:
    """Typ und, bei SMB, der Name des NT-Status (z. B. ``STATUS_ACCESS_DENIED``), sonst nichts;
    bei einer überschrittenen ``Deadline`` „Zeitüberschreitung nach … s“.

    Nie die Meldung selbst: Anmeldefehler können den Benutzernamen enthalten, und die Bibliothek
    wiederholt Argumente.
    """
    if isinstance(exc, DeadlineExceeded):
        return str(exc.strerror)
    status = getattr(exc, "ntstatus", None)
    if not isinstance(status, int):
        return type(exc).__name__
    from smbprotocol.header import NtStatus

    name = next(
        (
            key
            for key, value in vars(NtStatus).items()
            if key.startswith("STATUS_") and value == status
        ),
        f"0x{status:08X}",
    )
    return f"{type(exc).__name__}, {name}"
