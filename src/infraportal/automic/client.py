"""Abruf aus der AE REST API von Broadcom Automic (seit 3.40.0).

Die REST-Schnittstelle liefert: ``GET /<Mandant>/executions`` mit ``Authorization: Bearer``, die
Felder einer
Ausführung, Blättern mit ``start_at_run_id`` = ``run_id`` des letzten Eintrags, Zeitformat
``2026-12-03T01:00:00Z``. Den Aufbau der Anfrage zum Starten siehe ``EXECUTE_BODY_EXTRA``.

Fehlermeldungen tragen nie Rohtext der Antwort oder den Token.
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from ..integrations.http import open_without_redirect
from .config import AutomicSettings

PAGE_SIZE = 500
MAX_PAGES = 400
"""Obergrenze je Abfrage (200.000 Läufe): Mehr deutet auf einen falschen Zeitraum."""
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

REPORT_PAGES = 50
"""Seiten eines Reports je Aufruf (seit 3.50.0). Die Größe einer Seite legt Automic fest."""
REPORT_MAX_CHARS = 400_000
"""Mehr zeigt das Portal von einem Report nicht; der Rest steht in der AWI."""

EXECUTE_OBJECT_FIELD = "object_name"
EXECUTE_BODY_EXTRA: dict[str, object] = {"execution_option": "execute"}
ACTION_CANCEL, ACTION_RESTART = "cancel", "restart"
"""Seit 3.67.0: ``POST /{client_id}/executions/{run_id}/status`` (``changeExecutionStatus``).
Aus der Referenz 24.4, Schema ``InChangeExecutionStatusBody``: ``action`` mit ``enum`` „restart“,
„cancel“, dazu ``cancel.recursive`` („Consider child tasks if set to true“); die Antwort
``OutChangeExecutionStatus`` trägt beim Neustart die ``run_id`` des neuen Laufs. Die Beispiele
derselben Seite schreiben ``CANCEL``/``RESTART`` groß; das Portal folgt dem Schema. An einer
Instanz nicht geprüft."""
"""Aufbau der Anfrage ``POST /<Mandant>/executions`` (``executeObject``).

Das Starten ist mit Automic 26.1 gelungen. Die Feldnamen sind nicht wörtlich aus der Referenz
gelesen: Die OpenAPI-Referenz 24.4 nennt die Operation, Anfrage
``InExecutionBody`` und Antwort ``OutRunId`` wörtlich, die Feldnamen stammten nur aus einer
Zusammenfassung („objectName“, „executionOption“); gewählt wurde die Schreibweise der gelieferten
Listenfelder (klein mit Unterstrich). Die Namen stehen weiter nur hier; weicht eine andere
Version ab, antwortet sie mit HTTP 400 (45113/45114), und der Start wird als gescheitert
gemeldet, ohne etwas auszuführen.
"""


class AutomicError(Exception):
    """Meldung ohne Rohtext der Antwort; ``auth`` heißt Anmeldung oder Rechte abgelehnt."""

    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth


Transport = Callable[[str, str, dict[str, str], bytes | None, float, bool], tuple[int, bytes]]
"""(Methode, Adresse, Kopfzeilen, Inhalt, Zeitgrenze, Zertifikat prüfen) → (Status, Antwort)."""


def _send(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
    verify: bool,
) -> tuple[int, bytes]:
    context = ssl.create_default_context()
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    request = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310
    try:
        with open_without_redirect(request, timeout=timeout, context=context) as answer:
            return answer.status, answer.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            return exc.code, b""
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise AutomicError(f"nicht erreichbar ({type(exc).__name__})") from None


def parse_time(value: object) -> datetime | None:
    """Zeitpunkte kommen als ``2026-12-03T01:00:00Z`` (UTC); leer oder unlesbar heißt „keiner“."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).replace(microsecond=0)


def format_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime(TIME_FORMAT)


def _rows(data: object, field: str) -> list[Any]:
    """Die Einträge einer Antwort zu Reports. Die Referenz 24.4 nennt eine nackte Liste. Seit
    3.61.0 gilt auch ein Objekt mit der Liste unter ``data`` (so liefert die API die Läufe) und
    ein einzelner Eintrag als Objekt: Nicht jede Instanz antwortet mit einer
    Liste. Bei allem anderen nennt die Meldung die Feldnamen, nie deren Inhalt."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            return data["data"]
        if field in data:
            return [data]
        names = [str(key)[:30] for key in data if isinstance(key, str)][:8]
        shown = ", ".join(sorted(names)) if names else "keine"
        raise AutomicError(
            f"Antwort hat nicht den erwarteten Aufbau (Liste erwartet, erhalten: Objekt mit den"
            f" Feldern {shown})"
        )
    raise AutomicError(
        f"Antwort hat nicht den erwarteten Aufbau (Liste erwartet, erhalten: {type(data).__name__})"
    )


def _int(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _text(value: object, limit: int) -> str:
    return "" if value is None else str(value).strip()[:limit]


@dataclass(frozen=True)
class RawRun:
    """Eine Ausführung, auf das gekürzt, was das Portal speichert."""

    run_id: int
    name: str
    type: str
    status: int
    status_text: str
    activation_time: datetime
    start_time: datetime | None
    end_time: datetime | None
    runtime: int
    estimated_runtime: int
    agent: str
    queue: str
    user: str
    start_type: str
    return_code: int
    parent: int


def parse_run(row: dict) -> RawRun:
    run_id = _int(row.get("run_id"))
    activation = parse_time(row.get("activation_time"))
    if run_id <= 0 or activation is None or not row.get("name"):
        raise AutomicError("Antwort mit einer Ausführung ohne run_id, name oder activation_time")
    return RawRun(
        run_id=run_id,
        name=_text(row.get("name"), 200),
        type=_text(row.get("type"), 20).upper(),
        status=_int(row.get("status")),
        status_text=_text(row.get("status_text"), 200),
        activation_time=activation,
        start_time=parse_time(row.get("start_time")),
        end_time=parse_time(row.get("end_time")),
        runtime=max(0, _int(row.get("runtime"))),
        estimated_runtime=max(0, _int(row.get("estimated_runtime"))),
        agent=_text(row.get("agent"), 200),
        queue=_text(row.get("queue"), 200),
        user=_text(row.get("user"), 200),
        start_type=_text(row.get("start_type"), 50),
        return_code=_int(row.get("return_code")),
        parent=_int(row.get("parent")),
    )


@dataclass(frozen=True)
class ReportInfo:
    """Ein Report eines Laufs, wie ``GET /executions/<run_id>/reports`` ihn nennt (seit 3.50.0)."""

    type: str
    stored: bool
    """In der Datenbank von Automic. Nur solche liefert die API; externe antworten mit 404."""


@dataclass(frozen=True)
class ReportText:
    text: str
    pages: tuple[int, ...]
    truncated: bool
    """Es gibt vermutlich mehr: Die Seitengrenze oder die Zeichengrenze ist erreicht."""


def report_type_ok(value: str) -> bool:
    """Kürzel eines Reports (REP, ACT, PLOG …): nur Buchstaben und Ziffern, höchstens 12."""
    return 0 < len(value) <= 12 and value.isascii() and value.isalnum()


def _clean(text: str) -> str:
    """Steuerzeichen außer Zeilenumbruch und Tabulator entfernen (Ausgabe fremder Programme)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(char for char in text if char in "\n\t" or ord(char) >= 32)


class AutomicClient:
    def __init__(self, settings: AutomicSettings, *, transport: Transport | None = None) -> None:
        self._settings = settings
        self.transport: Transport = transport or _send

    def _call(self, method: str, path: str, body: dict | None = None) -> object:
        settings = self._settings
        headers = {
            "Authorization": f"Bearer {settings.token}",
            "Accept": "application/json",
        }
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        status, raw = self.transport(
            method,
            f"{settings.url}/{settings.client}{path}",
            headers,
            data,
            float(settings.timeout_seconds),
            settings.verify_tls,
        )
        if status in (401, 403):
            raise AutomicError(
                f"Anmeldung abgelehnt (HTTP {status}): Token und Rechte des Automic-Benutzers"
                " prüfen",
                auth=True,
            )
        if status not in (200, 201):
            raise AutomicError(f"Automic antwortet mit HTTP {status}")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise AutomicError("Antwort ist kein JSON") from None

    def _page(self, query: dict[str, str]) -> tuple[list[dict], bool, int | None]:
        data = self._call("GET", f"/executions?{urlencode(query)}")
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise AutomicError("Antwort hat nicht den erwarteten Aufbau (data fehlt)")
        rows = data["data"]
        if not all(isinstance(row, dict) for row in rows):
            raise AutomicError("Antwort mit einer Zeile, die kein Objekt ist")
        total = data.get("total")
        return rows, bool(data.get("hasmore")), total if isinstance(total, int) else None

    def runs(self, option: str, since: datetime, until: datetime) -> Iterator[RawRun]:
        """Alle Ausführungen im Zeitraum, auch beendete; seitenweise, jede ``run_id`` einmal."""
        query = {
            "include_deactivated": "true",
            "time_frame_option": option,
            "time_frame_from": format_time(since),
            "time_frame_to": format_time(until),
            "max_results": str(PAGE_SIZE),
        }
        seen: set[int] = set()
        for _ in range(MAX_PAGES):
            rows, more, _total = self._page(query)
            new = 0
            last = 0
            for row in rows:
                run = parse_run(row)
                last = run.run_id
                if run.run_id not in seen:
                    seen.add(run.run_id)
                    new += 1
                    yield run
            if not more or new == 0:
                return
            query["start_at_run_id"] = str(last)
        raise AutomicError(f"mehr als {MAX_PAGES} Seiten: Zeitraum prüfen")

    def reports(self, run_id: int) -> list[ReportInfo]:
        """Seit 3.50.0: die Reports eines Laufs (``listReports`` der AE REST API)."""
        data = self._call("GET", f"/executions/{int(run_id)}/reports")
        found: list[ReportInfo] = []
        for row in _rows(data, "type"):
            kind = row.get("type") if isinstance(row, dict) else None
            if isinstance(kind, str) and report_type_ok(kind.strip()):
                found.append(ReportInfo(kind.strip().upper(), row.get("is_db") is not False))
        return found

    def report(self, run_id: int, report_type: str) -> ReportText:
        """Seit 3.50.0: Inhalt eines Reports (``listReportContent``), die ersten REPORT_PAGES
        Seiten. ``start_at=0``: Laut Referenz kommen die Seiten mit Nummer > start_at, und die
        Vorgabe 1 ließe die erste aus."""
        if not report_type_ok(report_type):
            raise AutomicError("Report-Typ ungültig")
        query = urlencode({"max_results": REPORT_PAGES, "start_at": 0})
        data = self._call("GET", f"/executions/{int(run_id)}/reports/{report_type}?{query}")
        pages: dict[int, str] = {}
        for row in _rows(data, "content"):
            if not isinstance(row, dict) or not isinstance(row.get("content"), str):
                continue
            number = _int(row.get("page"))
            pages.setdefault(number if number > 0 else len(pages) + 1, row["content"])
        numbers = sorted(pages)
        text = _clean("".join(pages[number] for number in numbers))
        truncated = len(numbers) >= REPORT_PAGES or len(text) > REPORT_MAX_CHARS
        return ReportText(text[:REPORT_MAX_CHARS], tuple(numbers), truncated)

    def check(self) -> int | None:
        """Probeabfrage („Verbindung prüfen“): Zahl der Läufe laut Automic, falls angegeben."""
        _rows, _more, total = self._page({"max_results": "1"})
        return total

    def change_status(self, run_id: int, action: str) -> int | None:
        """Seit 3.67.0: Lauf abbrechen (mit seinen Kindern) oder neu starten. Liefert beim
        Neustart die ``run_id`` des neuen Laufs, sofern Automic sie nennt."""
        if action == ACTION_CANCEL:
            body: dict[str, object] = {"action": ACTION_CANCEL, "cancel": {"recursive": True}}
        elif action == ACTION_RESTART:
            body = {"action": ACTION_RESTART}
        else:
            raise AutomicError("Aktion unbekannt")
        data = self._call("POST", f"/executions/{int(run_id)}/status", body)
        new = _int(data.get("run_id")) if isinstance(data, dict) else 0
        return new if new > 0 else None

    def execute(self, object_name: str) -> int:
        """Startet ein Objekt sofort und liefert die ``run_id`` des neuen Laufs."""
        data = self._call(
            "POST", "/executions", {EXECUTE_OBJECT_FIELD: object_name, **EXECUTE_BODY_EXTRA}
        )
        run_id = _int(data.get("run_id")) if isinstance(data, dict) else 0
        if run_id <= 0:
            raise AutomicError("Antwort ohne run_id")
        return run_id
