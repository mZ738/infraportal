"""Filter der Listen Lizenzen und Zugänge (seit 3.44.0 aus web.py, wegen der 600-Zeilen-Grenze)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from .evaluate import LEVEL_TITLES, CredentialView, LicenseView
from .models import SOURCES


def license_rows(
    rows: Sequence[LicenseView], level: str, query: str, team: str = ""
) -> list[LicenseView]:
    """Lizenzen der Liste und des CSV-Exports: Stufe, Sachgebiet und Suche, nach Ende sortiert."""
    rows = list(rows)
    if level in LEVEL_TITLES:
        rows = [view for view in rows if view.level == level]
    if team:
        rows = [view for view in rows if view.item.team == team]
    if query:
        needle = query.casefold()
        rows = [
            view
            for view in rows
            if needle in view.item.product.casefold()
            or needle in view.item.vendor.casefold()
            or needle in view.item.responsible.casefold()
            or needle in view.item.team.casefold()
            or needle in view.item.tenants.casefold()
            or needle in view.item.license_number.casefold()
            or any(needle in ref.name.casefold() for ref in view.item.systems)
        ]
    return sorted(
        rows,
        key=lambda view: (
            view.item.ends_on is None,
            view.item.ends_on or date.max,
            view.item.product.casefold(),
        ),
    )


def credential_rows(
    rows: Sequence[CredentialView],
    level: str,
    query: str,
    source: str,
    hide: str = "",
    locked: str = "",
    team: str = "",
) -> list[CredentialView]:
    """Zugänge der Liste und des CSV-Exports: Filter und Suche, nach Ablauf sortiert."""
    rows = list(rows)
    if team:
        rows = [view for view in rows if view.item.team == team]
    if hide == "1":
        # Seit 3.41.0: deaktivierte und verschwundene ausblenden.
        rows = [view for view in rows if not (view.item.disabled or view.item.missing)]
    if locked == "1":
        # Seit 3.42.0: nur gesperrte AD-Konten.
        rows = [view for view in rows if view.item.lock_alert]
    if level in LEVEL_TITLES:
        rows = [view for view in rows if view.level == level]
    if source in SOURCES:
        rows = [view for view in rows if view.item.source == source]
    if query:
        needle = query.casefold()
        rows = [
            view
            for view in rows
            if needle in view.item.name.casefold()
            or needle in view.item.service.casefold()
            or needle in view.item.owner.casefold()
            or needle in view.item.team.casefold()
            or any(needle in ref.name.casefold() for ref in view.item.systems)
        ]
    return sorted(
        rows,
        key=lambda view: (
            view.item.expires_on is None,
            view.item.expires_on or date.max,
            view.item.name.casefold(),
        ),
    )
