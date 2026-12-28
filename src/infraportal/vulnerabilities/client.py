"""Abruf der Schwachstellen aus Tenable Security Center (seit 3.5.0).

Ein Endpunkt, eine Kopfzeile: ``POST /rest/analysis`` mit ``type`` ``vuln`` und ``tool``
``vulndetails``, angemeldet mit dem Schlüsselpaar eines Benutzers (``x-apikey``, ab Security
Center 5.13).

Gebaut gegen die Doku des Herstellers, nicht gegen ein echtes Security Center: Was die Doku nicht
belegt, ist als Annahme gekennzeichnet und so geschrieben, dass eine abweichende Antwort den
Abruf mit einer klaren Meldung beendet statt falsche Daten zu speichern.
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

from ..integrations.http import open_without_redirect
from .config import VulnerabilitySettings

SOURCE_OPEN = "cumulative"
SOURCE_FIXED = "patched"
PAGE_SIZE = 1000
MAX_ROWS = 500_000
"""Obergrenze je Abruf: Mehr Zeilen deuten auf einen falschen Filter, nicht auf einen Bestand."""
MAX_RESPONSE_BYTES = 256 * 1024 * 1024


class SecurityCenterError(Exception):
    """Meldung ohne Rohtext der Antwort: Dort könnten Schlüssel oder interne Angaben stehen."""


Transport = Callable[[str, dict[str, str], bytes, float, bool], tuple[int, bytes]]


def _send(
    url: str, headers: dict[str, str], body: bytes, timeout: float, verify: bool
) -> tuple[int, bytes]:
    context = ssl.create_default_context()
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
    try:
        with open_without_redirect(request, timeout=timeout, context=context) as answer:
            return answer.status, answer.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            return exc.code, b""
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise SecurityCenterError(f"nicht erreichbar ({type(exc).__name__})") from None


def _text(value: object) -> str:
    """Felder kommen als Text oder als Objekt mit ``name`` (Schweregrad, Familie, Repository)."""
    if isinstance(value, dict):
        value = value.get("name", "")
    return "" if value is None else str(value).strip()


def _number(value: object) -> float | None:
    if isinstance(value, dict):
        value = value.get("id")
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _moment(value: object) -> datetime | None:
    """Zeitpunkte kommen als Unixzeit; -1 und 0 heißen „nie“."""
    number = _number(value)
    if number is None or number <= 0:
        return None
    try:
        return datetime.fromtimestamp(number, UTC)
    except (OverflowError, OSError, ValueError):
        return None


@dataclass(frozen=True)
class RawFinding:
    """Eine Zeile der „Vulnerability Details List“, auf das gekürzt, was das Portal speichert."""

    plugin_id: int
    plugin_name: str
    family: str
    severity: int
    ip: str
    dns_name: str
    netbios_name: str
    host_uuid: str
    os: str
    repository: str
    port: int
    protocol: str
    first_seen: datetime | None
    last_seen: datetime | None
    cve: str
    cvss: float | None
    cvss3: float | None
    vpr: float | None
    exploit: bool
    synopsis: str
    solution: str
    output: str
    accepted: bool
    recast: bool


def parse_row(row: dict) -> RawFinding:
    plugin = _number(row.get("pluginID"))
    severity = _number(row.get("severity"))
    if plugin is None or severity is None:
        raise SecurityCenterError("Antwort ohne pluginID oder severity")
    port = _number(row.get("port"))
    return RawFinding(
        plugin_id=int(plugin),
        plugin_name=_text(row.get("pluginName") or row.get("name"))[:500],
        family=_text(row.get("family"))[:200],
        severity=int(severity),
        ip=_text(row.get("ip"))[:64],
        dns_name=_text(row.get("dnsName")).rstrip(".").lower()[:253],
        # NetBIOS kommt als „DOMÄNE\\RECHNER“; gebraucht wird der Rechnername.
        netbios_name=_text(row.get("netbiosName")).rsplit("\\", 1)[-1].lower()[:64],
        host_uuid=_text(row.get("hostUUID"))[:64],
        os=_text(row.get("operatingSystem"))[:300],
        repository=_text(row.get("repository"))[:200],
        port=int(port) if port is not None and 0 <= port <= 65535 else 0,
        protocol=_text(row.get("protocol"))[:20],
        first_seen=_moment(row.get("firstSeen")),
        last_seen=_moment(row.get("lastSeen")),
        cve=_text(row.get("cve"))[:2000],
        cvss=_number(row.get("baseScore")),
        cvss3=_number(row.get("cvssV3BaseScore")),
        vpr=_number(row.get("vprScore")),
        # Annahme (Doku nennt die Werte nicht): „Yes“ heißt verfügbar.
        exploit=_text(row.get("exploitAvailable")).casefold() in ("yes", "true", "1"),
        synopsis=_text(row.get("synopsis"))[:4000],
        solution=_text(row.get("solution"))[:4000],
        output=_text(row.get("pluginText")),
        accepted=_text(row.get("acceptRisk")) not in ("", "0"),
        recast=_text(row.get("recastRisk")) not in ("", "0"),
    )


class SecurityCenterClient:
    def __init__(
        self, settings: VulnerabilitySettings, *, transport: Transport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport or _send

    def _post(self, path: str, body: dict) -> dict:
        settings = self._settings
        headers = {
            "x-apikey": f"accesskey={settings.access_key}; secretkey={settings.secret_key};",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        status, raw = self._transport(
            settings.url + path,
            headers,
            json.dumps(body).encode("utf-8"),
            float(settings.timeout_seconds),
            settings.verify_tls,
        )
        if status in (401, 403):
            raise SecurityCenterError(
                f"Anmeldung abgelehnt (HTTP {status}): Schlüssel oder Rechte des Benutzers prüfen"
            )
        if status != 200:
            raise SecurityCenterError(f"Security Center antwortet mit HTTP {status}")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise SecurityCenterError("Antwort ist kein JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
            raise SecurityCenterError("Antwort hat nicht den erwarteten Aufbau")
        if data.get("error_code") not in (0, "0", None):
            raise SecurityCenterError(f"Security Center meldet Fehler {data.get('error_code')}")
        return data["response"]

    def _body(self, source: str, start: int, end: int) -> dict:
        settings = self._settings
        # Annahme aus der Query-Referenz (nicht in den gelesenen Seiten belegt): Filter
        # „severity“ mit einer Liste der Stufen. Zusätzlich filtert fetch() selbst.
        wanted = ",".join(str(level) for level in range(4, settings.min_severity - 1, -1))
        query = {
            "type": "vuln",
            "tool": "vulndetails",
            "sourceType": source,
            "startOffset": start,
            "endOffset": end,
            "filters": [{"filterName": "severity", "operator": "=", "value": wanted}],
        }
        body: dict = {
            "type": "vuln",
            "sourceType": source,
            "query": query,
            "sortField": "severity",
            "sortDir": "desc",
        }
        if not settings.include_was:
            body["wasVuln"] = "excludeWas"
        return body

    def fetch(self, source: str) -> Iterator[RawFinding]:
        """Alle Funde einer Art (offen oder behoben), seitenweise."""
        minimum = self._settings.min_severity
        start = 0
        while start < MAX_ROWS:
            answer = self._post("/rest/analysis", self._body(source, start, start + PAGE_SIZE))
            rows = answer.get("results")
            if not isinstance(rows, list):
                raise SecurityCenterError("Antwort ohne results")
            for row in rows:
                if not isinstance(row, dict):
                    raise SecurityCenterError("Antwort mit einer Zeile, die kein Objekt ist")
                finding = parse_row(row)
                if finding.severity >= minimum:
                    yield finding
            if len(rows) < PAGE_SIZE:
                return
            start += PAGE_SIZE
        raise SecurityCenterError(
            f"mehr als {MAX_ROWS} Zeilen: Filter und Rechte des Benutzers prüfen"
        )

    def check(self) -> int:
        """Probeabfrage („Verbindung prüfen“): Zahl der offenen Funde laut Security Center."""
        answer = self._post("/rest/analysis", self._body(SOURCE_OPEN, 0, 1))
        total = _number(answer.get("totalRecords"))
        if total is None:
            raise SecurityCenterError("Antwort ohne totalRecords")
        return int(total)
