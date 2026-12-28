"""PowerShell-Remoting über WinRM (pypsrp): ein Aufruf und die Abbildung seiner Fehler.

Bis 3.70.x baute jede Stelle ihren ``pypsrp``-Client selbst (``systems/inventory.py``,
``systems/control.py``, ``software/deploy.py``).
"""

from __future__ import annotations

import socket
from typing import Any, Protocol

from ..remote import (
    REASON_ACCESS,
    REASON_AUTH,
    REASON_QUERY,
    REASON_TIMEOUT,
    REASON_TLS,
    REASON_UNREACHABLE,
    Outcome,
    remote_text,
)

ACCESS_WORDS = ("access is denied", "zugriff verweigert", "accessdenied", "unauthorized")


class Endpoint(Protocol):
    """Wie der WinRM-Dienst der Server erreicht wird (Teil der Einstellungen)."""

    @property
    def port(self) -> int: ...
    @property
    def https(self) -> bool: ...
    @property
    def verify_tls(self) -> bool: ...
    @property
    def auth(self) -> str: ...


def execute_ps(
    host: str,
    username: str,
    password: str,
    script: str,
    endpoint: Endpoint,
    *,
    connection_timeout: int,
    read_timeout: int,
    operation_timeout: int,
) -> tuple[str, Any, bool]:
    """Führt das Skript aus: (Ausgabe, Streams, ob es Fehler gab).

    Fehler der Bibliothek kommen unverändert; der Aufrufer bildet sie mit ``classify`` ab und
    gibt die Rohmeldung nie weiter (sie kann Teile der Anmeldung enthalten).
    """
    from pypsrp.client import Client

    client = Client(
        host,
        username=username,
        password=password,
        port=endpoint.port,
        ssl=endpoint.https,
        cert_validation=endpoint.verify_tls,
        auth=endpoint.auth,
        connection_timeout=connection_timeout,
        read_timeout=read_timeout,
        operation_timeout=operation_timeout,
    )
    return client.execute_ps(script)


def classify(exc: BaseException) -> Outcome:
    """Bildet einen Fehler der Abfrage auf einen Grund ab, ohne Rohmeldungen mit Zugangsdaten."""
    import requests
    from pypsrp.exceptions import AuthenticationError, WinRMTransportError, WSManFaultError

    name = type(exc).__name__
    if isinstance(exc, AuthenticationError):
        return Outcome(reason=REASON_AUTH, error="Anmeldung abgelehnt (Konto oder Passwort)")
    if isinstance(exc, WinRMTransportError):
        code = getattr(exc, "code", 0)
        if code == 401:
            return Outcome(reason=REASON_AUTH, error="HTTP 401: Anmeldung abgelehnt")
        if code == 403:
            return Outcome(reason=REASON_ACCESS, error="HTTP 403: Zugriff verweigert")
        return Outcome(reason=REASON_QUERY, error=f"HTTP {code} vom WinRM-Dienst")
    if isinstance(exc, WSManFaultError):
        text = remote_text(str(getattr(exc, "reason", "") or ""))
        if any(word in text.lower() for word in ACCESS_WORDS):
            return Outcome(reason=REASON_ACCESS, error=text or "Zugriff verweigert")
        return Outcome(reason=REASON_QUERY, error=text or "WS-Management-Fehler")
    if isinstance(exc, requests.exceptions.SSLError):
        return Outcome(reason=REASON_TLS, error="TLS-Zertifikat des Servers nicht vertrauenswürdig")
    if isinstance(exc, requests.exceptions.Timeout):
        return Outcome(reason=REASON_TIMEOUT, error="Keine Antwort in der Zeitgrenze")
    if isinstance(exc, requests.exceptions.ConnectionError):
        return Outcome(reason=REASON_UNREACHABLE, error="Keine Verbindung zum WinRM-Port")
    if isinstance(exc, TimeoutError | socket.timeout):
        return Outcome(reason=REASON_TIMEOUT, error="Keine Antwort in der Zeitgrenze")
    return Outcome(reason=REASON_QUERY, error=f"Fehler bei der Abfrage ({name})")
