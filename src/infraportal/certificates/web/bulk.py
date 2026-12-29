"""Zertifikate: Sammelbearbeitung der Übersicht (seit 3.46.0, Stufe 4).

Ablauf und Baustein: infraportal/bulkedit.py.
Hier steht nur, welche Felder gehen und wie geprüft und geschrieben wird. „Server / System“ fehlt
bewusst: Daran hängt die Verknüpfung mit Server / Systeme, die das Formular je Zertifikat prüft.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ... import bulkedit
from ...bulkedit import BulkField, BulkList, Change, Item, Row
from ...config import CERTIFICATES_APP
from ...fielderrors import FormError
from ...lists import normalize_list
from ...team_term import TERM
from ...ui.kit import SessionDep
from ..repository import (
    DEFAULT_SORT,
    FIELD_TITLES,
    RENEWALS,
    SORT_KEYS,
    CertificateRecord,
    normalize_renewal,
    normalize_single_line,
)
from .context import WebContext

PREFIX = f"/{CERTIFICATES_APP}"
FILTERS = (
    "q",
    "archived",
    "kind",
    "team",
    "tenants",
    "status",
    "system",
    "applications",
    "renewal",
    "security",
    "sort",
    "dir",
)
"""Die Filter der Übersicht; Sortierung mit, damit der Rücksprung dieselbe Liste zeigt."""


def fields(choices: Callable[[str], list[str]]) -> tuple[BulkField, ...]:
    def offer(key: str) -> Callable[[], list[str]]:
        return lambda: choices(key)

    return (
        BulkField("team", TERM.one, required=True, team=True, choices=offer("team")),
        BulkField("kind", "Art", choices=offer("kind")),
        BulkField("status", "Status", choices=offer("status")),
        BulkField("owner", "Verantwortlich", choices=offer("owner")),
        BulkField("tenants", "Mandant", multi=True, choices=offer("tenants")),
        BulkField("applications", "Anwendung", multi=True, choices=offer("applications")),
        BulkField("products", "Produkte", multi=True, choices=offer("products")),
        BulkField(
            "renewal",
            "Erneuerung",
            choices=lambda: RENEWALS,
            hint="ACME, ADCS, manuell oder leer",
        ),
    )


def normalized(key: str, value: str) -> str:
    """Dieselbe Prüfung wie im Formular; wirft ValueError."""
    if key in {"tenants", "applications", "products"}:
        return normalize_list(value, FIELD_TITLES[key])
    if key == "renewal":
        return normalize_renewal(value)
    return normalize_single_line(value, FIELD_TITLES[key])


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    def choices(key: str) -> list[str]:
        return list(ctx.suggestion_store.for_forms().get(key, []))

    def hits(f: dict[str, str]) -> list[tuple[int, object]]:
        sort = f.get("sort", "")
        certificates = repository.list_certificates(
            search=f.get("q", ""),
            include_archived=f.get("archived") == "1",
            filters={
                key: f.get(key, "").strip()
                for key in (
                    "kind",
                    "team",
                    "tenants",
                    "status",
                    "system",
                    "applications",
                    "renewal",
                    "security",
                )
            },
            sort=sort if sort in SORT_KEYS else DEFAULT_SORT,
            descending=f.get("dir") == "desc",
        )
        return [(cert.id, cert) for cert in certificates]

    def item(change: Change, raw: object) -> Item:
        cert = cast(CertificateRecord, raw)
        key = change.field.key
        old = str(getattr(cert.metadata, key))
        try:
            normalized(key, change.apply(old))
        except ValueError as exc:
            return Item(cert.id, cert.display_name, old, str(exc))
        return Item(cert.id, cert.display_name, old)

    def check(change: Change) -> None:
        try:
            normalized(change.field.key, change.value)
        except ValueError as exc:
            raise FormError.one("value", str(exc)) from None

    def write(change: Change, rows: list[Row]) -> None:
        repository.set_metadata_values(change.field.key, {row.id: row.new for row in rows})

    def target() -> BulkList:
        return BulkList(
            "Zertifikate",
            f"{PREFIX}/bulk",
            f"{PREFIX}/",
            FILTERS,
            fields(choices),
            hits,
            item,
            write,
            check,
        )

    @router.post("/bulk", response_class=HTMLResponse)
    async def certificates_bulk(request: Request, session: SessionDep) -> Response:
        return await bulkedit.run(request, session, target(), ctx.render, ctx.note)

    return router
