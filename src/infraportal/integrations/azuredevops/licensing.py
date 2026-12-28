"""Ablauf des eigenen PAT der Azure-DevOps-Anbindung (seit 3.41.0).

PAT-Lifecycle-API, ``GET https://vssps.dev.azure.com/{organization}/_apis/tokens/pats``: Sie
listet nur die eigenen Token des Aufrufers (Feld ``validTo``). Die Doku widerspricht sich, ob
sie ein PAT annimmt (Referenz: Basic mit PAT; Anleitung: nur ein Microsoft-Entra-Token).
Deshalb gilt ein 401/403 nicht als Fehler, sondern als Hinweis auf
die Einstellung „PAT läuft ab am“. Liefert die API mehr als ein aktives Token, rät das Portal
nicht, welches das der Anbindung ist.

Nur Azure DevOps Services (dev.azure.com, *.visualstudio.com); ein eigener Azure DevOps Server
hat diese API nicht.
"""

from __future__ import annotations

import base64
import http.client
import json
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from ..http import NoRedirect
from .config import AzureDevOpsConfig

API_VERSION = "7.1-preview.1"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

STATE_FOUND = "found"
STATE_UNSUPPORTED = "unsupported"
"""Keine Organisation in Azure DevOps Services (eigener Server)."""
STATE_DENIED = "denied"
"""401/403: Die API nimmt das PAT nicht an."""
STATE_AMBIGUOUS = "ambiguous"
STATE_NONE = "none"
STATE_ERROR = "error"
"""Nicht erreichbar oder unerwartete Antwort; zählt als gescheiterter Abruf."""

Transport = Callable[[str, dict[str, str], float, str | None], tuple[int, bytes]]
"""(Adresse, Kopfzeilen, Zeitgrenze, CA-Datei) → (Status, Antwort)."""


class AzdoLookupError(Exception):
    pass


@dataclass(frozen=True)
class PatResult:
    state: str
    valid_to: datetime | None = None
    message: str = ""


def _send(
    url: str, headers: dict[str, str], timeout: float, ca_file: str | None
) -> tuple[int, bytes]:
    context = ssl.create_default_context(cafile=ca_file)
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), NoRedirect)
    request = urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310
    try:
        with opener.open(request, timeout=timeout) as answer:
            return answer.status, answer.read(MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            return exc.code, b""
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise AzdoLookupError(f"nicht erreichbar ({type(exc).__name__})") from None


def organization(url: str) -> str | None:
    """Organisation aus der Adresse der Anbindung; None für einen eigenen Azure DevOps Server."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        return None
    if host == "dev.azure.com":
        segment = parts.path.strip("/").split("/", 1)[0]
        return segment or None
    if host.endswith(".visualstudio.com"):
        name = host.removesuffix(".visualstudio.com")
        return name if name and "." not in name else None
    return None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    if "." in text:
        # Bruchteile kürzen: fromisoformat kennt höchstens sechs Stellen.
        head, _, rest = text.partition(".")
        digits = "".join(ch for ch in rest if ch.isdigit())
        zone = rest[len(digits) :]
        text = f"{head}.{digits[:6]}{zone}"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def pat_expiry(config: AzureDevOpsConfig, *, transport: Transport | None = None) -> PatResult:
    org = organization(config.url)
    if org is None:
        # Azure DevOps Server (on-premises): Die PAT-Lifecycle-API gibt es nur im Cloud-Dienst.
        # Nie eine Adresse von dev.azure.com für eine eigene Anbindung aufrufen.
        return PatResult(
            STATE_UNSUPPORTED,
            message="Azure DevOps Server (on-premises): kein Abruf, es gilt der von Hand"
            " eingetragene Ablauf",
        )
    url = (
        f"https://vssps.dev.azure.com/{quote(org, safe='')}/_apis/tokens/pats"
        f"?displayFilterOption=active&api-version={API_VERSION}"
    )
    token = base64.b64encode(f":{config.pat}".encode()).decode("ascii")
    headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
    try:
        status, raw = (transport or _send)(
            url, headers, config.timeout_seconds, str(config.ca_file) if config.ca_file else None
        )
    except AzdoLookupError as exc:
        return PatResult(STATE_ERROR, message=f"Azure DevOps {exc}")
    if status in (401, 403):
        return PatResult(
            STATE_DENIED,
            message=f"Die PAT-Lifecycle-API nimmt das PAT nicht an (HTTP {status}); den Ablauf"
            " von Hand eintragen.",
        )
    if status != 200:
        return PatResult(STATE_ERROR, message=f"Azure DevOps antwortet mit HTTP {status}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return PatResult(STATE_ERROR, message="Antwort ist kein JSON")
    tokens = data.get("patTokens") if isinstance(data, dict) else None
    if not isinstance(tokens, list):
        return PatResult(STATE_ERROR, message="Antwort ohne patTokens")
    dated = [_time(item.get("validTo")) for item in tokens if isinstance(item, dict)]
    dated = [moment for moment in dated if moment is not None]
    if not dated:
        return PatResult(STATE_NONE, message="Die API nennt kein aktives Token mit Ablauf.")
    if len(dated) > 1:
        return PatResult(
            STATE_AMBIGUOUS,
            message=f"Die API nennt {len(dated)} aktive Token desselben Benutzers; welches das"
            " der Anbindung ist, lässt sich nicht sicher sagen. Den Ablauf von Hand eintragen.",
        )
    return PatResult(STATE_FOUND, dated[0], "Ablauf aus der PAT-Lifecycle-API")
