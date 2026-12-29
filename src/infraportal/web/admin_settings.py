"""Verwaltung: Einstellungen und Ticket-Vorlagen (die Seite „Anwendungen“: admin_apps.py)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import people
from ..backgrounds import BACKGROUND_THEMES, MAX_BACKGROUND_BYTES, SOURCES, updated_label
from ..config import (
    AD_APP,
    ADCOMPARE_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    SYSTEMS_APP,
)
from ..env import ConfigError
from ..fielderrors import FormError
from ..integrations.azuredevops.client import AzureDevOpsClient, AzureDevOpsError
from ..integrations.azuredevops.template import MAX_TEMPLATE_LENGTH
from ..repository import Session
from ..runtime_settings import (
    ADCOMPARE_TEMPLATE_KEY,
    CERT_TEMPLATE_KEY,
    DEFINITIONS,
    FIREWALL_TEMPLATE_KEY,
    GROUP_AUTO_UPDATE,
    PAGE_CONNECTIONS,
    PAGE_GENERAL,
    PORTAL_PAGES,
    SECRET_KEYS,
    SECRET_TARGETS,
    SETTING_TITLES,
    check_secret,
    decrypt_values,
    group_order,
    ignored_env_keys,
    merged_settings,
    normalize_value,
    page_title,
    secret_box,
    setting_states,
    tab_of,
    visible_definitions,
)
from ..secretstore import SecretError
from ..security import tokens_equal
from . import auto_update
from .common import _SETTINGS_PART_BYTES, _client_ip, logger
from .context import PortalContext
from .settings_notes import ad_tls_warning, group_notes, setting_url
from .ticket_templates import default_template, validate_template

_DEFINITION_BY_KEY = {definition.key: definition for definition in DEFINITIONS}


def _elsewhere(key: str, tab: str) -> str:
    """Wo ein Secret steht, wenn nicht auf dieser Seite (seit 3.54.0: Das Konto der
    Dokumentation steht unter „Anbindungen“, ihre Ordner im Reiter der Anwendung)."""
    definition = _DEFINITION_BY_KEY.get(key)
    if definition is None or tab_of(definition) == tab:
        return ""
    page = page_title(tab_of(definition)) or tab_of(definition)
    return f" (Seite „{page}“, Abschnitt „{definition.group}“)"


_SETTING_KEY = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")


def _with_titles(message: str) -> str:
    """Die Meldung mit den Titeln der Felder statt der Schlüssel aus portal.env (seit 3.72.0).

    Die Gesamtprüfung nennt Schlüssel, weil sie auch beim Start aus portal.env läuft; auf der Seite
    sucht man nach dem Titel. Unbekannte Namen bleiben stehen.
    """

    def title(match: re.Match[str]) -> str:
        known = SETTING_TITLES.get(match.group(0))
        return f"„{known}“" if known else match.group(0)

    return _SETTING_KEY.sub(title, message)


def create_router(ctx: PortalContext, ad_admin_page: Callable[..., Response]) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    host = ctx.host
    audit = ctx.audit
    settings_store = ctx.settings_store
    certificates_app = ctx.certificates_app
    firewall_app = ctx.firewall_app
    admin_session = ctx.admin_session
    render = ctx.render
    read_form = ctx.read_form
    redirect = ctx.redirect
    login_redirect = ctx.login_redirect

    # --- Einstellungen ----------------------------------------------------------------------

    def settings_tab(raw: str) -> str:
        """Seite der Einstellungen: eine eingeschaltete Anwendung oder eine Seite des Portals
        (seit 3.19.0 vier: leer = Allgemein, dazu sicherheit, anbindungen, betrieb)."""
        return raw if raw in settings.enabled_apps or raw in PORTAL_PAGES else ""

    def devops_targets() -> dict[str, tuple[str | None, int | None]]:
        """Projekt und übergeordnetes Ticket je eingeschalteter Anwendung mit Azure-Tickets."""
        targets = {
            CERTIFICATES_APP: (
                settings.certificates.tickets.project,
                settings.certificates.tickets.parent_id,
            ),
            FIREWALL_APP: (settings.firewall_tickets.project, settings.firewall_tickets.parent_id),
            ADCOMPARE_APP: (
                settings.adcompare_tickets.project,
                settings.adcompare_tickets.parent_id,
            ),
        }
        return {
            app_id: target for app_id, target in targets.items() if app_id in settings.enabled_apps
        }

    def tab_url(tab: str, message: str) -> str:
        if tab == AD_APP:
            return f"/admin/adperm?msg={message}"
        query = f"app={tab}&msg={message}" if tab else f"msg={message}"
        return f"/admin/settings?{query}"

    def tab_page(request: Request, session: Session, tab: str, **context: Any) -> Response:
        if tab == AD_APP:
            return ad_admin_page(request, session, **context)
        return settings_page(request, session, tab=tab, **context)

    # Reiter → Ticket-Vorlage. Sie wird nur im Portal bearbeitet.
    template_tabs = {
        CERTIFICATES_APP: CERT_TEMPLATE_KEY,
        FIREWALL_APP: FIREWALL_TEMPLATE_KEY,
        ADCOMPARE_APP: ADCOMPARE_TEMPLATE_KEY,
    }
    template_titles = {
        CERTIFICATES_APP: "Zertifikate",
        FIREWALL_APP: "Firewall-Regeln",
        ADCOMPARE_APP: "Fehlende AD-Gruppen",
    }

    def template_tab_enabled(tab: str) -> bool:
        return (
            (tab == CERTIFICATES_APP and certificates_app is not None)
            or (tab == FIREWALL_APP and firewall_app is not None)
            or (tab == ADCOMPARE_APP and tab in settings.enabled_apps)
        )

    def ticket_template_views(
        tab: str, draft: str | None = None, error: str | None = None
    ) -> list[dict[str, object]]:
        """Die Vorlage des Reiters zum Bearbeiten: gespeichert oder mitgeliefert."""
        if not template_tab_enabled(tab):
            return []
        key = template_tabs[tab]
        stored = settings_store.values().get(key)
        try:
            text = stored if stored is not None else default_template(key)
        except ConfigError as exc:
            text, error = "", error or str(exc)
        return [
            {
                "title": template_titles[tab],
                "text": text if draft is None else draft,
                "custom": stored is not None,
                "error": error,
                "max_length": MAX_TEMPLATE_LENGTH,
            }
        ]

    shown_name = people.names(ctx.database).text

    def background_views() -> list[dict[str, str]]:
        """Je Design die Festlegung für den Abschnitt „Hintergrundbild“ (seit 3.53.0)."""
        return [
            {
                "theme": theme,
                "label": BACKGROUND_THEMES[theme],
                "source": item.source,
                "updated": updated_label(item, shown_name),
            }
            for theme, item in ctx.backgrounds.overview().items()
        ]

    def settings_page(
        request: Request,
        session: Session,
        *,
        error: str | FormError | None = None,
        drafts: Mapping[str, str] | None = None,
        check_result: tuple[str, str] | None = None,
        env_check: Any = None,
        template_draft: str | None = None,
        template_error: str | None = None,
        status_code: int = 200,
        tab: str = "",
    ) -> Response:
        assert host is not None  # noqa: S101 - die Routen gibt es nur mit host
        states = setting_states(host.env, settings_store.values(), settings.enabled_apps)
        # Seit 2.16.0: öffentlicher Teil des SSH-Schlüssels der Inventarisierung.
        ssh_public, ssh_fingerprint = "", ""
        # Seit 3.36.0 steht der Zugang zu Linux-Servern unter „Anbindungen“.
        ssh_here = tab == PAGE_CONNECTIONS and SYSTEMS_APP in settings.enabled_apps
        if ssh_here and settings.inventory.ssh_key:
            from ..integrations.ssh.client import public_key

            try:
                ssh_public, ssh_fingerprint = public_key(settings.inventory.ssh_key)
            except Exception:
                logger.warning("SSH-Schlüssel der Inventarisierung nicht lesbar")
        groups: dict[str, list[object]] = {}
        for state in states:
            if state.definition.group == GROUP_AUTO_UPDATE and not settings.auto_update.available:
                continue  # hier nicht eingerichtet (Docker)
            if tab_of(state.definition) == tab:
                groups.setdefault(state.definition.group, []).append(state)
        # Seiten des Portals nennen ihre Gruppen in fester Reihenfolge.
        wanted = [name for name in group_order(tab) if name in groups]
        ordered = wanted + [name for name in groups if name not in wanted]
        titles = {app.id: app.title for app in settings.apps}
        return render(
            request,
            "admin_settings.html",
            session,
            active="admin",
            groups=[(name, groups[name]) for name in ordered],
            settings_title=page_title(tab) or titles.get(tab, ""),
            portal_page=tab in PORTAL_PAGES,
            notes=group_notes(settings),
            focus=request.query_params.get("focus", ""),
            drafts=drafts or {},
            error=error,
            problem=host.problem,
            # Auf Allgemein und Anbindungen (dort steht der Schalter).
            ad_tls_warning=ad_tls_warning(settings)
            if tab in (PAGE_GENERAL, PAGE_CONNECTIONS)
            else "",
            ad_tls_url=setting_url(PAGE_CONNECTIONS, "AD_TLS_VERIFY"),
            ignored_env=ignored_env_keys(host.env) if not tab else [],
            check_result=check_result,
            env_check=env_check,
            env_file=str(host.env_file) if host.env_file is not None and not tab else None,
            devops_configured=settings.azure_devops is not None
            and (tab == PAGE_CONNECTIONS or tab in devops_targets()),
            ticket_templates=ticket_template_views(tab, template_draft, template_error),
            ssh_key_form=ssh_here,
            ssh_public_key=ssh_public,
            ssh_fingerprint=ssh_fingerprint,
            backgrounds=background_views() if tab == PAGE_GENERAL else [],
            auto_update=auto_update.view(ctx) if tab == PAGE_GENERAL else None,
            background_sources=SOURCES,
            max_background_mb=MAX_BACKGROUND_BYTES // (1024 * 1024),
            tab=tab,
            admin_tab=tab or "allgemein",
            status_code=status_code,
        )

    if host is not None:

        @router.get("/admin/settings", response_class=HTMLResponse)
        def admin_settings(request: Request) -> Response:
            session = admin_session(request)
            if session is None:
                return login_redirect("/admin/settings")
            tab = settings_tab(request.query_params.get("app", ""))
            if tab == AD_APP:
                return redirect("/admin/adperm")
            return settings_page(request, session, tab=tab)

        @router.post("/admin/settings", response_class=HTMLResponse)
        async def admin_settings_save(request: Request) -> Response:
            session = await run_in_threadpool(admin_session, request)
            if session is None:
                return login_redirect("/admin/settings")
            # Je Secret kommt ein Häkchen "entfernen" dazu.
            limit = 2 * len(visible_definitions(settings.enabled_apps)) + 5
            async with request.form(
                max_files=0, max_fields=limit, max_part_size=_SETTINGS_PART_BYTES
            ) as form:
                values = {key: value for key, value in form.items() if isinstance(value, str)}
            if not tokens_equal(values.get("csrf_token"), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            actor, ip = session.user.username, _client_ip(request)
            tab = settings_tab(values.get("app", ""))

            def apply() -> tuple[Response | None, dict[str, str]]:
                box = secret_box(host.env, settings_store)
                raw_stored = settings_store.values()
                stored, _ = decrypt_values(raw_stored, box)
                changes: dict[str, str] = {}  # Klartext, nur für die Prüfung
                to_store: dict[str, str] = {}  # Secrets verschlüsselt
                current_key = ""  # für den Fehler am Feld
                try:
                    for definition in visible_definitions(settings.enabled_apps):
                        key = current_key = definition.key
                        if tab_of(definition) != tab or definition.generated:
                            continue  # nur die Seite, aus der das Formular kommt
                        if definition.kind == "secret":
                            # Leeres Feld: unverändert. Häkchen: entfernen. Sonst neu setzen.
                            if values.get(f"clear__{key}") == "1" and key in raw_stored:
                                changes[key] = to_store[key] = ""
                            elif values.get(key, "").strip():
                                secret = check_secret(values[key])
                                changes[key] = secret
                                to_store[key] = box.encrypt(secret)
                            continue
                        if key not in values:
                            continue
                        value = normalize_value(values[key], definition.kind)
                        if value != stored.get(key, ""):
                            changes[key] = to_store[key] = value
                    for secret_key, targets in SECRET_TARGETS.items():
                        # Neue Adresse, Port oder Verschlüsselung: Das gespeicherte Secret geht
                        # nicht mit, es wird neu eingegeben oder entfernt (seit 2.10.0).
                        moved = [
                            t for t in targets if changes.get(t) and changes[t] != stored.get(t, "")
                        ]
                        if moved and raw_stored.get(secret_key) and secret_key not in changes:
                            current_key = secret_key
                            raise ConfigError(
                                f"{SETTING_TITLES[moved[0]]} ändert sich: Bitte "
                                f"„{SETTING_TITLES[secret_key]}“{_elsewhere(secret_key, tab)} neu "
                                "eingeben oder entfernen. Ein gespeichertes Passwort oder Token "
                                "geht nicht an ein neues Ziel."
                            )
                    current_key = ""
                    candidate = {**stored, **changes}
                    merged_settings(host.env, {k: v for k, v in candidate.items() if v})
                except (ConfigError, SecretError) as exc:
                    audit.record(actor, ip, "Einstellungen ändern", outcome="abgelehnt")
                    # Eingetippte Secrets gehen nie zurück auf die Seite.
                    drafts = {k: v for k, v in values.items() if k not in SECRET_KEYS}
                    field = "" if isinstance(exc, SecretError) else current_key
                    if not field and isinstance(exc, ConfigError):
                        # Fehler der Gesamtprüfung nennen die Einstellung am Anfang der Meldung.
                        named = re.match(r"([A-Z][A-Z0-9_]{2,})\b", str(exc))
                        if named and named.group(1) in values:
                            field = named.group(1)
                    message = _with_titles(str(exc))
                    problem = FormError.one(field, message) if field else message
                    page = tab_page(
                        request, session, tab, error=problem, drafts=drafts, status_code=400
                    )
                    return page, {}
                if to_store:
                    settings_store.replace(to_store, actor)
                    for key, value in changes.items():
                        if key in SECRET_KEYS:
                            shown = "(geändert)" if value else "(entfernt)"
                        else:
                            shown = value
                        audit.record(actor, ip, "Einstellung ändern", target=f"{key}={shown}")
                return None, changes

            page, changes = await run_in_threadpool(apply)
            if page is not None:
                return page
            if not changes:
                return redirect(tab_url(tab, "settings_unchanged"))
            logger.info("Einstellungen durch %s geändert: %s", actor, ", ".join(sorted(changes)))
            try:
                await host.reload()
            except Exception:
                logger.exception("Einstellungen gespeichert, Neuaufbau fehlgeschlagen")
                return redirect(tab_url(tab, "settings_saved_restart"))
            return redirect(tab_url(tab, "settings_saved"))

        @router.post("/admin/settings/ssh-key")
        async def admin_ssh_key(request: Request) -> Response:
            """Neuer SSH-Schlüssel der Inventarisierung (seit 2.16.0); ersetzt den bisherigen."""
            session = await run_in_threadpool(admin_session, request)
            if session is None:
                return login_redirect("/admin/settings")
            async with request.form(max_files=0, max_fields=4) as form:
                token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            actor, ip = session.user.username, _client_ip(request)

            def store() -> None:
                from ..integrations.ssh.client import generate_key

                box = secret_box(host.env, settings_store)
                settings_store.replace({"INVENTORY_SSH_KEY": box.encrypt(generate_key())}, actor)
                audit.record(actor, ip, "Einstellung ändern", target="INVENTORY_SSH_KEY=(erzeugt)")

            await run_in_threadpool(store)
            logger.info("SSH-Schlüssel der Inventarisierung durch %s erzeugt", actor)
            try:
                await host.reload()
            except Exception:
                logger.exception("SSH-Schlüssel gespeichert, Neuaufbau fehlgeschlagen")
                return redirect(tab_url(PAGE_CONNECTIONS, "settings_saved_restart"))
            return redirect(tab_url(PAGE_CONNECTIONS, "ssh_key_created"))

        @router.post("/admin/settings/ticket-template", response_class=HTMLResponse)
        async def admin_ticket_template(request: Request) -> Response:
            """Ticket-Vorlage speichern oder auf die mitgelieferte zurücksetzen."""
            session = await run_in_threadpool(admin_session, request)
            if session is None:
                return login_redirect("/admin/settings")
            form = await read_form(
                request, session.csrf_token, max_part_size=4 * MAX_TEMPLATE_LENGTH
            )
            tab = settings_tab(str(form.get("app", "")))
            if not template_tab_enabled(tab):
                raise StarletteHTTPException(status_code=404)
            key = template_tabs[tab]
            actor, ip = session.user.username, _client_ip(request)
            reset = form.get("action") == "reset"
            # Zeilenenden vereinheitlichen: Der Browser schickt CRLF.
            text = str(form.get("template", "")).replace("\r\n", "\n").strip("\n") + "\n"
            if not reset:
                problem = None
                try:
                    await run_in_threadpool(validate_template, key, text)
                except ConfigError as exc:
                    problem = str(exc)
                if problem is not None:
                    await run_in_threadpool(
                        audit.record,
                        actor,
                        ip,
                        "Ticket-Vorlage ändern",
                        target=tab,
                        outcome="abgelehnt",
                    )
                    return await run_in_threadpool(
                        lambda: settings_page(
                            request,
                            session,
                            tab=tab,
                            template_draft=text,
                            template_error=problem,
                            status_code=400,
                        )
                    )
            is_default = not reset and await run_in_threadpool(
                lambda: validate_template(key, text) == validate_template(key, None)
            )
            if reset or is_default:
                await run_in_threadpool(settings_store.replace, {key: ""}, actor)
            else:
                await run_in_threadpool(settings_store.replace, {key: text}, actor)
            action = "Ticket-Vorlage zurücksetzen" if reset else "Ticket-Vorlage ändern"
            await run_in_threadpool(audit.record, actor, ip, action, target=tab)
            logger.info("%s durch %s: %s", action, actor, tab)
            try:
                await host.reload()
            except Exception:
                logger.exception("Ticket-Vorlage gespeichert, Neuaufbau fehlgeschlagen")
                return redirect(tab_url(tab, "settings_saved_restart"))
            return redirect(tab_url(tab, "template_reset" if reset else "template_saved"))

        @router.post("/admin/settings/env-check", response_class=HTMLResponse)
        async def admin_env_check(request: Request) -> Response:
            """Schritt 1: portal.env lesen und prüfen. Übernimmt nichts."""
            session = await run_in_threadpool(admin_session, request)
            if session is None:
                return login_redirect("/admin/settings")
            await read_form(request, session.csrf_token)
            if host.env_file is None:
                raise StarletteHTTPException(status_code=404)
            check = await run_in_threadpool(host.check_env_file)
            await run_in_threadpool(
                audit.record,
                session.user.username,
                _client_ip(request),
                "Konfiguration prüfen",
                target=", ".join(check.changed) or "keine Änderung",
                outcome="ok" if check.error is None else "Fehler",
            )
            return await run_in_threadpool(lambda: settings_page(request, session, env_check=check))

        @router.post("/admin/settings/env-reload", response_class=HTMLResponse)
        async def admin_env_reload(request: Request) -> Response:
            """Schritt 2: den geprüften Stand von portal.env übernehmen, ohne Neustart."""
            session = await run_in_threadpool(admin_session, request)
            if session is None:
                return login_redirect("/admin/settings")
            form = await read_form(request, session.csrf_token)
            if host.env_file is None:
                raise StarletteHTTPException(status_code=404)
            actor, ip = session.user.username, _client_ip(request)
            try:
                check = await host.reload_env_file(str(form.get("fingerprint", "")))
            except Exception:
                logger.exception("portal.env geprüft, Neuaufbau fehlgeschlagen")
                await run_in_threadpool(
                    audit.record, actor, ip, "Konfiguration neu einlesen", outcome="Fehler"
                )
                return await run_in_threadpool(
                    lambda: settings_page(
                        request,
                        session,
                        error="Neuaufbau fehlgeschlagen, die bisherige Konfiguration gilt weiter. "
                        "Details stehen im Protokoll.",
                        status_code=500,
                    )
                )
            if check.error is not None or not check.can_reload:
                return await run_in_threadpool(
                    lambda: settings_page(request, session, env_check=check, status_code=409)
                )
            await run_in_threadpool(
                audit.record,
                actor,
                ip,
                "Konfiguration neu einlesen",
                target=", ".join(check.changed),
            )
            logger.info("portal.env durch %s neu eingelesen: %s", actor, ", ".join(check.changed))
            return redirect("/admin/settings?msg=env_reloaded")

        @router.post("/admin/settings/azure-check", response_class=HTMLResponse)
        async def admin_azure_check(request: Request) -> Response:
            session = await run_in_threadpool(admin_session, request)
            if session is None:
                return login_redirect("/admin/settings")
            form = await read_form(request, session.csrf_token)
            devops = settings.azure_devops
            tab = settings_tab(str(form.get("app", "")))
            # Von einer Seite des Portals (Anbindungen): nur Adresse und Token prüfen.
            target = "" if tab in PORTAL_PAGES else tab
            if devops is None or (target and target not in devops_targets()):
                raise StarletteHTTPException(status_code=404)
            # Anbindung zentral, Projekt und übergeordnetes Ticket hat jede Anwendung selbst.
            project, parent_id = devops_targets().get(target, (None, None))

            def check() -> tuple[str, str]:
                client = AzureDevOpsClient(devops)
                try:
                    if not target:
                        client.check_connection()
                        return "info", "Verbindung in Ordnung, Adresse und Zugriffstoken gelten."
                    if project is None:
                        return "error", "Für diese Anwendung ist noch kein Projekt eingetragen."
                    client.check_project(project)
                    if parent_id is None:
                        return "info", f"Verbindung in Ordnung, Projekt {project} gefunden."
                    try:
                        client.check_work_item(project, parent_id)
                    except AzureDevOpsError as exc:
                        return "error", f"Projekt {project} gefunden, Ticket {parent_id}: {exc}"
                except AzureDevOpsError as exc:
                    return "error", str(exc)
                return (
                    "info",
                    f"Verbindung in Ordnung, Projekt {project} und Ticket {parent_id} gefunden.",
                )

            result = await run_in_threadpool(check)
            await run_in_threadpool(
                audit.record,
                session.user.username,
                _client_ip(request),
                "Azure DevOps prüfen",
                target=target or "Anbindung",
                outcome="ok" if result[0] == "info" else "Fehler",
            )
            return await run_in_threadpool(
                lambda: settings_page(request, session, check_result=result, tab=tab)
            )

    return router
