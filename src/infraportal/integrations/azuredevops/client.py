"""Azure DevOps (Server on-premises oder Services): Arbeitselemente anlegen.

Zentrale Anbindung für alle Anwendungen des Portals. Eine Anwendung beschreibt ihr Ticket als
``WorkItemDraft`` und übergibt es dem Client; Adresse, Zugriffstoken, Projekt, Feldnamen und
feste Felder kommen aus der gemeinsamen Konfiguration (``AZDO_*``).
"""

from __future__ import annotations

import base64
import copy
import email.utils
import http.client
import json
import logging
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from email.message import Message
from typing import Protocol
from urllib.parse import quote, urlencode, urlsplit

from ... import __version__
from ..http import NoRedirect
from .config import AzureDevOpsConfig

logger = logging.getLogger(__name__)

MAX_TITLE_LENGTH = 255
_MAX_ERROR_LENGTH = 300
MAX_IDS_PER_CALL = 200
"""Work Items - List nimmt höchstens 200 Nummern je Aufruf."""
_PROJECT_PAGE = 100
_MAX_PROJECTS = 5000
_IDENTITY_BATCH = 50
"""Hält die Adresse der Abfrage kurz (Identities - Read Identities, ``identityIds``)."""
MAX_TAG_LENGTH = 400
_MAX_LIST_BYTES = 32 * 1024 * 1024
_RETRY_STATUS = frozenset({429, 502, 503, 504})
"""Antworten, nach denen ein GET wiederholt wird: gedrosselt oder vorübergehend nicht da."""
MAX_ATTEMPTS = 3
"""Versuche je GET; POST (Abfragen) und PATCH (Anlage) laufen genau einmal."""
_BACKOFF_SECONDS = 1.0
"""Wartezeit vor dem zweiten Versuch, danach doppelt so lang; ``Retry-After`` geht vor."""
_TOTAL_FACTOR = 3
"""Gesamtfrist je Aufruf, Wiederholungen und Warten eingeschlossen: so viele Socket-Fristen."""
_READ_CHUNK = 64 * 1024
LINK_CHILD = "System.LinkTypes.Hierarchy-Forward"
LINK_PARENT = "System.LinkTypes.Hierarchy-Reverse"
LINK_ATTACHMENT = "AttachedFile"
"""Verknüpfung eines Arbeitselements mit einem hochgeladenen Anhang (seit 4.6.0)."""
_ATTACHMENT_PATH = "/_apis/wit/attachments"
_MAX_ATTACHMENT_URL = 2000
_OK = frozenset({200})
_UPLOADED = frozenset({200, 201})
"""Attachments - Create: Die Doku nennt 200, ältere Beispiele des Herstellers 201."""
_DEFAULT_PORTS = {"http": 80, "https": 443}
BACKSLASH = chr(92)


class AzureDevOpsError(RuntimeError):
    """Die Anlage ist fehlgeschlagen; die Meldung enthält keine Zugangsdaten."""


class _Retryable(Exception):  # noqa: N818 - intern, wird nie nach außen gereicht
    """Fehler, nach dem ein GET wiederholt werden darf."""

    def __init__(self, error: AzureDevOpsError, retry_after: float | None = None) -> None:
        super().__init__(str(error))
        self.error = error
        self.retry_after = retry_after


# Für die Tests austauschbar.
_clock = time.monotonic
_sleep = time.sleep


def _retry_after(headers: Mapping[str, str] | Message | None) -> float | None:
    """Sekunden aus ``Retry-After`` (Zahl oder HTTP-Datum); None ohne lesbaren Wert."""
    raw = (headers.get("Retry-After") or "").strip() if headers is not None else ""
    if not raw:
        return None
    if raw.isdigit():
        return float(raw)
    try:
        when = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


@dataclass(frozen=True)
class WorkItemDraft:
    """Ein Ticket aus Sicht einer Anwendung. Projekt, Zuweisung und übergeordnetes Element legt
    jede Anwendung selbst fest; Bereichs- und Iterationspfad sind der Name des Projekts."""

    project: str
    title: str
    description_html: str
    due_date: date | None = None
    assigned_to: str | None = None
    parent_id: int | None = None
    tags: tuple[str, ...] = ()
    """Tags des Tickets (seit 3.15.0); in Azure DevOps mit Semikolon getrennt."""
    area_path: str | None = None
    iteration_path: str | None = None
    """Bereichs- und Iterationspfad; ohne Angabe der Name des Projekts."""
    work_item_type: str | None = None
    """Typ des Arbeitselements; ohne Angabe der zentrale (``AZDO_WORK_ITEM_TYPE``)."""
    extra_fields: tuple[tuple[str, object], ...] = ()
    """Weitere Felder mit ihrem Wert (seit 4.2.0); sie gehen gleichnamigen von oben vor."""
    known_fields: frozenset[str] | None = None
    """Felder des Typs in Kleinschreibung (seit 4.2.0): Was der Typ nicht kennt, bleibt weg, etwa
    das Feld der Fälligkeit an einem Feature. None prüft nichts; ``System.*`` geht immer mit."""
    attachments: tuple[str, ...] = ()
    """Adressen hochgeladener Anhänge (seit 4.6.0, ``upload_attachment``); jede wird als
    ``AttachedFile`` mit dem Arbeitselement verknüpft."""


class WorkItemClient(Protocol):
    def create(self, draft: WorkItemDraft) -> int:
        """Legt das Ticket an und liefert seine Nummer; sonst ``AzureDevOpsError``."""
        ...

    def validate(self, draft: WorkItemDraft) -> None:
        """Probeanlage: Azure DevOps prüft das Ticket, ohne es zu speichern."""
        ...


class AzureDevOpsClient:
    """Legt Arbeitselemente über die REST-API an (Work Items - Create, JSON Patch)."""

    personal = False
    """Seit 4.2.0: das Token gehört einer Person (``with_pat``), nicht dem technischen Konto."""

    def __init__(self, config: AzureDevOpsConfig) -> None:
        self._config = config
        handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
        if config.url.startswith("https://"):
            context = ssl.create_default_context(
                cafile=str(config.ca_file) if config.ca_file else None
            )
            handlers.append(urllib.request.HTTPSHandler(context=context))
        else:
            logger.warning(
                "AZDO_URL über http://: das Zugriffstoken geht unverschlüsselt über das Netz."
            )
        self._opener = urllib.request.build_opener(*handlers)

    def with_pat(self, pat: str) -> AzureDevOpsClient:
        """Derselbe Zugang mit dem Zugriffstoken einer Person (seit 4.2.0)."""
        client = copy.copy(self)
        client._config = replace(self._config, pat=pat)
        client.personal = True
        return client

    @property
    def _token_hint(self) -> str:
        return (
            "dein Zugriffstoken unter „Konto“ prüfen" if self.personal else "Zugriffstoken prüfen"
        )

    def build_document(self, draft: WorkItemDraft) -> list[dict[str, object]]:
        config = self._config
        known = draft.known_fields
        # Kennt der Typ das eigene Beschreibungsfeld nicht, nimmt er das mitgelieferte.
        description_field = config.description_field
        if known is not None and description_field.casefold() not in known:
            description_field = "System.Description"
        fields: list[tuple[str, object]] = [
            ("System.Title", draft.title[:MAX_TITLE_LENGTH]),
            (description_field, draft.description_html),
            ("System.AssignedTo", draft.assigned_to),
            (config.due_date_field, draft.due_date.isoformat() if draft.due_date else None),
            ("System.AreaPath", draft.area_path or draft.project),
            ("System.IterationPath", draft.iteration_path or draft.project),
            ("System.Tags", "; ".join(draft.tags)),
            (config.tenant_field, config.tenant),
            *config.fixed_fields,
        ]
        own = {name.casefold() for name, _ in draft.extra_fields}
        fields = [(name, value) for name, value in fields if name.casefold() not in own]
        fields.extend(draft.extra_fields)
        document: list[dict[str, object]] = [
            {"op": "add", "path": f"/fields/{name}", "value": value}
            for name, value in fields
            if name
            and value not in (None, "")
            and (known is None or name.startswith("System.") or name.casefold() in known)
        ]
        if draft.parent_id is not None:
            document.append(
                {
                    "op": "add",
                    "path": "/relations/-",
                    "value": {
                        "rel": LINK_PARENT,
                        "url": (
                            f"{config.url}/{quote(draft.project, safe='')}"
                            f"/_apis/wit/workItems/{draft.parent_id}"
                        ),
                    },
                }
            )
        document.extend(
            {"op": "add", "path": "/relations/-", "value": {"rel": LINK_ATTACHMENT, "url": url}}
            for url in draft.attachments
        )
        return document

    def check_connection(self) -> None:
        """Prüft Adresse und Zugriffstoken (Liste der Projekte, ein Eintrag); ändert nichts."""
        self._check(f"{self._config.url}/_apis/projects", {"$top": "1"})

    def check_project(self, project: str) -> None:
        """Fragt das Projekt ab und ändert nichts; wirft AzureDevOpsError, wenn etwas fehlt."""
        self._check(f"{self._config.url}/_apis/projects/{quote(project, safe='')}")

    def check_work_item(self, project: str, work_item_id: int) -> None:
        """Fragt ein Arbeitselement im Projekt ab (nur die Nummer); ändert nichts."""
        self._check(
            f"{self._config.url}/{quote(project, safe='')}/_apis/wit/workitems/{work_item_id}",
            {"fields": "System.Id"},
        )

    def work_items(self, ids: list[int]) -> list[dict[str, object]]:
        """Arbeitselemente mit Feldern und Verknüpfungen (Work Items - List, ``$expand=relations``),
        ohne Projekt in der Adresse: Die Nummern gelten für die ganze Sammlung. Was es nicht gibt
        oder das Token nicht sehen darf, fehlt in der Antwort (``errorPolicy=omit``)."""
        found: list[dict[str, object]] = []
        for start in range(0, len(ids), MAX_IDS_PER_CALL):
            chunk = ids[start : start + MAX_IDS_PER_CALL]
            data = self._json(
                f"{self._config.url}/_apis/wit/workitems",
                {
                    "ids": ",".join(str(number) for number in chunk),
                    "$expand": "relations",
                    "errorPolicy": "omit",
                },
            )
            values = data.get("value") if isinstance(data, dict) else None
            if not isinstance(values, list):
                raise AzureDevOpsError("Azure DevOps lieferte keine Liste von Arbeitselementen")
            # Mit errorPolicy=omit steht für ein fehlendes Element ein leerer Eintrag in der Liste.
            found.extend(item for item in values if isinstance(item, dict))
        return found

    def type_fields(self, project: str, work_item_type: str) -> list[dict[str, object]]:
        """Felder eines Typs im Projekt mit ``alwaysRequired``, Vorgabe und erlaubten Werten
        (Work Item Types Field - List, ``$expand=all``); ändert nichts."""
        data = self._json(
            f"{self._config.url}/{quote(project, safe='')}/_apis/wit/workitemtypes/"
            f"{quote(work_item_type, safe='')}/fields",
            {"$expand": "all"},
        )
        values = data.get("value") if isinstance(data, dict) else None
        if not isinstance(values, list):
            raise AzureDevOpsError("Azure DevOps lieferte keine Liste von Feldern")
        return [item for item in values if isinstance(item, dict)]

    # -- Lesen für die Ticket-Übersicht (seit 3.23.0) --

    def project_names(self) -> list[str]:
        """Namen aller Projekte, die das Token sieht (Projects - List, seitenweise)."""
        names: list[str] = []
        seen: set[str] = set()
        for skip in range(0, _MAX_PROJECTS, _PROJECT_PAGE):
            values = self._values(
                f"{self._config.url}/_apis/projects",
                {"$top": str(_PROJECT_PAGE), "$skip": str(skip)},
            )
            fresh = 0
            for item in values:
                key, name = str(item.get("id", "")), item.get("name")
                if key in seen or not isinstance(name, str):
                    continue
                seen.add(key)
                names.append(name)
                fresh += 1
            # Letzte Seite; ``fresh`` schützt vor einer Endlosschleife, falls $skip nicht wirkt.
            if len(values) < _PROJECT_PAGE or not fresh:
                break
        return names

    def field_names(self) -> set[str]:
        """Referenznamen aller Felder der Sammlung (Fields - List). Eine Abfrage, die ein
        unbekanntes Feld nennt, lehnt Azure DevOps ganz ab; wer optionale Felder liest, prüft
        vorher hier."""
        values = self._values(f"{self._config.url}/_apis/wit/fields", {})
        return {str(item["referenceName"]) for item in values if item.get("referenceName")}

    def work_item_types(self, project: str) -> list[str]:
        """Namen der Arbeitselementtypen eines Projekts (Work Item Types - List)."""
        values = self._values(
            f"{self._config.url}/{quote(project, safe='')}/_apis/wit/workitemtypes", {}
        )
        return [str(item["name"]) for item in values if item.get("name")]

    def type_states(self, project: str, work_item_type: str) -> list[tuple[str, str]]:
        """Zustände eines Typs mit ihrer Kategorie, z. B. („Aktiv“, „InProgress“) (Work Item
        Type States - List). Die Kategorie fehlt bei sehr alten Servern; dann ist sie leer."""
        values = self._values(
            f"{self._config.url}/{quote(project, safe='')}/_apis/wit/workitemtypes/"
            f"{quote(work_item_type, safe='')}/states",
            {},
        )
        return [
            (str(item["name"]), str(item.get("category") or ""))
            for item in values
            if item.get("name")
        ]

    def query_ids(self, wiql: str, top: int | None = None) -> list[int]:
        """Nummern der Arbeitselemente einer Abfrage (Wiql - Query By Wiql), ohne Projekt in
        der Adresse. Azure DevOps lehnt Abfragen mit mehr als 20000 Treffern ab; ``top``
        begrenzt die Antwort stattdessen (zum Zählen: so viele oder mehr)."""
        params = {"$top": str(top)} if top else {}
        data = self._json(f"{self._config.url}/_apis/wit/wiql", params, body={"query": wiql})
        items = data.get("workItems") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise AzureDevOpsError("Azure DevOps lieferte kein Ergebnis der Abfrage")
        return [
            item["id"]
            for item in items
            if isinstance(item, dict) and isinstance(item.get("id"), int)
        ]

    def work_item_fields(self, ids: list[int], fields: list[str]) -> list[dict[str, object]]:
        """Nur die genannten Felder vieler Arbeitselemente (Work Items - Get Work Items Batch).
        Was es nicht gibt oder das Token nicht sehen darf, fehlt (``errorPolicy=Omit``)."""
        found: list[dict[str, object]] = []
        for start in range(0, len(ids), MAX_IDS_PER_CALL):
            values = self._values(
                f"{self._config.url}/_apis/wit/workitemsbatch",
                {},
                body={
                    "ids": ids[start : start + MAX_IDS_PER_CALL],
                    "fields": fields,
                    "errorPolicy": "Omit",
                },
            )
            found.extend(values)
        return found

    def identities(self, identity_ids: list[str]) -> dict[str, dict[str, object]]:
        """Identitäten mit ihren Eigenschaften, z. B. ``Mail`` (Identities - Read Identities).
        Braucht am Token den Scope „Identity (Read)“. Geprüft ist die Adresse nur für Azure
        DevOps Server; Azure DevOps Services führt Identitäten unter einer anderen Adresse."""
        found: dict[str, dict[str, object]] = {}
        for start in range(0, len(identity_ids), _IDENTITY_BATCH):
            values = self._values(
                f"{self._config.url}/_apis/identities",
                {
                    "identityIds": ",".join(identity_ids[start : start + _IDENTITY_BATCH]),
                    "queryMembership": "None",
                },
            )
            for item in values:
                if item.get("id"):
                    found[str(item["id"]).lower()] = item
        return found

    def _values(
        self, url: str, params: dict[str, str], *, body: object | None = None
    ) -> list[dict[str, object]]:
        data = self._json(url, params, body=body)
        values = data.get("value") if isinstance(data, dict) else None
        if not isinstance(values, list):
            raise AzureDevOpsError("Azure DevOps lieferte keine Liste")
        # Mit errorPolicy=Omit steht für ein fehlendes Element ein leerer Eintrag in der Liste.
        return [item for item in values if isinstance(item, dict)]

    def current_account(self) -> str:
        """Konto, dem das Zugriffstoken gehört, in der Schreibweise für „Zugewiesen an“ (seit
        4.6.0); leer, wenn Azure DevOps keines nennt.

        ``_apis/connectionData`` steht nicht in der REST-Referenz des Herstellers; seine
        Client-Bibliotheken lesen dort ``authenticatedUser``. Die Adresse geht ohne
        ``api-version``: Die Ressource gibt es nur als Vorschau, und eine feste Version ohne
        ``-preview`` lehnt der Server ab.

        Ein Server im eigenen Haus nennt dort nur das Konto ohne Domäne.
        Dann fragt das Portal zwei weitere Stellen, bis eine die Domäne nennt: die Identität
        (Identities - Read Identities, Scope „Identity (Read)“) und die Schreibweise an einem
        Arbeitselement, das dem Konto zugewiesen ist. Nennt keine die Domäne, bleibt das Konto
        ohne sie."""
        data = self._json(f"{self._config.url}/_apis/connectionData", {}, versioned=False)
        name = account_name(data)
        if not name or is_qualified(name):
            return name
        user = data.get("authenticatedUser") if isinstance(data, dict) else None
        identity_id = str(user.get("id") or "").lower() if isinstance(user, dict) else ""
        for source in (self._account_of_identity, self._account_of_own_item):
            try:
                better = source(identity_id, name)
            except AzureDevOpsError:
                continue
            if better:
                return better
        return name

    def _account_of_identity(self, identity_id: str, plain: str) -> str:
        """Konto mit Domäne aus der Identität, sonst leer."""
        identity = self.identities([identity_id]).get(identity_id)
        name = account_name({"authenticatedUser": identity}) if identity else ""
        return name if is_qualified(name) else ""

    def _account_of_own_item(self, identity_id: str, plain: str) -> str:
        """Konto mit Domäne, wie es an einem zugewiesenen Arbeitselement steht, sonst leer.

        Gilt nur, wenn der Eintrag dieselbe Identität nennt oder auf ``plain`` endet."""
        ids = self.query_ids(
            "SELECT [System.Id] FROM WorkItems WHERE [System.AssignedTo] = @Me", top=1
        )
        for item in self.work_item_fields(ids, [_FIELD_ASSIGNED]) if ids else []:
            fields = item.get("fields")
            person = fields.get(_FIELD_ASSIGNED) if isinstance(fields, dict) else None
            unique = person.get("uniqueName") if isinstance(person, dict) else None
            if not isinstance(person, dict) or not isinstance(unique, str):
                continue
            name = " ".join(unique.split())
            same = str(person.get("id") or "").lower() == identity_id
            if not same and name.rsplit(BACKSLASH, 1)[-1].casefold() != plain.casefold():
                continue
            if is_qualified(name) and len(name) <= _MAX_ACCOUNT_NAME and name.isprintable():
                return name
        return ""

    def _json(
        self,
        url: str,
        params: dict[str, str],
        *,
        body: object | None = None,
        versioned: bool = True,
    ) -> object:
        try:
            return json.loads(self._check(url, params, read=True, body=body, versioned=versioned))
        except ValueError:
            raise AzureDevOpsError("Azure DevOps lieferte keine lesbare Antwort") from None

    def _check(
        self,
        url: str,
        params: dict[str, str] | None = None,
        *,
        read: bool = False,
        body: object | None = None,
        versioned: bool = True,
    ) -> bytes:
        """GET, mit ``body`` ein POST mit JSON (Abfragen; geändert wird damit nichts)."""
        config = self._config
        query = urlencode(
            {**(params or {}), **({"api-version": config.api_version} if versioned else {})}
        )
        credentials = base64.b64encode(f":{config.pat}".encode()).decode("ascii")
        headers = {
            "Authorization": f"Basic {credentials}",
            "Accept": "application/json",
            "User-Agent": f"infraportal/{__version__}",
        }
        if body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(  # noqa: S310 - Schema wird beim Laden geprüft
            f"{url}?{query}" if query else url,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=headers,
            method="POST" if body is not None else "GET",
        )
        _, raw = self._send(request, limit=_MAX_LIST_BYTES + 1 if read else 0, retry=body is None)
        if len(raw) > _MAX_LIST_BYTES:
            raise AzureDevOpsError("Azure DevOps lieferte eine zu große Antwort")
        return raw

    def _send(
        self,
        request: urllib.request.Request,
        *,
        limit: int,
        retry: bool,
        expected: frozenset[int] = _OK,
    ) -> tuple[int, bytes]:
        """Sendet ``request`` und liefert Status und bis zu ``limit`` Bytes der Antwort.

        Ein GET wird nach 429, 502, 503, 504 oder einer abgerissenen
        Verbindung bis zu ``MAX_ATTEMPTS``-mal gesendet, mit wachsender Pause oder so lange, wie
        ``Retry-After`` verlangt. POST und PATCH nie: Ob der Server sie schon ausgeführt hat,
        ist nach einem Abbruch nicht zu erkennen. Alles zusammen, Lesen der Antwort
        eingeschlossen, endet nach ``_TOTAL_FACTOR`` Socket-Fristen.
        """
        timeout = self._config.timeout_seconds
        deadline = _clock() + timeout * _TOTAL_FACTOR
        attempt = 1
        while True:
            try:
                status, raw = self._attempt(request, limit, deadline)
            except _Retryable as exc:
                wait = exc.retry_after
                if wait is None:
                    wait = _BACKOFF_SECONDS * 2 ** (attempt - 1)
                if not retry or attempt >= MAX_ATTEMPTS or _clock() + wait >= deadline:
                    raise exc.error from None
                logger.info("Azure DevOps: %s; Versuch %d in %.1f s", exc.error, attempt + 1, wait)
                _sleep(wait)
                attempt += 1
                continue
            # Ein ungültiges Token beantwortet Azure DevOps teils mit 203 und einer Anmeldeseite.
            if status not in expected:
                raise AzureDevOpsError(
                    f"Azure DevOps antwortete mit HTTP {status} statt 200 ({self._token_hint})"
                )
            return status, raw

    def _attempt(
        self, request: urllib.request.Request, limit: int, deadline: float
    ) -> tuple[int, bytes]:
        remaining = deadline - _clock()
        if remaining <= 0:
            raise AzureDevOpsError("Azure DevOps antwortete nicht rechtzeitig")
        try:
            with self._opener.open(
                request, timeout=min(self._config.timeout_seconds, remaining)
            ) as response:
                return response.status, _read(response, limit, deadline)
        except urllib.error.HTTPError as exc:
            with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
                detail = _error_detail(exc.read(100_000))
                error = AzureDevOpsError(
                    f"Azure DevOps antwortete mit HTTP {exc.code}"
                    + (f": {detail}" if detail else "")
                    + (f" ({self._token_hint})" if self.personal and exc.code in (401, 403) else "")
                )
                if exc.code in _RETRY_STATUS:
                    raise _Retryable(error, _retry_after(exc.headers)) from None
                raise error from None
        except urllib.error.URLError as exc:
            error = AzureDevOpsError(f"Azure DevOps nicht erreichbar: {exc.reason}")
            if isinstance(exc.reason, ConnectionError):
                raise _Retryable(error) from None
            raise error from None
        except TimeoutError:
            # Nicht wiederholt: Die Frist ist schon einmal abgelaufen.
            raise AzureDevOpsError("Azure DevOps antwortete nicht rechtzeitig") from None
        except (OSError, http.client.HTTPException) as exc:
            # Verbindung ohne Antwort beendet o. Ä.; nur der Typ, nie die Rohmeldung.
            error = AzureDevOpsError(f"Azure DevOps nicht erreichbar ({type(exc).__name__})")
            if isinstance(exc, (ConnectionError, http.client.HTTPException)):
                raise _Retryable(error) from None
            raise error from None

    def create(self, draft: WorkItemDraft) -> int:
        """Legt das Ticket an und liefert seine Nummer. Kommt keine, ist das ein
        ``AzureDevOpsError``: Wer aufruft, prüft die Nummer nicht noch einmal."""
        body = self._patch(draft, validate_only=False)
        try:
            work_item_id = json.loads(body)["id"]
        except (ValueError, KeyError, TypeError):
            raise AzureDevOpsError("Azure DevOps lieferte keine Ticket-Nummer") from None
        if isinstance(work_item_id, bool) or not isinstance(work_item_id, int) or work_item_id < 1:
            raise AzureDevOpsError("Azure DevOps lieferte keine Ticket-Nummer")
        return work_item_id

    def validate(self, draft: WorkItemDraft) -> None:
        """Probeanlage: Azure DevOps prüft Zugang, Felder und Regeln, speichert aber nichts."""
        self._patch(draft, validate_only=True)

    def _patch(self, draft: WorkItemDraft, *, validate_only: bool) -> bytes:
        config = self._config
        query = {"api-version": config.api_version}
        if validate_only:
            query["validateOnly"] = "true"
        url = (
            f"{config.url}/{quote(draft.project, safe='')}/_apis/wit/workitems/"
            f"${quote(draft.work_item_type or config.work_item_type, safe='')}?{urlencode(query)}"
        )
        credentials = base64.b64encode(f":{config.pat}".encode()).decode("ascii")
        request = urllib.request.Request(  # noqa: S310 - Schema wird beim Laden geprüft
            url,
            data=json.dumps(self.build_document(draft)).encode("utf-8"),
            headers={
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/json-patch+json",
                "Accept": "application/json",
                "User-Agent": f"infraportal/{__version__}",
            },
            method="PATCH",
        )
        _, body = self._send(request, limit=1_000_000, retry=False)
        return body

    def upload_attachment(self, project: str, file_name: str, data: bytes) -> str:
        """Lädt eine Datei als Anhang hoch und liefert ihre Adresse (Attachments - Create, seit
        4.6.0); verknüpft wird sie erst über ``WorkItemDraft.attachments``.

        Ein Aufruf, kein Hochladen in Teilen. Zugang, Fristen und Fehlermeldungen wie bei
        ``create``; wiederholt wird nie. Die Adresse aus der Antwort muss unter der eingetragenen
        Adresse von Azure DevOps liegen: Sie steht danach als Bildquelle im Ticket."""
        config = self._config
        query = urlencode(
            {"fileName": file_name, "api-version": config.api_version}, quote_via=quote
        )
        credentials = base64.b64encode(f":{config.pat}".encode()).decode("ascii")
        request = urllib.request.Request(  # noqa: S310 - Schema wird beim Laden geprüft
            f"{config.url}/{quote(project, safe='')}{_ATTACHMENT_PATH}?{query}",
            data=data,
            headers={
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/octet-stream",
                "Accept": "application/json",
                "User-Agent": f"infraportal/{__version__}",
            },
            method="POST",
        )
        _, body = self._send(request, limit=100_000, retry=False, expected=_UPLOADED)
        try:
            url = json.loads(body)["url"]
        except (ValueError, KeyError, TypeError):
            raise AzureDevOpsError("Azure DevOps lieferte keine Adresse des Anhangs") from None
        if not isinstance(url, str) or not _is_attachment_url(config.url, url):
            raise AzureDevOpsError(
                "Azure DevOps lieferte für den Anhang eine Adresse außerhalb der eingetragenen"
            )
        return url


_ANONYMOUS_ID = "00000000-0000-0000-0000-000000000000"
_MAX_ACCOUNT_NAME = 200
_FIELD_ASSIGNED = "System.AssignedTo"


def is_qualified(name: str) -> bool:
    """Ob ein Konto seine Domäne nennt: ``DOMÄNE\\konto`` oder eine E-Mail-Adresse."""
    return BACKSLASH in name or "@" in name


def account_name(data: object) -> str:
    """Konto aus der Antwort von ``connectionData`` (seit 4.6.0), sonst leer.

    Nennt die Antwort Domäne und Konto getrennt, wird daraus ``DOMÄNE\\konto``; der Dienst in
    der Cloud nennt die E-Mail-Adresse als Konto. Ohne Domäne gilt ein Name der Antwort, der mit
    Domäne auf dieses Konto endet (seit 4.7.2), sonst das Konto allein. Fehlt auch das Konto,
    gilt der Anzeigename. Ohne gültiges Token antwortet Azure DevOps hier als „Anonymous“; das
    ist kein Konto."""
    user = data.get("authenticatedUser") if isinstance(data, dict) else None
    if not isinstance(user, dict) or user.get("id") in (None, _ANONYMOUS_ID):
        return ""
    properties = user.get("properties")

    def value(name: str) -> str:
        found = properties.get(name) if isinstance(properties, dict) else None
        if isinstance(found, dict):
            found = found.get("$value")
        return " ".join(found.split()) if isinstance(found, str) else ""

    account, domain = value("Account"), value("Domain")
    if account and "@" not in account and BACKSLASH not in account and domain:
        account = f"{domain}{BACKSLASH}{account}"
    for key in ("uniqueName", "providerDisplayName"):
        full = " ".join(user[key].split()) if isinstance(user.get(key), str) else ""
        tail = full.rsplit(BACKSLASH, 1)[-1].casefold()
        if account and not is_qualified(account) and BACKSLASH in full:
            account = full if tail == account.casefold() else account
    name = account
    for key in ("providerDisplayName", "customDisplayName"):
        if not name and isinstance(user.get(key), str):
            name = " ".join(user[key].split())
    return name if len(name) <= _MAX_ACCOUNT_NAME and name.isprintable() else ""


def _is_attachment_url(base: str, url: str) -> bool:
    """Ob ``url`` ein Anhang unter ``base`` ist: gleiches Schema, gleicher Host und Port, Pfad
    unterhalb der Sammlung. Groß- und Kleinschreibung von Host und Pfad ist egal."""
    if len(url) > _MAX_ATTACHMENT_URL or any(ord(char) <= 32 for char in url):
        return False
    try:
        own, other = urlsplit(base), urlsplit(url)
        own_port = own.port or _DEFAULT_PORTS.get(own.scheme)
        other_port = other.port or _DEFAULT_PORTS.get(other.scheme)
    except ValueError:
        return False
    path = other.path.casefold()
    return (
        other.scheme == own.scheme
        and bool(other.hostname)
        and other.hostname == own.hostname
        and other_port == own_port
        and other.username is None
        and other.password is None
        and path.startswith(own.path.casefold().rstrip("/") + "/")
        and f"{_ATTACHMENT_PATH}/" in path
        and "/../" not in path
    )


def _read(response: http.client.HTTPResponse, limit: int, deadline: float) -> bytes:
    """Bis zu ``limit`` Bytes in Blöcken; nach der Gesamtfrist ``TimeoutError``. Die
    Socket-Frist gilt je Block: Ein Server, der tröpfelnd antwortet, käme sonst nie an ein Ende."""
    chunks: list[bytes] = []
    total = 0
    while total < limit:
        if _clock() > deadline:
            raise TimeoutError
        chunk = response.read(min(_READ_CHUNK, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _error_detail(body: bytes) -> str:
    """Meldung aus einer Fehlerantwort (z. B. Feldregel verletzt), gekürzt und einzeilig."""
    try:
        message = json.loads(body).get("message", "")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(message, str):
        return ""
    return " ".join(message.split())[:_MAX_ERROR_LENGTH]
