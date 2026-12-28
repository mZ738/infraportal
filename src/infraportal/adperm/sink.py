"""Ablage der Aufträge als CSV: lokal oder auf einer Windows-Freigabe per SMB.

Ein UNC-Pfad (``\\\\server\\freigabe\\…``) wird per SMB 2/3 mit dem AD-Benutzer der Anwendung
(``AD_BIND_USER``/``AD_BIND_PASSWORD``) beschrieben, nicht mit dem Konto, unter dem das Portal
läuft. Unter Windows läuft das Portal als „LOKALER DIENST“ und hätte im Netz keine Rechte; im
Container gibt es gar keine Windows-Anmeldung. Signieren ist Pflicht, verschlüsselt wird, sobald
Server oder Freigabe es verlangen (smbprotocol). Jede Ablage baut eine eigene Verbindung auf und
schließt sie wieder: kein globaler Zustand, keine Altlasten nach einem Neustart des Servers.

Die Anmeldedaten gehen bei **jedem** Aufruf mit, nicht nur bei der ersten Sitzung: Ein DFS-Pfad
(``\\\\domäne\\namensraum\\…``) leitet auf einen anderen Dateiserver weiter, und für diese
Verbindung nähme smbclient sonst das Konto des Prozesses.
"""

from __future__ import annotations

import contextlib
import csv
import io
import logging
import threading
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path, PureWindowsPath

from ..integrations.ldap.settings import AdSettings
from ..integrations.smb import client as smb_client
from ..integrations.smb import errors as smb_errors

logger = logging.getLogger(__name__)

CSV_COLUMNS = ("UserName", "Mandant", "Mandant-Nr", "ADGroup", "Action", "StartUser")
_BOM = b"\xef\xbb\xbf"


class SinkError(Exception):
    """Die Datei ließ sich nicht schreiben; die Meldung ist für die Anzeige (ohne Details)."""


def is_unc(path: str) -> bool:
    return path.startswith(("\\\\", "//"))


def csv_target(template: str, now: datetime) -> str:
    """Aus ``…\\ADD.csv`` wird ``…\\ADD_JJJJMMTT_hhmmss.csv`` im selben Ordner."""
    base = PureWindowsPath(template) if is_unc(template) else Path(template)
    return str(base.with_name(f"{base.stem}_{now:%Y%m%d_%H%M%S}.csv"))


def render_csv(rows: Iterable[dict[str, str]], *, new_file: bool) -> bytes:
    """Wie Export-Csv unter PowerShell 5.1: BOM und Kopf nur in einer neuen Datei."""
    buffer = io.StringIO()
    writer: csv.DictWriter[str] = csv.DictWriter(
        buffer, fieldnames=CSV_COLUMNS, quoting=csv.QUOTE_ALL, lineterminator="\r\n"
    )
    if new_file:
        writer.writeheader()
    writer.writerows(rows)
    data = buffer.getvalue().encode("utf-8")
    return _BOM + data if new_file else data


class CsvSink:
    def __init__(self, settings: AdSettings) -> None:
        self._settings = settings
        # Eine Ablage nach der anderen: Zwei Aufträge in derselben Sekunde landen in derselben
        # Datei, und der Kopf darf nur einmal geschrieben werden.
        self._lock = threading.Lock()

    def append(self, target: str, rows: list[dict[str, str]]) -> None:
        with self._lock:
            if is_unc(target):
                self._append_smb(target, rows)
            else:
                self._append_local(Path(target), rows)

    @staticmethod
    def _append_local(path: Path, rows: list[dict[str, str]]) -> None:
        try:
            new_file = not path.exists()
            with path.open("ab") as handle:
                handle.write(render_csv(rows, new_file=new_file))
        except OSError as exc:
            logger.warning("CSV %s nicht geschrieben: %s", path, type(exc).__name__)
            raise SinkError(
                f"Die Datei {path} ließ sich nicht schreiben ({type(exc).__name__})."
            ) from exc

    def _append_smb(self, target: str, rows: list[dict[str, str]]) -> None:
        import smbclient  # spät: nur nötig, wenn eine Freigabe genutzt wird
        from smbclient import path as smb_path

        settings = self._settings
        if not settings.configured:
            raise SinkError("Für die Freigabe fehlt der AD-Benutzer (AD_BIND_USER).")
        server = PureWindowsPath(target.replace("/", "\\")).drive.lstrip("\\").split("\\")[0]
        cache: dict = {}
        # Bei jedem Aufruf, damit auch die Verbindung zum DFS-Ziel mit dem AD-Benutzer läuft.
        connection = {
            "username": settings.bind_user,
            "password": settings.bind_password,
            "require_signing": True,
            "connection_timeout": settings.timeout_seconds,
            "connection_cache": cache,
        }
        try:
            # Gesamtfrist: smbprotocol wartet beim Anmelden und Schreiben
            # sonst ohne Grenze auf den Server, und die Ablage hält dabei ihre Sperre.
            with smb_client.Deadline(smb_client.deadline_seconds(settings.timeout_seconds), cache):
                smbclient.register_session(server, **connection)
                new_file = not smb_path.exists(target, **connection)
                with smbclient.open_file(
                    target, mode="ab", share_access="r", **connection
                ) as handle:
                    handle.write(render_csv(rows, new_file=new_file))
        except Exception as exc:
            # Nie die Meldung selbst: Anmeldefehler können den Benutzernamen enthalten, und die
            # Bibliothek wiederholt Argumente. Typ, NT-Status und Server reichen zur Fehlersuche.
            reason = smb_errors.reason(exc)
            logger.warning("CSV auf %s nicht geschrieben: %s", server, reason)
            raise SinkError(
                f"Die Datei auf {server} ließ sich nicht schreiben ({reason})."
            ) from exc
        finally:
            # Aufräumen darf den eigentlichen Fehler nicht verdecken.
            with contextlib.suppress(Exception):
                smbclient.reset_connection_cache(connection_cache=cache)
