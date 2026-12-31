"""Dokumentation: Dienste, Vorlagen, gemeinsame Helfer und die Router."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import teamscope
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import DOCS_APP, Settings
from ...db import Database, to_db_timestamp, utc_now
from ...drawio import DRAWING_SUFFIX, find_drawio
from ...followups import MISSING_DAYS, Followups, Gone
from ...repository import Session
from ...shared import keep
from ...tasklinks import targets_for
from ...ui.kit import install_error_page, install_security, make_templates, page_context
from ..codewatch import CodeTaskBridge, CodeWatch
from ..drawing_text import drawing_text
from ..export import write_zip
from ..extract import SOURCE_SCAN, Extracted, extract, fold, pdf_reader
from ..files import SmbFiles, files_for
from ..gaps import InventorySource
from ..notify import Notice, Send, deliver
from ..ocr import ImageRepository, Recognized, describe, find, recognize
from ..readability import RULES_VERSION, Facts, content_findings, dump, facts_of
from ..repository import STATUS_TITLES, Doc, DocRepository, Person, is_document
from ..review import ReviewService, TaskBridge
from ..scan import (
    MAX_SCAN_PAGES,
    SCAN_VERSION,
    Scanned,
    as_extracted,
    judged,
    read_pdf,
    scan_state,
)
from ..store import (
    IMAGE_SUFFIXES,
    MAX_IMAGE_BYTES,
    MAX_INDEX_ENTRIES,
    MAX_UPLOAD_BYTES,
    TEMPLATES_DIR,
    Entry,
    NotFoundError,
    Store,
    StoreError,
    clean,
)
from ..wordview import WordCache
from ..workflow import WorkflowRepository
from . import (
    care,
    changes,
    drawings,
    edit,
    export,
    file_upload,
    image_upload,
    meta,
    pages,
    photos,
    products,
)
from .common import (
    _FLASH,
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    DOCS_CSP,
    EXPORT_STALE_DAYS,
    INDEX_PAGE_BYTES,
    INDEX_PER_PAGE,
    OCR_PER_RUN,
    PREFIX,
    SCAN_PAGES_PER_RUN,
    SCAN_PDFS_PER_RUN,
    SYNC_SECONDS,
    href,
    logger,
)
from .context import DocsContext, ExportState


class DocTasks(TaskBridge, CodeTaskBridge, Protocol):
    """Aufgaben zur fälligen Prüfung und zu geänderten Dateien im Git."""


def create_app(
    settings: Settings,
    database: Database,
    *,
    server_products: Callable[[], list[tuple[str, str]]],
    audit: AuditLog | None = None,
    task_backlinks: Callable[..., object] | None = None,
    task_bridge: DocTasks | None = None,
    send: Send | None = None,
    followups: Followups | None = None,
    inventory: InventorySource | None = None,
) -> FastAPI:
    """``server_products`` liefert je Server (Sachgebiet, Produkte) für die Seiten je Produkt;
    die Abfrage gehört dem Firewall-Management und kommt von der Oberfläche des Portals.
    ``task_bridge`` legt die Aufgabe zur fälligen Prüfung an (nur mit der Anwendung
    Aufgaben); ``send`` stellt einer Person eine Nachricht zu (nur mit Monitoring). Ohne
    beides zeigt die Anwendung dasselbe auf ihren Seiten. ``inventory`` liefert die Server für
    die Doku-Lücken der Pflegeliste."""
    # Ein Konto für die Freigabe gilt für den Ordner der Dokumente und den des Exports.
    smb_files = (
        SmbFiles(settings.docs_share_user, settings.docs_share_password)
        if settings.docs_share_user
        else None
    )
    store = Store(settings.docs_root, files_for(settings.docs_root, smb_files))
    repository = DocRepository(database)
    app = FastAPI(title="Dokumentation", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.repository = repository
    flow = WorkflowRepository(database)
    code = CodeWatch(database, task_bridge)
    review = ReviewService(repository, task_bridge, code)
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        task_backlinks=task_backlinks,
    )
    templates.env.globals["status_titles"] = STATUS_TITLES
    templates.env.globals["max_image_bytes"] = MAX_IMAGE_BYTES
    templates.env.globals["max_upload_bytes"] = MAX_UPLOAD_BYTES
    templates.env.globals["with_tasks"] = review.with_tasks
    templates.env.filters["day"] = lambda value: value.strftime("%d.%m.%Y") if value else ""
    templates.env.globals["doc_href"] = lambda rel, page="view": href(
        tuple(rel.split("/")) if rel else (), page
    )
    drawio = find_drawio()
    templates.env.globals["drawio"] = drawio.version if drawio else ""
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES, csp=DOCS_CSP)

    app_titles = {target.id: target.title for target in settings.apps}

    def allowed(session: Session | None) -> Callable[[str], bool]:
        if session is None:
            return lambda app_id: False
        user = session.user
        return lambda app_id: settings.is_enabled(app_id) and user.can_use(app_id)

    def teams() -> list[str]:
        if not store.reachable():
            return []
        return [team for team in store.teams() if teamscope.allows(team)]

    def locate(raw: str) -> tuple[str, ...]:
        try:
            parts = clean(raw)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        # Der oberste Ordner ist das Sachgebiet: Ein fremdes gibt es für diesen Benutzer nicht.
        if not parts or not teamscope.allows(parts[0]):
            raise StarletteHTTPException(status_code=404)
        return parts

    def render(
        request: Request,
        name: str,
        session: Session | None,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, _FLASH),
                "ref_targets": [
                    (target.prefix, target.label, app_titles.get(target.app, target.app))
                    for target in targets_for(allowed(session))
                ],
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        logger.info("%s: %s von %s", action, target, session.user.username)
        audit_note(request, audit, session.user.username, action, target=target)

    synced: dict[str, float] = {}
    guard = threading.Lock()

    def sync(team: str, force: bool = False) -> None:
        key = team.casefold()
        with guard:
            if not force and time.monotonic() - synced.get(key, -SYNC_SECONDS) < SYNC_SECONDS:
                return
            synced[key] = time.monotonic()

        def parts_of(entry: Entry) -> tuple[str, ...]:
            return tuple(entry.rel.split("/"))

        def text(entry: Entry) -> str | None:
            try:
                return store.read(parts_of(entry)).text
            except StoreError:
                return None

        try:
            files = store.files(team, is_document)
        except StoreError:
            return
        # Vorlagen sind keine Dokumente: keine Nummer, keine Pflichtangaben.
        marker = f"{team}/{TEMPLATES_DIR}/".casefold()
        files = [entry for entry in files if not entry.rel.casefold().startswith(marker)]
        repository.sync(
            team, files, lambda entry: store.file_digest(parts_of(entry)), text, utc_now()
        )
        index(INDEX_PER_PAGE, INDEX_PAGE_BYTES)

    pdf = pdf_reader()

    def keep_text(doc: Doc, found: Extracted, facts: Facts) -> None:
        """Legt Text und Befunde „maschinenlesbar“ zu diesem Stand der Datei ab."""
        repository.set_text(
            doc, found.source, found.text, fold(found.text), found.problem, utc_now()
        )
        repository.set_readability(
            doc, RULES_VERSION, dump(content_findings(found, facts)), utc_now()
        )

    def index(limit: int, max_bytes: int | None = None) -> int:
        """Liest den Text geänderter Dokumente für die Suche nach und prüft dabei, ob sie
        für Maschinen lesbar sind (``readability``); liefert, wie viele. Die Texterkennung
        läuft hier nie: Gescannte Seiten liest nur ``scan_job``."""
        done = 0
        with teamscope.unrestricted():
            pending = repository.pending_texts(limit, RULES_VERSION)
            for doc in pending:
                if max_bytes is not None and doc.size > max_bytes:
                    continue
                state = repository.scan_of(doc)
                kept = repository.text_of(doc) if state and state.recognized else None
                if state and kept and kept[2] == SOURCE_SCAN:
                    # Nur die Regeln sind neu: Der erkannte Text dieses Stands bleibt.
                    found = Extracted(SOURCE_SCAN, kept[0], pages=state.pages)
                    facts = Facts()
                else:
                    try:
                        with store.local_file(doc.parts) as path:
                            found = extract(path, doc.parts[-1], pdf)
                            facts = facts_of(path, found)
                    except (StoreError, OSError):
                        continue
                keep_text(doc, *judged(found, facts, state))
                done += 1
        return done

    app.state.index = index

    images = ImageRepository(database)
    engine = find(settings.docs_tesseract, settings.docs_ocr_languages)
    templates.env.globals["ocr_ready"] = engine is not None
    templates.env.globals["ocr_way"] = describe(engine)
    logger.info("Texterkennung: %s", describe(engine))

    def read_image(parts: tuple[str, ...]) -> str:
        """Liest den Text eines Bildes und legt ihn ab; liefert das Problem oder leer. Eine
        Zeichnung bringt ihren Text mit; ohne ihn erkennt ihn die Texterkennung wie im Foto."""
        try:
            entry = store.entry(parts)
            with store.local_file(parts) as path:
                drawn = parts[-1].lower().endswith(DRAWING_SUFFIX)
                labels = drawing_text(path.read_bytes()) if drawn else ""
                if labels:
                    result = Recognized(labels)
                elif engine is None:
                    result = Recognized("", "kein Text in der Zeichnung")
                else:
                    result = recognize(engine, path)
        except (StoreError, OSError):
            return "Die Datei gibt es nicht."
        images.put(parts[0], "/".join(parts), entry.size, entry.modified, result, utc_now())
        return result.problem

    def ocr_job(limit: int = OCR_PER_RUN) -> int:
        """Liest neue und geänderte Bilder; liefert, wie viele. Ohne Texterkennung nur
        Zeichnungen."""
        wanted = IMAGE_SUFFIXES if engine is not None else DRAWING_SUFFIX
        done = 0
        with teamscope.unrestricted():
            for team in store.teams():
                try:
                    files = store.files(team, lambda name: name.lower().endswith(wanted))
                except StoreError:
                    continue
                known = images.known(team)
                for entry in files:
                    stand = (
                        entry.size,
                        to_db_timestamp(entry.modified) if entry.modified else None,
                    )
                    if known.get(entry.rel.casefold()) == stand:
                        continue
                    if done >= limit:
                        break
                    read_image(tuple(entry.rel.split("/")))
                    done += 1
                if engine is not None:
                    images.prune(team, {entry.rel.casefold() for entry in files})
        return done

    app.state.ocr_job = ocr_job

    def scan_job(limit: int = SCAN_PAGES_PER_RUN) -> int:
        """Sieht neue und geänderte PDF auf gescannte Seiten durch und erkennt deren Text
        (``scan``); liefert, wie viele PDF. Ohne Texterkennung nichts. Jedes PDF nur einmal
        je Stand der Datei; nach ``limit`` gescannten Seiten folgt der Rest im nächsten Lauf."""
        if engine is None:
            return 0
        done, left = 0, limit
        with teamscope.unrestricted():
            for doc in repository.pending_scans(SCAN_VERSION, SCAN_PDFS_PER_RUN):
                if left <= 0:
                    break
                try:
                    with store.local_file(doc.parts) as path:
                        result = read_pdf(engine, path)
                except (StoreError, OSError):
                    continue  # Freigabe nicht erreichbar: im nächsten Lauf
                except Exception:  # pypdf liest die Datei nicht: Kein PDF hält den Lauf an.
                    result = Scanned("", 0)
                state = scan_state(result)
                repository.set_scan(doc, SCAN_VERSION, state, utc_now())
                left -= min(result.scanned, MAX_SCAN_PAGES)
                done += 1
                if result.scanned:
                    keep_text(doc, *judged(as_extracted(result), Facts(), state))
        return done

    app.state.scan_job = scan_job

    def record(username: str, parts: tuple[str, ...], comment: str) -> Doc | None:
        sync(parts[0], force=True)
        doc = repository.by_path("/".join(parts))
        versions = store.versions(parts)
        if doc is not None and versions:
            repository.note_version(doc.id, versions[0].name, username, comment, utc_now())
        return doc

    def today() -> date:
        return utc_now().astimezone(settings.display_timezone).date()

    def stamp() -> str:
        return utc_now().astimezone(settings.display_timezone).strftime("%d.%m.%Y %H:%M")

    export_dir = settings.docs_export_dir or None
    export_files = files_for(settings.docs_export_dir, smb_files)

    def export_problem() -> str:
        """Warum der tägliche Export nicht laufen kann; leer, wenn er kann."""
        if export_dir is None or store.root is None:
            return ""
        try:
            if export_files.inside(export_dir, store.root):
                return "Der Ordner liegt im Ordner der Dokumente."
        except OSError:
            return "Der Ordner ist nicht erreichbar."
        if not export_files.is_dir(export_dir):
            return "Der Ordner ist nicht erreichbar."
        return ""

    def written(team: str) -> datetime | None:
        if export_dir is None:
            return None
        try:
            seconds = export_files.info(export_files.join(export_dir, f"{team}.zip")).mtime
        except OSError:
            return None
        return datetime.fromtimestamp(seconds, UTC)

    def state_of(team: str) -> tuple[str, str, bool]:
        at = written(team)
        if at is None:
            return team, "", True
        text = at.astimezone(settings.display_timezone).strftime("%d.%m.%Y %H:%M")
        return team, text, (utc_now() - at).days >= EXPORT_STALE_DAYS

    def exports() -> ExportState | None:
        if export_dir is None:
            return None
        return ExportState(
            str(export_dir),
            export_problem(),
            tuple(state_of(team) for team in teams()),
        )

    def export_job(*, force: bool = False) -> int:
        """Schreibt je Sachgebiet das ZIP des Tages; liefert, wie viele geschrieben wurden."""
        if export_dir is None or export_problem():
            return 0
        done = 0
        with teamscope.unrestricted():
            for team in store.teams():
                last = written(team)
                if (
                    not force
                    and last is not None
                    and last.astimezone(settings.display_timezone).date() >= today()
                ):
                    continue
                try:
                    # Über einen Entwurf: Der alte Export bleibt bis zum Ende vollständig.
                    export_files.write_stream(
                        export_files.join(export_dir, f"{team}.zip"),
                        lambda handle, team=team: write_zip(
                            store,
                            (team,),
                            handle,
                            docs=repository.of_team(team),
                            hidden=repository.archived_paths(team),
                            stamp=stamp(),
                        ),
                    )
                    done += 1
                except (OSError, StoreError) as exc:
                    # Der alte Export bleibt liegen; die Pflegeliste zeigt sein Alter.
                    logger.warning("Notfall-Export %s: %s", team, type(exc).__name__)
        return done

    app.state.export_job = export_job

    def code_job() -> int:
        """Nach einem neuen Stand im Git und stündlich: Dokumente, deren verlinkte Datei sich
        geändert hat, zurück auf „ungeprüft“, dazu die Aufgabe."""
        return code.check(today(), utc_now())

    def review_job() -> int:
        """Für den Zeitplan: alle Sachgebiete abgleichen, fällige Aufgaben anlegen."""
        if not store.reachable():
            return 0
        for team in store.teams():
            sync(team, force=True)
        index(MAX_INDEX_ENTRIES)
        export_job()
        ocr_job()
        scan_job()
        lost_job()
        return review.remind(today()) + code_job()

    lost_guard = keep(database.path, "docs.lost", threading.Lock)

    def lost_job() -> int:
        """Seit 3.65.0: Fehlt die Datei eines Dokuments seit ``MISSING_DAYS`` Tagen, bekommen
        die Zuständigen der Dokumente und Notizen, die darauf verweisen, eine Aufgabe."""
        if followups is None:
            return 0
        # Lesen, Anlegen (mit Nachricht) und Merken sind getrennte Schritte. Läuft nach dem
        # Neuaufbau der Anwendung noch der alte Lauf, überspringt dieser: Er wartet nicht, weil
        # unter der Sperre Nachrichten verschickt werden.
        if not lost_guard.acquire(blocking=False):
            return 0
        try:
            made = 0
            now = utc_now()
            for doc in repository.lost(now - timedelta(days=MISSING_DAYS)):
                made += followups.after_missing(
                    Gone("docs", doc.id, doc.title, doc.team), doc.owner_id
                )
                repository.note_lost(doc.id, now)
            return made
        finally:
            lost_guard.release()

    app.state.review_job = review_job
    app.state.code_job = code_job
    app.state.lost_job = lost_job

    def people(team: str) -> list[Person]:
        return [person for person in repository.people(DOCS_APP) if person.fits(team)]

    def announce(user_ids: Sequence[int], notice: Notice) -> BackgroundTask | None:
        if send is None or not user_ids:
            return None
        return BackgroundTask(deliver, send, list(user_ids), notice)

    ctx = DocsContext(
        images=images,
        word=WordCache(),
        read_image=read_image if engine is not None else None,
        stamp=stamp,
        exports=exports,
        today=today,
        flow=flow,
        review=review,
        code=code,
        people=people,
        announce=announce,
        docs=repository,
        sync=sync,
        record=record,
        store=store,
        render=render,
        note=note,
        database=database,
        allowed=allowed,
        locate=locate,
        teams=teams,
        server_products=server_products,
        inventory=inventory,
    )
    app.include_router(edit.create_router(ctx))
    app.include_router(meta.create_router(ctx))
    app.include_router(care.create_router(ctx))
    app.include_router(changes.create_router(ctx))
    app.include_router(export.create_router(ctx))
    app.include_router(photos.create_router(ctx))
    app.include_router(products.create_router(ctx))
    app.include_router(file_upload.create_router(ctx))
    app.include_router(image_upload.create_router(ctx))
    app.include_router(drawings.create_router(ctx, edit.approval_rule(ctx)))
    app.include_router(pages.create_router(ctx))
    return app
