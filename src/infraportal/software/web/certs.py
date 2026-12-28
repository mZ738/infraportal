"""Software: ein Zertifikat auf Server bringen und IIS-Bindungen umstellen (seit 3.62.0).

Einstieg ist das Zertifikatsinventar: Es fragt beim Hochladen oder Ersetzen nach dem Rollout,
hält die PKCS#12-Datei im Arbeitsspeicher (``keyhold``) und leitet hierher. Zur Wahl stehen die
IIS-Bindungen, die laut letzter Abfrage das abzulösende Zertifikat tragen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import fielderrors
from ...config import CERTIFICATES_APP
from ...keyhold import HOLD, HeldKey, fingerprint_key
from ...repository import Session
from ...security import tokens_equal
from ...systems.models import IisBinding, SystemRecord
from ...ui.kit import SessionDep, client_ip, require_write, sees
from ..certdeploy import MAX_BINDINGS, STORE, Binding, Rollout, is_thumbprint
from .common import PREFIX
from .context import SoftwareContext
from .install import FIELD_TITLES, MAX_ACCOUNT, MAX_PASSWORD, MAX_SERVERS

URL = "/iis-certificate"
TITLES = {**FIELD_TITLES, "binding": "Bindungen", "old": "Abzulösendes Zertifikat"}
MAX_CHOSEN = MAX_SERVERS * MAX_BINDINGS


@dataclass(frozen=True)
class Row:
    """Eine Bindung zur Wahl."""

    value: str
    system: SystemRecord
    binding: IisBinding


@dataclass(frozen=True)
class RolloutForm:
    bindings: list[str]
    account: str
    password: str = field(repr=False)
    remove_old: bool = False
    restart_sites: bool = False


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


async def rollout_fields(request: Request, session: Session) -> RolloutForm:
    """Gewählte Bindungen, Konto und Passwort nach geprüftem CSRF-Token."""
    async with request.form(max_files=0, max_fields=MAX_CHOSEN + 10) as form:
        if not tokens_equal(_text(form.get("csrf_token")), session.csrf_token):
            raise StarletteHTTPException(status_code=403)
        chosen = [value[:40] for value in form.getlist("binding") if isinstance(value, str)]
        account = _text(form.get("account"))
        password = _text(form.get("password"))
        remove_old = _text(form.get("remove_old")) == "1"
        restart_sites = _text(form.get("restart_sites")) == "1"
    return RolloutForm(
        list(dict.fromkeys(chosen)), account.strip(), password, remove_old, restart_sites
    )


def create_router(ctx: SoftwareContext) -> APIRouter:
    router = APIRouter()
    render = ctx.render
    note = ctx.note

    def bound() -> dict[str, list[Row]]:
        """Je Fingerabdruck die HTTPS-Bindungen im Speicher ``My`` aller Windows-Server."""
        every = ctx.systems.iis_bindings()
        found: dict[str, list[Row]] = {}
        for system in ctx.install_targets():
            for index, binding in enumerate(every.get(system.id, [])):
                if binding.protocol.casefold() != "https" or not is_thumbprint(binding.thumbprint):
                    continue
                if binding.store and binding.store.casefold() != STORE.casefold():
                    continue
                found.setdefault(binding.thumbprint, []).append(
                    Row(f"{system.id}.{index}", system, binding)
                )
        return found

    def labels(found: dict[str, list[Row]]) -> dict[str, str]:
        """Name und Ablauf je gebundenem Fingerabdruck, wie die Server sie gemeldet haben."""
        names: dict[str, str] = {}
        for system_id in {row.system.id for rows in found.values() for row in rows}:
            for cert in ctx.systems.certificates(system_id):
                if cert.thumbprint in found and cert.thumbprint not in names:
                    until = ctx.local_datetime(cert.not_after) if cert.not_after else "unbekannt"
                    names[cert.thumbprint] = f"{cert.subject[:120]} (gültig bis {until})"
        return names

    def params(request: Request) -> tuple[str, str, str]:
        query = request.query_params
        certificate = query.get("certificate", "")
        return (
            fingerprint_key(query.get("cert", "")),
            query.get("old", "").strip().upper()[:40],
            certificate if certificate.isdigit() and len(certificate) <= 18 else "",
        )

    def back_url(request: Request, certificate: str) -> str:
        if not sees(request, CERTIFICATES_APP):
            return ""
        return f"/{CERTIFICATES_APP}/certificates/{certificate}" if certificate else ""

    def page(
        request: Request,
        session: Session,
        held: HeldKey | None,
        *,
        fingerprint: str,
        old: str,
        certificate: str,
        chosen: list[str] | None = None,
        account: str = "",
        remove_old: bool = False,
        restart_sites: bool = False,
        error: fielderrors.FormError | str | None = None,
        status_code: int = 200,
    ) -> Response:
        found = bound()
        names = labels(found)
        if held is not None:
            found.pop(held.thumbprint, None)
            if old not in found:
                old = held.old_thumbprint if held.old_thumbprint in found else ""
        rows = found.get(old, []) if held is not None else []
        if chosen is None:
            chosen = [row.value for row in rows][:MAX_CHOSEN]
        query = {"cert": fingerprint}
        if certificate:
            query["certificate"] = certificate
        return render(
            request,
            "iis_certificate.html",
            session,
            held=held,
            old=old,
            old_choices=[
                (thumb, names.get(thumb, "unbekanntes Zertifikat"), len(items))
                for thumb, items in sorted(
                    found.items(), key=lambda item: names.get(item[0], "~").casefold()
                )
            ],
            rows=rows,
            servers=len({row.system.id for row in rows}),
            chosen=set(chosen),
            account=account or session.user.username,
            remove_old=remove_old,
            restart_sites=restart_sites,
            error=error,
            titles=TITLES,
            query=urlencode(query),
            action_query=urlencode({**query, "old": old} if old else query),
            back=back_url(request, certificate),
            certificate_id=certificate,
            upload_again=(
                f"/{CERTIFICATES_APP}/certificates/{certificate}/rollout"
                if certificate and sees(request, CERTIFICATES_APP)
                else ""
            ),
            max_servers=MAX_SERVERS,
            status_code=status_code,
        )

    @router.get(URL, response_class=HTMLResponse)
    def rollout_form(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fingerprint, old, certificate = params(request)
        held = HOLD.get(session.user.username, fingerprint) if fingerprint else None
        return page(
            request, session, held, fingerprint=fingerprint, old=old, certificate=certificate
        )

    @router.post(URL, response_class=HTMLResponse)
    async def rollout_start(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fingerprint, old, certificate = params(request)
        # Das Passwort verlässt diese Funktion nur in Richtung der Aufträge.
        form = await rollout_fields(request, session)

        def handle() -> Response:
            user = session.user.username
            held = HOLD.get(user, fingerprint) if fingerprint else None

            def again(error: fielderrors.FormError | str, status: int = 400) -> Response:
                return page(
                    request,
                    session,
                    held,
                    fingerprint=fingerprint,
                    old=old,
                    certificate=certificate,
                    chosen=form.bindings,
                    account=form.account,
                    remove_old=form.remove_old,
                    restart_sites=form.restart_sites,
                    error=error,
                    status_code=status,
                )

            if held is None:
                return again("Die Datei liegt nicht mehr vor. Bitte erneut hochladen.", 409)
            rows = {row.value: row for row in bound().get(old, [])} if old else {}
            if not rows or old == held.thumbprint:
                return again(
                    fielderrors.FormError.one("old", "Bitte das abzulösende Zertifikat wählen.")
                )
            picked = [rows[value] for value in form.bindings if value in rows]
            if not picked or len(picked) != len(form.bindings):
                return again(
                    fielderrors.FormError.one("binding", "Bitte mindestens eine Bindung wählen.")
                )
            per_server: dict[int, list[Binding]] = {}
            servers: dict[int, str] = {}
            for row in picked:
                servers[row.system.id] = row.system.name
                per_server.setdefault(row.system.id, []).append(
                    Binding(row.binding.site, row.binding.binding)
                )
            if len(servers) > MAX_SERVERS:
                return again(
                    fielderrors.FormError.one(
                        "binding", f"Höchstens {MAX_SERVERS} Server je Start."
                    )
                )
            if any(len(items) > MAX_BINDINGS for items in per_server.values()):
                return again(
                    fielderrors.FormError.one(
                        "binding", f"Höchstens {MAX_BINDINGS} Bindungen je Server und Start."
                    )
                )
            if not form.account or len(form.account) > MAX_ACCOUNT:
                return again(fielderrors.FormError.one("account", "Bitte das Konto angeben."))
            if not form.password or len(form.password) > MAX_PASSWORD:
                return again(fielderrors.FormError.one("password", "Bitte das Passwort eingeben."))
            listed = list(servers.values())
            names = ", ".join(listed[:5])
            if len(listed) > 5:
                names += f" und {len(listed) - 5} weiteren"
            label = held.common_name or held.thumbprint
            rollout = Rollout(
                pfx=held.data,
                pfx_password=held.password,
                thumbprint=held.thumbprint,
                old_thumbprint=old,
                label=label,
                remove_old=form.remove_old,
                restart_sites=form.restart_sites,
            )
            extra = "".join(f", {option}" for option in rollout.options)
            job_ids, busy = ctx.certificate_rollout.start(
                list(servers.items()),
                per_server,
                rollout,
                actor=user,
                ip=client_ip(request),
                account=form.account,
                password=form.password,
                on_queued=lambda: note(
                    request,
                    session,
                    "Zertifikat-Rollout starten",
                    f"{label} auf {names}: {len(picked)} Bindungen{extra} (Konto {form.account})",
                ),
            )
            if busy:
                busy_names = ", ".join(busy[:5]) + (" …" if len(busy) > 5 else "")
                return again(
                    f"Auf diesen Servern wartet oder läuft schon ein Auftrag: {busy_names}", 409
                )
            # Die Datei reist jetzt nur noch in den Aufträgen.
            HOLD.drop(user, fingerprint)
            if len(job_ids) == 1:
                return RedirectResponse(f"{PREFIX}/jobs/{job_ids[0]}", status_code=303)
            return RedirectResponse(f"{PREFIX}/jobs?batch={job_ids[0]}", status_code=303)

        return await run_in_threadpool(handle)

    @router.post(f"{URL}/discard")
    async def rollout_discard(request: Request, session: SessionDep) -> Response:
        """Kein Rollout: die gehaltene Datei sofort verwerfen."""
        require_write(request)
        fingerprint, _old, certificate = params(request)
        async with request.form(max_files=0, max_fields=4) as form:
            if not tokens_equal(_text(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
        if fingerprint:
            HOLD.drop(session.user.username, fingerprint)
        target = back_url(request, certificate) or f"{PREFIX}/"
        return RedirectResponse(target, status_code=303)

    return router
