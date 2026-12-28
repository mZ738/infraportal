"""Seite „CSR-Vorlage“ (seit 3.68.0): Formular, Vorschau und Download, nur lesend (GET).

Unter der Vorschau für Windows: „Auf Server erzeugen“ (server_requests.py) und die Liste der
offenen Anforderungen.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..csr import (
    DEFAULT_KEY,
    DEFAULT_USAGE,
    KEY_CHOICES,
    SUBJECT_FIELDS,
    USAGE_CHOICES,
    certreq_commands,
    certreq_inf,
    openssl_cnf,
    openssl_command,
    parse,
    prefill,
)
from ..repository import CertificateRecord
from ..requests import RequestStore
from .common import ViewerDep
from .context import WebContext

FIELDS = ("cn", "sans", "key", "usage", "template", "exportable", *(f[0] for f in SUBJECT_FIELDS))


def _number(raw: str) -> int | None:
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else None


def render_csr(
    ctx: WebContext,
    request: Request,
    session,
    values: dict[str, str],
    *,
    source: CertificateRecord | None = None,
    replaces: CertificateRecord | None = None,
    server: dict[str, str] | None = None,
    server_errors: list[str] | None = None,
) -> Response:
    """Formular, Vorschau, „Auf Server erzeugen“ und die offenen Anforderungen."""
    values = dict(values)
    values["key"] = values.get("key") or DEFAULT_KEY
    values["usage"] = values.get("usage") or DEFAULT_USAGE
    submitted = bool(values.get("cn")) and source is None
    parsed, errors = parse(values) if submitted else (None, [])
    base = replaces or source
    server_values = {
        "system": (base.metadata.system_list[0] if base and base.metadata.system_list else ""),
        "team": base.metadata.team if base else "",
        "account": session.user.username,
        **(server or {}),
    }
    # Für die Download-Links, auch wenn die Seite nach einem POST erscheint.
    query = urlencode({k: v for k, v in values.items() if k in FIELDS and v})
    return ctx.render(
        request,
        "csr.html",
        session,
        values=values,
        source=source,
        replaces=base,
        errors=errors,
        result=parsed,
        inf=certreq_inf(parsed) if parsed else "",
        cnf=openssl_cnf(parsed) if parsed else "",
        certreq=certreq_commands(parsed) if parsed else (),
        openssl=openssl_command(parsed) if parsed else "",
        query=query,
        key_choices=KEY_CHOICES,
        usage_choices=USAGE_CHOICES,
        subject_fields=SUBJECT_FIELDS,
        server=server_values,
        server_errors=server_errors or [],
        server_enabled=ctx.server_csr,
        open_requests=RequestStore(ctx.repository.database).open_requests(),
        status_code=400 if errors or server_errors else 200,
    )


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()

    def values_of(request: Request) -> dict[str, str]:
        return {name: request.query_params.get(name, "")[:4000] for name in FIELDS}

    def certificate(raw: str) -> CertificateRecord | None:
        number = _number(raw)
        if number is None:
            return None
        found = ctx.repository.get_certificate(number)
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return found

    @router.get("/csr", response_class=HTMLResponse)
    def csr_page(
        request: Request, session: ViewerDep, von: str = "", ersetzt: str = ""
    ) -> Response:
        values = values_of(request)
        source = certificate(von)
        if source is not None:
            values = {**values, **prefill(source)}
        return render_csr(
            ctx, request, session, values, source=source, replaces=certificate(ersetzt)
        )

    @router.get("/csr/{kind}")
    def csr_download(request: Request, session: ViewerDep, kind: str) -> Response:
        if kind not in ("certreq.inf", "openssl.cnf"):
            raise StarletteHTTPException(status_code=404)
        parsed, errors = parse(values_of(request))
        if parsed is None:
            raise StarletteHTTPException(status_code=400, detail="; ".join(errors))
        # certreq liest eine INF ohne BOM als ANSI („München“ wird „MÃ¼nchen“), mit UTF-8-BOM
        # bricht es ab; UTF-16 mit BOM liest es richtig (Windows 11).
        if kind == "certreq.inf":
            body = certreq_inf(parsed).encode("utf-16")
            name, charset = f"{parsed.file_stem}.inf", "utf-16"
        else:
            body = openssl_cnf(parsed).encode("utf-8")
            name, charset = f"{parsed.file_stem}.cnf", "utf-8"
        return Response(
            body,
            media_type=f"text/plain; charset={charset}",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    return router
