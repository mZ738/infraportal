"""Sammelbearbeitung: ausgewählte Einträge einer Liste auf einmal ändern (seit 3.46.0).

Der Baustein ist für alle Anwendungen gleich:

* Die Liste trägt je Zeile einen Haken (``name="id"``, ``form="bulk"``), einen Kopf-Haken
  „Alle“ (``static/select-all.js``) und darüber die Leiste aus ``_bulk.html``: Feld, Art der
  Änderung (bei Feldern mit mehreren Werten) und Wert. Statt der Haken darf die Leiste „alle
  Treffer des Filters“ wählen; dann kommen die Filter mit, nicht die Nummern.
* :func:`read` liest das Formular (CSRF geprüft), :func:`parse` die gewünschte Änderung,
  :func:`preview` rechnet aus, was sich ändert, was gleich bleibt und was übersprungen wird.
* Die Seite ``bulk_preview.html`` zeigt die Vorschau; erst „Bestätigen“ schreibt. Bestätigt wird
  nur, was so in der Vorschau stand (:attr:`Change.signature`).

Welche Felder es gibt, was übersprungen wird und wie geschrieben wird, entscheidet die Anwendung.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from . import teamscope
from .fielderrors import FormError
from .repository import Session
from .security import tokens_equal
from .team_term import TERM
from .ui.kit import Note, Render, require_write

MODE_ADD = "add"
MODE_REPLACE = "replace"
MODE_REMOVE = "remove"
MODES = {MODE_ADD: "hinzufügen", MODE_REPLACE: "ersetzen durch", MODE_REMOVE: "entfernen"}
"""Art der Änderung bei Feldern mit mehreren Werten (Vorgabe
„hinzufügen“). Felder mit einem Wert werden immer ersetzt."""

MAX_IDS = 5000
"""Höchstens so viele angekreuzte Einträge je Formular; mehr geht über „alle Treffer“."""
MAX_VALUE = 2000
SHOWN = 200
"""So viele Zeilen zeigt die Vorschau; die übrigen zählt sie nur."""
_MAX_AUDIT = 200


@dataclass(frozen=True)
class BulkField:
    """Ein Feld, das die Sammelbearbeitung setzen kann."""

    key: str
    title: str
    multi: bool = False
    """Mehrere Werte mit Komma (Mandant, Anwendungen …): hinzufügen, ersetzen oder entfernen."""
    required: bool = False
    """Pflichtfeld (Sachgebiet): lässt sich nicht leeren."""
    team: bool = False
    """Sachgebiet: Eingeschränkte dürfen nur eigene setzen (teamscope)."""
    choices: Callable[[], Sequence[str]] = lambda: ()
    """Vorschläge für den Wert."""
    hint: str = ""


@dataclass(frozen=True)
class Change:
    """Gewünschte Änderung: Feld, Art und Wert (bei Feldern mit mehreren Werten bereinigt)."""

    field: BulkField
    mode: str
    value: str

    @property
    def signature(self) -> str:
        """Kennung der Änderung; „Bestätigen“ gilt nur für die Änderung aus der Vorschau."""
        raw = "\x1f".join((self.field.key, self.mode, self.value))
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    @property
    def label(self) -> str:
        """Kurz für Vorschau und Änderungsprotokoll, z. B. „Mandant hinzufügen: Mandant A“."""
        shown = self.value or "leer"
        if not self.field.multi:
            return f"{self.field.title}: {shown}"
        return f"{self.field.title} {MODES[self.mode]}: {shown}"

    def apply(self, old: str) -> str:
        """Neuer Wert eines Eintrags aus dem bisherigen."""
        if not self.field.multi or self.mode == MODE_REPLACE:
            return self.value
        values = split(old)
        wanted = split(self.value)
        if self.mode == MODE_ADD:
            known = {value.casefold() for value in values}
            values += [value for value in wanted if value.casefold() not in known]
        else:
            gone = {value.casefold() for value in wanted}
            values = [value for value in values if value.casefold() not in gone]
        return join(values)


@dataclass(frozen=True)
class Item:
    """Ein ausgewählter Eintrag: Nummer, Name, bisheriger Wert und ggf. warum er nicht geht."""

    id: int
    name: str
    old: str
    skip: str = ""
    new: str | None = None
    """Neuer Wert, wenn ihn die Anwendung selbst ausrechnet (Netz und VLAN je Adresse); sonst
    :meth:`Change.apply` auf ``old``."""
    audit: str = ""
    """Name im Änderungsprotokoll, wenn ``name`` dort nicht stehen soll (Titel einer Aufgabe)."""


@dataclass(frozen=True)
class Row:
    id: int
    name: str
    old: str
    new: str
    skip: str = ""
    audit: str = ""

    @property
    def changes(self) -> bool:
        return not self.skip and self.old != self.new


@dataclass(frozen=True)
class Preview:
    change: Change
    rows: tuple[Row, ...] = ()
    total: int = 0

    @property
    def changed(self) -> list[Row]:
        return [row for row in self.rows if row.changes]

    @property
    def skipped(self) -> list[Row]:
        return [row for row in self.rows if row.skip]

    @property
    def unchanged(self) -> int:
        return len(self.rows) - len(self.changed) - len(self.skipped)

    @property
    def shown(self) -> list[Row]:
        """Zeilen der Vorschau: zuerst die, die sich ändern, dann übersprungene."""
        return (self.changed + self.skipped)[:SHOWN]


@dataclass(frozen=True)
class Selection:
    """Was angekreuzt wurde: Nummern oder alle Treffer des mitgeschickten Filters."""

    ids: tuple[int, ...] = ()
    everything: bool = False
    filters: dict[str, str] = field(default_factory=dict)

    def pick(self, rows: Iterable[tuple[int, object]]) -> list[object]:
        """Aus den Treffern des Filters (Nummer, Eintrag) die gewählten, in Listenreihenfolge."""
        if self.everything:
            return [item for _, item in rows]
        chosen = set(self.ids)
        return [item for number, item in rows if number in chosen]

    @property
    def query(self) -> str:
        return urlencode(self.filters)


def split(value: str) -> list[str]:
    """Werte mit Komma, ohne leere und doppelte (Groß-/Kleinschreibung egal)."""
    found: list[str] = []
    seen: set[str] = set()
    for part in value.split(","):
        text = " ".join(part.split())
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            found.append(text)
    return found


def join(values: Iterable[str]) -> str:
    return ", ".join(values)


async def read(
    request: Request, session: Session, filter_names: Sequence[str]
) -> tuple[dict[str, str], Selection]:
    """Formular der Leiste oder der Vorschau nach geprüftem CSRF-Token.

    Liefert die Felder (``field``, ``mode``, ``value``, ``step``, ``signature``) und die Auswahl.
    Die Filter kommen als ``f_<name>``, damit sie nicht mit den Feldern der Leiste kollidieren."""
    async with request.form(max_files=0, max_fields=MAX_IDS + 20) as form:
        token = form.get("csrf_token")
        if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
            raise StarletteHTTPException(status_code=403)

        def text(name: str) -> str:
            value = form.get(name)
            return value if isinstance(value, str) else ""

        values = {name: text(name) for name in ("field", "mode", "value", "step", "signature")}
        filters = {name: text(f"f_{name}")[:200] for name in filter_names}
        ids = []
        for raw in form.getlist("id"):
            if isinstance(raw, str) and raw.isascii() and raw.isdigit() and len(raw) <= 9:
                ids.append(int(raw))
        everything = text("all") == "1"
    return values, Selection(
        tuple(dict.fromkeys(ids)), everything, {k: v for k, v in filters.items() if v}
    )


def parse(values: Mapping[str, str], fields: Sequence[BulkField]) -> Change:
    """Gewünschte Änderung; Fehler am Feld ``field`` oder ``value``."""
    chosen = next((item for item in fields if item.key == values.get("field", "")), None)
    if chosen is None:
        raise FormError.one("field", "Bitte ein Feld wählen")
    mode = values.get("mode", "") if chosen.multi else MODE_REPLACE
    if mode not in MODES:
        mode = MODE_ADD
    raw = values.get("value", "")
    if len(raw) > MAX_VALUE:
        raise FormError.one("value", f"höchstens {MAX_VALUE} Zeichen")
    value = join(split(raw)) if chosen.multi else " ".join(raw.split())
    if not chosen.multi and len(value) > 200:
        raise FormError.one("value", "höchstens 200 Zeichen")
    if not value and (chosen.required or mode != MODE_REPLACE):
        raise FormError.one(
            "value",
            f"{chosen.title} ist Pflicht und lässt sich nicht leeren"
            if chosen.required
            else "Bitte einen Wert angeben",
        )
    if chosen.team and value and not teamscope.allows(value):
        raise FormError.one("value", f"{TERM.one} „{value}“ ist für Sie nicht freigegeben")
    return Change(chosen, mode, value)


def preview(change: Change, items: Iterable[Item]) -> Preview:
    rows = tuple(
        Row(
            item.id,
            item.name,
            item.old,
            item.old if item.skip else item.new if item.new is not None else change.apply(item.old),
            item.skip,
            item.audit,
        )
        for item in items
    )
    return Preview(change, rows, len(rows))


def audit_target(result: Preview) -> str:
    """Ein Eintrag im Änderungsprotokoll je Sammeländerung: Änderung, Zahl, Namen."""
    names = ", ".join(row.audit or row.name for row in result.changed)
    text = f"{result.change.label} ({len(result.changed)}): {names}"
    if result.skipped:
        text += f"; {len(result.skipped)} übersprungen"
    return text if len(text) <= _MAX_AUDIT else text[: _MAX_AUDIT - 1] + "…"


@dataclass(frozen=True)
class BulkList:
    """Eine Liste mit Sammelbearbeitung: was die Anwendung festlegt (seit 3.46.0).

    ``hits`` liefert die Treffer des Filters als (Nummer, Eintrag) in Listenreihenfolge, ``item``
    je Eintrag Name, bisherigen Wert und ggf. den Grund fürs Überspringen, ``write`` schreibt die
    Zeilen, die sich ändern. ``check`` prüft die Änderung als Ganzes (z. B. ob es den Pool gibt)."""

    title: str
    action: str
    back: str
    filters: tuple[str, ...]
    fields: tuple[BulkField, ...]
    hits: Callable[[dict[str, str]], list[tuple[int, object]]]
    item: Callable[[Change, object], Item]
    write: Callable[[Change, list[Row]], None]
    check: Callable[[Change], None] = lambda change: None
    may_write: Callable[[], bool] | None = None
    """Eigene Prüfung des Schreibrechts statt ``require_write``, wo nicht nur die Rolle zählt
    (Leitung in den Aufgaben). Welche Einträge gehen, entscheidet dann ``item``."""


async def run(
    request: Request, session: Session, target: BulkList, render: Render, note: Note
) -> Response:
    """Ablauf einer Sammeländerung: lesen, prüfen, Vorschau zeigen oder nach Bestätigen schreiben.

    Schreibrecht prüft der Aufrufer nicht: das geschieht hier (``require_write`` oder
    ``target.may_write``).

    Nur das Formular wird in der Event-Loop gelesen. Alles danach (Treffer lesen, Vorschau,
    Seite rendern, schreiben, protokollieren) läuft im Threadpool, damit eine große Liste die
    anderen Anfragen nicht aufhält. Was ``target`` an Funktionen mitbringt, läuft also in einem
    Arbeits-Thread."""
    if target.may_write is None:
        require_write(request)
    elif not target.may_write():
        raise StarletteHTTPException(status_code=403)
    values, selection = await read(request, session, target.filters)

    def handle() -> Response:
        chosen = selection.pick(target.hits(selection.filters))
        back = target.back + (f"?{selection.query}" if selection.query else "")

        def page(error: Exception | None, result: Preview | None) -> Response:
            return render(
                request,
                "bulk_preview.html",
                session,
                kind_title=target.title,
                action=target.action,
                back=back,
                fields=target.fields,
                modes=MODES,
                values=values,
                selection=selection,
                count=len(chosen),
                preview=result,
                error=error,
                status_code=400 if error else 200,
            )

        if not chosen:
            return page(FormError.one("field", "Keine Einträge ausgewählt"), None)
        try:
            change = parse(values, target.fields)
            target.check(change)
        except FormError as exc:
            return page(exc, None)
        result = preview(change, (target.item(change, item) for item in chosen))
        if values.get("step") != "apply" or values.get("signature") != change.signature:
            return page(None, result)
        target.write(change, result.changed)
        note(request, session, f"{target.title}: Sammeländerung", audit_target(result))
        joiner = "&" if "?" in back else "?"
        return RedirectResponse(f"{back}{joiner}msg=bulk_saved", status_code=303)

    return await run_in_threadpool(handle)
