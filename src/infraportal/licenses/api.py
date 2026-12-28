"""Lizenzen und Zugänge: Meldung von Lizenzzahlen per API (seit 3.42.0).

Ein Skript meldet je Lizenz gekauft und genutzt, etwa aus dem Protokoll eines Programms, das die
Zahlen selbst kennt. Das Portal legt je (source, key) eine Lizenz an und hält danach die Zahlen
aktuell; seit 3.46.0 auf Wunsch auch Produkt, Hersteller, Lizenznummer und Ablauf, dazu Mandant
und Sachgebiet, solange sie leer sind. Zuständige und Server pflegt man im Portal. Ob der Lauf des
Skripts selbst geklappt hat, gehört nicht hierher, sondern als Push-Prüfung in die Anwendung
Monitoring (/api/v1/monitoring/checks).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..apiformat import read_json_body
from ..audit import AuditLog, api_actor
from ..audit import note as audit_note
from ..team_term import TERM
from .models import ReportedLicense
from .repository import LicenseRepository

logger = logging.getLogger("infraportal.licenses.api")
MAX_BYTES = 1024 * 1024
MAX_ENTRIES = 1000
MAX_TEXT = 200
MAX_COUNT = 10_000_000
MAX_FIGURES = 10
MAX_FIGURE_NAME = 60
_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Token fehlt oder ist falsch"},
    403: {"description": "Dieses Token darf nur lesen"},
    404: {"description": "API aus (kein Token konfiguriert)"},
    429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
}


class ReportError(ValueError):
    """Meldung passt nicht; der Text nennt das Feld."""


class LicensesStoredModel(BaseModel):
    added: int = Field(description="Neu angelegte Lizenzen")
    updated: int = Field(description="Aktualisierte Lizenzen")
    tenants_unresolved: list[str] = Field(
        default_factory=list,
        description=(
            "Seit 3.46.0: Schlüssel, deren tenant in der Vorschlagsliste Mandant keinen oder "
            "mehr als einen Eintrag trifft; der Mandant bleibt dort leer"
        ),
    )


_TOKEN_SPLIT = re.compile(r"[\s,;/()\[\]|:]+")


def resolve_tenant(raw: str, choices: Iterable[str]) -> str | None:
    """Mandant aus der Meldung → Eintrag der Vorschlagsliste Mandant (seit 3.46.0).

    Gleich (ohne Groß-/Kleinschreibung) gewinnt. Sonst zählt der Eintrag, der den Wert als eigenes
    Wort enthält: „12 Nord“ für „Nord“ oder „12“. Wörter trennen Leerzeichen, Komma, Semikolon,
    Schrägstrich, Klammern, senkrechter Strich und Doppelpunkt, nicht der Bindestrich: „Nord“
    trifft „13 Nord-Ost“ nicht. Ausnahme seit 3.47.1: Hängt per Bindestrich nur eine Nummer am
    Wort („Nord-12“, „12-Nord“), zählen Wort und Nummer auch einzeln. Genau ein Treffer → dieser
    Eintrag; keiner oder mehrere → None.
    """
    wanted = raw.casefold()
    options = list(dict.fromkeys(choice for choice in choices if choice))
    for choice in options:
        if choice.casefold() == wanted:
            return choice
    hits = [choice for choice in options if wanted in _words(choice)]
    return hits[0] if len(hits) == 1 else None


def _words(choice: str) -> set[str]:
    """Wörter eines Eintrags der Vorschlagsliste, klein; siehe ``resolve_tenant``."""
    words: set[str] = set()
    for part in _TOKEN_SPLIT.split(choice):
        if not part:
            continue
        words.add(part.casefold())
        pieces = [piece for piece in part.split("-") if piece]
        # „Nord-12“: ein Wort mit Nummer. „Nord-Ost“ bleibt ein Wort, „12-13“ auch.
        if len(pieces) > 1 and sum(not piece.isdigit() for piece in pieces) == 1:
            words.update(piece.casefold() for piece in pieces)
    return words


def _text(raw: object, field: str) -> str:
    if not isinstance(raw, str):
        raise ReportError(f"{field}: Text erwartet")
    text = " ".join(raw.split())
    if not text:
        raise ReportError(f"{field}: darf nicht leer sein")
    if len(text) > MAX_TEXT or any(ord(char) < 32 for char in text):
        raise ReportError(f"{field}: höchstens {MAX_TEXT} Zeichen, keine Steuerzeichen")
    return text


def _optional_text(raw: object, field: str) -> str | None:
    """Seit 3.46.0: fehlt oder null = nicht geliefert; "" ist geliefert und leert das Feld."""
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return ""
    return _text(raw, field)


def _day(raw: object, field: str) -> date | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ReportError(f"{field}: Datum als Text JJJJ-MM-TT erwartet")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        raise ReportError(f"{field}: Datum als JJJJ-MM-TT erwartet") from None


def _count(raw: object, field: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= MAX_COUNT:
        raise ReportError(f"{field}: ganze Zahl von 0 bis {MAX_COUNT} oder null")
    return raw


def _figures(raw: object, field: str) -> tuple[tuple[str, int], ...]:
    """Seit 3.50.0: weitere Kennzahlen als Objekt Name → ganze Zahl; null lässt eine aus."""
    if raw is None:
        return ()
    if not isinstance(raw, dict) or len(raw) > MAX_FIGURES:
        raise ReportError(f"{field}: Objekt mit höchstens {MAX_FIGURES} Kennzahlen")
    found: dict[str, int] = {}
    for raw_name, raw_value in raw.items():
        name = _text(raw_name, f"{field}: Name")
        if len(name) > MAX_FIGURE_NAME:
            raise ReportError(f"{field}: Name höchstens {MAX_FIGURE_NAME} Zeichen")
        if name in found:
            raise ReportError(f"{field}.{name}: doppelt")
        value = _count(raw_value, f"{field}.{name}")
        if value is not None:
            found[name] = value
    return tuple(found.items())


def parse_report(payload: object) -> tuple[str, list[ReportedLicense]]:
    """(source, Lizenzen); ReportError nennt das falsche Feld."""
    if not isinstance(payload, dict):
        raise ReportError("Objekt erwartet")
    source = _text(payload.get("source"), "source")
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ReportError("entries: Liste mit mindestens einer Lizenz")
    if len(raw_entries) > MAX_ENTRIES:
        raise ReportError(f"entries: höchstens {MAX_ENTRIES} Lizenzen")
    found: dict[str, ReportedLicense] = {}
    for index, raw in enumerate(raw_entries):
        where = f"entries[{index}]"
        if not isinstance(raw, dict):
            raise ReportError(f"{where}: Objekt erwartet")
        key = _text(raw.get("key"), f"{where}.key")
        name = _text(raw.get("name", key), f"{where}.name")
        if key in found:
            raise ReportError(f"{where}.key: doppelt in dieser Meldung")
        product = _optional_text(raw.get("product"), f"{where}.product")
        if product == "":
            raise ReportError(f"{where}.product: darf nicht leer sein")
        found[key] = ReportedLicense(
            key=key,
            name=name,
            purchased=_count(raw.get("purchased"), f"{where}.purchased"),
            used=_count(raw.get("used"), f"{where}.used"),
            product=product,
            vendor=_optional_text(raw.get("vendor"), f"{where}.vendor"),
            license_number=_optional_text(raw.get("license_number"), f"{where}.license_number"),
            ends_on=_day(raw.get("ends_on"), f"{where}.ends_on"),
            # Roh; create_write_router ordnet ihn der Vorschlagsliste zu.
            tenants=_optional_text(raw.get("tenant"), f"{where}.tenant") or None,
            team=_optional_text(raw.get("team"), f"{where}.team") or None,
            figures=_figures(raw.get("figures"), f"{where}.figures"),
        )
    return source, list(found.values())


def resolve_tenants(
    entries: list[ReportedLicense], choices: Iterable[str]
) -> tuple[list[ReportedLicense], list[str]]:
    """Gemeldete Mandanten durch den Eintrag der Vorschlagsliste ersetzen; dazu die Schlüssel, bei
    denen das nicht eindeutig ging (deren Mandant bleibt ungesetzt)."""
    options = list(choices)
    resolved: list[ReportedLicense] = []
    unresolved: list[str] = []
    for entry in entries:
        if entry.tenants is None:
            resolved.append(entry)
            continue
        tenant = resolve_tenant(entry.tenants, options)
        if tenant is None:
            unresolved.append(entry.key)
        resolved.append(replace(entry, tenants=tenant))
    return resolved, unresolved


def create_write_router(
    repository: LicenseRepository,
    audit: AuditLog | None,
    tenant_choices: Callable[[], list[str]] | None = None,
) -> APIRouter:
    """``tenant_choices``: Einträge der Vorschlagsliste Mandant (seit 3.46.0)."""
    router = APIRouter()

    @router.post(
        "/report",
        response_model=LicensesStoredModel,
        # Seit 3.46.0: tenants_unresolved nur, wenn es etwas gibt (Antwort sonst wie bisher).
        response_model_exclude_defaults=True,
        summary="Lizenzzahlen melden",
        description=(
            "Seit 3.42.0. JSON mit source (Herkunft, frei, z. B. der Name des Programms, "
            "höchstens 200 Zeichen) und entries; je Lizenz key (Schlüssel innerhalb der "
            "Herkunft), name (Produkt beim Anlegen; ohne name der key), purchased und used "
            "(ganze Zahlen; null = nicht ermittelt, der letzte Wert bleibt). Legt eine Lizenz "
            "beim ersten Mal an; danach ändert die Meldung nur die beiden Zahlen, im Portal sind "
            "sie dann gesperrt. Seit 3.46.0 optional je Lizenz: product, vendor, "
            "license_number und ends_on (JJJJ-MM-TT) setzt jede Meldung und sperrt sie im "
            "Portal; tenant (ein Mandant, wird dem Eintrag der Vorschlagsliste Mandant "
            "zugeordnet, der ihn als ganzes Wort enthält, sonst bleibt er leer und der Schlüssel "
            f"steht in tenants_unresolved) und team ({TERM.one}) nur, solange sie leer sind. "
            "Seit 3.50.0 optional figures: Objekt mit bis zu 10 weiteren Kennzahlen (Name → "
            "ganze Zahl), die das Portal an der Lizenz samt Verlauf zeigt, ohne Alarm. "
            "Bleibt die Meldung aus, gilt die Lizenz nach der Frist unter "
            "Verwaltung als veraltet (Alarm). Ob der Lauf des Skripts geklappt hat, meldet es "
            "als Prüfung an /monitoring/checks. Höchstens 1 MB und 1000 Lizenzen. "
            "Braucht ein Token mit Schreibrecht."
        ),
        responses={
            **_RESPONSES,
            413: {"description": "Meldung zu groß"},
            422: {"description": "Meldung ungültig; detail nennt das Feld"},
        },
    )
    async def report(request: Request) -> LicensesStoredModel:
        payload = await read_json_body(request, MAX_BYTES, too_large="Meldung zu groß")
        try:
            source, entries = await run_in_threadpool(parse_report, payload)
        except ReportError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        unresolved: list[str] = []
        if any(entry.tenants is not None for entry in entries):
            choices = await run_in_threadpool(tenant_choices or (lambda: []))
            entries, unresolved = resolve_tenants(entries, choices)
        added, updated = await run_in_threadpool(repository.apply_report, source, entries)
        if added:
            logger.info("Lizenzmeldung %s: %d neu, %d aktualisiert", source, added, updated)
        await run_in_threadpool(
            audit_note,
            request,
            audit,
            api_actor(request),
            "Lizenzen melden",
            target=f"{source}: {added} neu, {updated} aktualisiert",
        )
        return LicensesStoredModel(added=added, updated=updated, tenants_unresolved=unresolved)

    return router
