"""Formulare und CSV der Anwendung „Lizenzen und Zugänge“ (seit 3.41.0).

Prüfen und Vorbelegen der Formulare, Zeilen für den CSV-Export. Eigenes Modul, damit web.py unter
der Grenze für Oberflächenmodule bleibt (tests/kern/test_regelwerk.py).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import date

from .. import teamscope
from ..dates import format_day, parse_day
from ..edits import Field
from ..fielderrors import FormError
from ..lists import normalize_list
from ..team_term import TERM
from .evaluate import LEVEL_TITLES, CredentialView, LicenseView, PoolView
from .models import (
    CREDENTIAL_KINDS,
    LICENSE_KINDS,
    Credential,
    CredentialInput,
    License,
    LicenseInput,
    Pool,
    PoolInput,
)

MAX_TEXT = 200
MAX_NOTE = 4000
MAX_COUNT = 10_000_000
LICENSE_FIELDS = (
    "product",
    "vendor",
    "kind",
    "purchased",
    "used",
    "starts_on",
    "ends_on",
    "contract",
    "notice",
    "responsible",
    "note",
    "warn_days",
    "critical_days",
    "systems",
    "pool",
    "team",
    "tenants",
    "license_number",
)
POOL_FIELDS = ("name", "responsible", "team", "note", "usage_warn_percent")
"""Dazu die Mitglieder als wiederholtes Feld ``member`` (Kennung der Lizenz)."""
MAX_MEMBERS = 500
CREDENTIAL_FIELDS = (
    "name",
    "kind",
    "service",
    "owner",
    "expires_on",
    "note",
    "warn_days",
    "critical_days",
    "systems",
    "team",
)
Resolve = Callable[[str, dict[str, str]], tuple[int, ...]]
"""Servernamen (mit Komma) → Nummern; Unbekanntes landet als Fehler am Feld ``systems``."""


def _text(values: dict[str, str], name: str, errors: dict[str, str], limit: int = MAX_TEXT) -> str:
    value = " ".join(values.get(name, "").split()) if limit <= MAX_TEXT else values.get(name, "")
    value = value.strip()
    if len(value) > limit:
        errors[name] = f"höchstens {limit} Zeichen"
    return value


def _required_team(values: dict[str, str], errors: dict[str, str]) -> str:
    team = _text(values, "team", errors)
    if not team and "team" not in errors:
        # Seit 3.45.0 Pflicht: Eingeschränkte Benutzer sehen nur Einträge ihrer Sachgebiete.
        errors["team"] = f"Bitte das {TERM.one} angeben"
    elif "team" not in errors and not teamscope.allows(team):
        try:
            teamscope.check_allowed(team)
        except ValueError as exc:
            errors["team"] = str(exc)
    return team


def _number(
    values: dict[str, str], name: str, errors: dict[str, str], maximum: int = MAX_COUNT
) -> int | None:
    raw = values.get(name, "").strip().replace(".", "")
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or int(raw) > maximum:
        errors[name] = f"eine ganze Zahl von 0 bis {maximum:,}".replace(",", ".")
        return None
    return int(raw)


def _date(values: dict[str, str], name: str, errors: dict[str, str]) -> date | None:
    raw = values.get(name, "").strip()
    if not raw:
        return None
    try:
        return parse_day(raw)
    except ValueError as exc:
        errors[name] = str(exc)
        return None


def _deadlines(
    values: dict[str, str], errors: dict[str, str], defaults: tuple[int, int]
) -> tuple[int | None, int | None]:
    warn = _number(values, "warn_days", errors, 3650)
    critical = _number(values, "critical_days", errors, 3650)
    if "warn_days" not in errors and "critical_days" not in errors:
        effective_warn = defaults[0] if warn is None else warn
        effective_critical = defaults[1] if critical is None else critical
        if effective_critical > effective_warn:
            errors["critical_days"] = f"höchstens so viele Tage wie die Warnung ({effective_warn})"
    return warn, critical


def names(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def _optional(value: object) -> str:
    return "" if value is None else str(value)


def license_values(item: License | None) -> dict[str, str]:
    if item is None:
        return dict.fromkeys(LICENSE_FIELDS, "") | {"kind": "subscription"}
    return {
        "product": item.product,
        "vendor": item.vendor,
        "kind": item.kind,
        "purchased": _optional(item.purchased),
        "used": _optional(item.used),
        "starts_on": format_day(item.starts_on),
        "ends_on": format_day(item.ends_on),
        "contract": item.contract,
        "notice": item.notice,
        "responsible": item.responsible,
        "note": item.note,
        "warn_days": _optional(item.warn_days),
        "critical_days": _optional(item.critical_days),
        "systems": ", ".join(ref.name for ref in item.systems),
        "pool": _optional(item.pool_id),
        "team": item.team,
        "tenants": item.tenants,
        "license_number": item.license_number,
    }


def license_titles(pools: Sequence[Pool]) -> dict[str, Field | str]:
    """Die Felder einer Lizenz in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""
    return {
        "product": "Produkt",
        "vendor": "Hersteller",
        "kind": Field("Art", LICENSE_KINDS),
        "purchased": "Anzahl gekauft",
        "used": "Anzahl genutzt",
        "starts_on": "Beginn",
        "ends_on": "Ablauf bzw. Ende der Wartung",
        "contract": "Vertragsnummer",
        "notice": "Kündigungsfrist",
        "responsible": "Zuständig",
        "note": "Bemerkung",
        "warn_days": "Warnung",
        "critical_days": "Kritisch",
        "systems": "Server/Systeme",
        "pool": Field("Lizenzpool", {str(pool.id): pool.name for pool in pools}),
        "team": TERM.one,
        "tenants": "Mandant",
        "license_number": "Lizenznummer",
    }


def _pool_id(
    values: dict[str, str], errors: dict[str, str], pool_ids: Collection[int]
) -> int | None:
    raw = values.get("pool", "").strip()
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 9) or int(raw) not in pool_ids:
        errors["pool"] = "Bitte einen vorhandenen Pool wählen"
        return None
    return int(raw)


def parse_license(
    values: dict[str, str],
    defaults: tuple[int, int],
    resolve: Resolve,
    pool_ids: Collection[int] = (),
    pool_teams: Mapping[int, tuple[str, str]] | None = None,
) -> LicenseInput:
    """Lizenz aus dem Formular; ``pool_teams``: je Pool Name und Sachgebiet.

    Seit 3.45.0 ist das Sachgebiet Pflicht und muss zu dem des Pools passen.
    """
    errors: dict[str, str] = {}
    product = _text(values, "product", errors)
    if not product and "product" not in errors:
        errors["product"] = "Bitte das Produkt angeben"
    kind = values.get("kind", "")
    if kind not in LICENSE_KINDS:
        errors["kind"] = "Bitte eine Art wählen"
    starts_on = _date(values, "starts_on", errors)
    ends_on = _date(values, "ends_on", errors)
    if starts_on and ends_on and ends_on < starts_on:
        errors["ends_on"] = "liegt vor dem Beginn"
    vendor = _text(values, "vendor", errors)
    purchased = _number(values, "purchased", errors)
    used = _number(values, "used", errors)
    contract = _text(values, "contract", errors)
    license_number = _text(values, "license_number", errors)
    notice = _text(values, "notice", errors)
    responsible = _text(values, "responsible", errors)
    note = _text(values, "note", errors, MAX_NOTE)
    warn, critical = _deadlines(values, errors, defaults)
    system_ids = resolve(values.get("systems", ""), errors)
    pool_id = _pool_id(values, errors, pool_ids)
    tenants = ""
    try:
        tenants = normalize_list(values.get("tenants", ""), "Mandant")
    except ValueError as exc:
        errors["tenants"] = str(exc)
    team = _required_team(values, errors)
    pool_name, pool_team = (pool_teams or {}).get(pool_id or 0, ("", ""))
    if team and pool_team and team.casefold() != pool_team.casefold():
        errors["team"] = f"Der Pool „{pool_name}“ hat das {TERM.one} „{pool_team}“"
    if errors:
        raise FormError(errors)
    return LicenseInput(
        pool_id=pool_id,
        product=product,
        vendor=vendor,
        kind=kind,
        purchased=purchased,
        used=used,
        starts_on=starts_on,
        ends_on=ends_on,
        contract=contract,
        notice=notice,
        responsible=responsible,
        note=note,
        warn_days=warn,
        critical_days=critical,
        system_ids=system_ids,
        team=team,
        tenants=tenants,
        license_number=license_number,
    )


def pool_values(item: Pool | None) -> dict[str, str]:
    if item is None:
        return dict.fromkeys(POOL_FIELDS, "")
    return {
        "name": item.name,
        "responsible": item.responsible,
        "team": item.team,
        "note": item.note,
        "usage_warn_percent": _optional(item.usage_warn_percent),
    }


class MembersField(Field):
    """Mehrere Lizenzen in einem Feld: aus „3 7“ werden ihre Namen."""

    def show(self, value: str) -> str:
        labels = self.choices or {}
        return ", ".join(sorted(filter(None, map(labels.get, value.split())), key=str.casefold))


def members_value(ids: Collection[int]) -> str:
    return " ".join(str(number) for number in sorted(ids))


def pool_titles(licenses: Sequence[License]) -> dict[str, Field | str]:
    """Die Felder eines Pools in der Meldung zu gleichzeitigem Bearbeiten (``edits.guard``)."""
    return {
        "name": "Name",
        "usage_warn_percent": "Warnschwelle in %",
        "responsible": "Zuständig",
        "team": TERM.one,
        "members": MembersField(
            "Lizenzen im Pool", {str(item.id): item.label for item in licenses}
        ),
        "note": "Bemerkung",
    }


def parse_pool(
    values: dict[str, str],
    members: Sequence[str],
    license_ids: Collection[int],
    license_teams: Mapping[int, tuple[str, str]] | None = None,
) -> PoolInput:
    """Pool aus dem Formular; ``members`` sind die angekreuzten Kennungen der Lizenzen.

    Seit 3.45.0 ist das Sachgebiet Pflicht; Lizenzen mit einem anderen Sachgebiet gehören nicht
    in den Pool. ``license_teams``: je Kennung Produkt und Sachgebiet der Lizenz. Lizenzen ohne
    Sachgebiet nennt die Verwaltung unter „Sachgebiet fehlt“.
    """
    errors: dict[str, str] = {}
    name = _text(values, "name", errors)
    if not name and "name" not in errors:
        errors["name"] = "Bitte einen Namen angeben"
    responsible = _text(values, "responsible", errors)
    team = _required_team(values, errors)
    note = _text(values, "note", errors, MAX_NOTE)
    percent = _number(values, "usage_warn_percent", errors, 100)
    if percent == 0:
        errors["usage_warn_percent"] = "eine ganze Zahl von 1 bis 100"
    chosen: list[int] = []
    for raw in members[:MAX_MEMBERS]:
        raw = raw.strip()
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 9) or int(raw) not in license_ids:
            errors["members"] = "Unbekannte Lizenz ausgewählt; bitte die Seite neu laden"
            break
        if int(raw) not in chosen:
            chosen.append(int(raw))
    if len(members) > MAX_MEMBERS:
        errors["members"] = f"höchstens {MAX_MEMBERS} Lizenzen"
    teams = license_teams or {}
    other = [
        product
        for product, other_team in (teams.get(number, ("", "")) for number in chosen)
        if team and other_team and other_team.casefold() != team.casefold()
    ]
    if other and "members" not in errors:
        errors["members"] = (
            f"Anderes {TERM.one} als der Pool: {', '.join(sorted(set(other), key=str.casefold))}"
        )
    if errors:
        raise FormError(errors)
    return PoolInput(
        name=name,
        responsible=responsible,
        note=note,
        usage_warn_percent=percent,
        member_ids=tuple(chosen),
        team=team,
    )


def credential_values(item: Credential | None) -> dict[str, str]:
    if item is None:
        return dict.fromkeys(CREDENTIAL_FIELDS, "") | {"kind": "token"}
    return {
        "name": item.name,
        "kind": item.kind,
        "service": item.service,
        "owner": item.owner,
        "expires_on": format_day(item.expires_on),
        "note": item.note,
        "warn_days": _optional(item.warn_days),
        "critical_days": _optional(item.critical_days),
        "systems": ", ".join(ref.name for ref in item.systems),
        "team": item.team,
    }


def credential_titles(item: Credential, *, expiry_editable: bool) -> dict[str, Field | str]:
    """Wie ``pool_titles``, für einen Zugang; ohne die Felder, die seine Quelle liefert."""
    titles: dict[str, Field | str] = {
        "name": "Name",
        "kind": Field("Art", CREDENTIAL_KINDS),
        "service": "System bzw. Dienst",
        "expires_on": "Ablauf",
        "owner": "Besitzer",
        "team": TERM.one,
        "note": "Bemerkung",
        "systems": "Server/Systeme",
        "warn_days": "Warnung",
        "critical_days": "Kritisch",
    }
    if item.automatic:
        for name in ("name", "kind", "service", *(() if expiry_editable else ("expires_on",))):
            del titles[name]
    return titles


def parse_credential(
    values: dict[str, str],
    item: Credential | None,
    defaults: tuple[int, int],
    resolve: Resolve,
    *,
    expiry_editable: bool = False,
) -> CredentialInput:
    errors: dict[str, str] = {}
    if item is not None and item.automatic:
        # Was die Quelle liefert, ändert das Formular nicht. Ausnahme seit 3.41.1: der Ablauf von
        # PAT, solange die API ihn nicht liefert (web.py schreibt ihn in die Einstellung).
        name, kind, service, expires = item.name, item.kind, item.service, item.expires_on
        if expiry_editable:
            expires = _date(values, "expires_on", errors)
    else:
        name = _text(values, "name", errors)
        if not name and "name" not in errors:
            errors["name"] = "Bitte einen Namen angeben"
        kind = values.get("kind", "")
        if kind not in CREDENTIAL_KINDS:
            errors["kind"] = "Bitte eine Art wählen"
        service = _text(values, "service", errors)
        expires = _date(values, "expires_on", errors)
    owner = _text(values, "owner", errors)
    team = _required_team(values, errors)
    note = _text(values, "note", errors, MAX_NOTE)
    warn, critical = _deadlines(values, errors, defaults)
    system_ids = resolve(values.get("systems", ""), errors)
    if errors:
        raise FormError(errors)
    return CredentialInput(
        team=team,
        name=name,
        kind=kind,
        service=service,
        owner=owner,
        expires_on=expires,
        note=note,
        warn_days=warn,
        critical_days=critical,
        system_ids=system_ids,
    )


_day = format_day


LICENSE_CSV = (
    "Produkt",
    "Hersteller",
    "Art",
    "Gekauft",
    "Genutzt",
    "Beginn",
    "Ablauf",
    "Tage bis Ablauf",
    "Stufe",
    "Vertragsnummer",
    "Kündigungsfrist",
    "Zuständig",
    "Server/Systeme",
    "Bemerkung",
    "Pool",
    "Sachgebiet",
    "Mandant",
    "Lizenznummer",
)
POOL_CSV = (
    "Pool",
    "Gekauft",
    "Genutzt",
    "Prozent",
    "Stufe",
    "Gekauft uneinheitlich",
    "Warnschwelle %",
    "Zuständig",
    "Mitglieder",
    "Bemerkung",
    "Sachgebiet",
)
CREDENTIAL_CSV = (
    "Name",
    "Art",
    "System bzw. Dienst",
    "Besitzer",
    "Ablauf",
    "Tage bis Ablauf",
    "Stufe",
    "Herkunft",
    "Hinweis",
    "Deaktiviert",
    "Nicht mehr gefunden",
    "Server/Systeme",
    "Bemerkung",
    "Sachgebiet",
)


def pool_rows(rows: Sequence[PoolView]) -> list[tuple[object, ...]]:
    return [
        (
            view.item.name,
            view.purchased,
            view.used,
            view.usage.percent,
            LEVEL_TITLES[view.level],
            "ja" if view.mismatch else "",
            view.warn_percent,
            view.item.responsible,
            ", ".join(member.item.label for member in view.members),
            view.item.note,
            view.item.team,
        )
        for view in rows
    ]


def license_rows(
    rows: Sequence[LicenseView], pool_names: dict[int, str] | None = None
) -> list[tuple[object, ...]]:
    names = pool_names or {}
    return [
        (
            view.item.product,
            view.item.vendor,
            view.item.kind_title,
            view.item.purchased,
            view.item.used,
            _day(view.item.starts_on),
            _day(view.item.ends_on),
            view.due.days,
            LEVEL_TITLES[view.level],
            view.item.contract,
            view.item.notice,
            view.item.responsible,
            ", ".join(ref.name for ref in view.item.systems),
            view.item.note,
            names.get(view.item.pool_id, "") if view.item.pool_id is not None else "",
            view.item.team,
            view.item.tenants,
            view.item.license_number,
        )
        for view in rows
    ]


def credential_rows(rows: Sequence[CredentialView]) -> list[tuple[object, ...]]:
    return [
        (
            view.item.name,
            view.item.kind_title,
            view.item.service,
            view.item.owner,
            _day(view.item.expires_on),
            view.due.days,
            LEVEL_TITLES[view.level],
            view.item.source_title,
            view.item.detail,
            "ja" if view.item.disabled else "",
            "ja" if view.item.missing else "",
            ", ".join(ref.name for ref in view.item.systems),
            view.item.note,
            view.item.team,
        )
        for view in rows
    ]
