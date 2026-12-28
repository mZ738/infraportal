"""Lange Formulare: zwei Spalten, „Weitere Angaben“, Speichern-Leiste.

Anlass: Sieben Anlege- und Bearbeitungsformulare waren 1.300 bis 1.850 px
hoch, der Knopf „Anlegen“ stand unter dem sichtbaren Bereich. Sie teilen sich jetzt einen
Baustein: ``.form-grid``, ``form_more`` (``_form.html``), ``.form-bar`` und
``fielderrors.more_open``.

Geprüft wird, was ohne Browser prüfbar ist: der Zustand von „Weitere Angaben“ (zu beim leeren
Anlegen, offen mit Wert, offen mit Fehler), die Reihenfolge der Felder im Quelltext, die
Speichern-Leiste und die Voraussetzung dafür, dass Felder einer Zeile auf gleicher Höhe stehen
(jede Zelle endet mit ihrem Eingabefeld, die Zellen richten sich am unteren Rand aus). Ob die
Felder im Browser tatsächlich fluchten, zeigt nur eine Bildschirmaufnahme.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import utc_now
from infraportal.fielderrors import FormError, more_open
from infraportal.monitoring.receivers import KIND_WEBHOOK
from infraportal.tasks.presets import PresetRepository, TaskPresetInput

from ..conftest import csrf_from, login
from ..tasks.helpers import add_task, as_user, build_world, task_form

SRC = Path(__file__).resolve().parents[2] / "src" / "infraportal"
CLOSED = '<details class="form-more" id="weitere-angaben">'
OPEN = '<details class="form-more" id="weitere-angaben" open>'
BAR = '<div class="actions form-bar">'
VOID = {"input", "br", "hr", "img", "meta", "link"}
CONTROLS = {"input", "select", "textarea"}
FULL_WIDTH = {"fieldset", "p", "details"}


# --- kleines DOM, nur für diese Prüfungen ---------------------------------------------------


@dataclass
class Node:
    tag: str
    attrs: dict[str, str]
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    def walk(self):
        for child in self.children:
            yield child
            yield from child.walk()


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.root = Node("root", {})
        self.current = self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, {key: value or "" for key, value in attrs}, self.current)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_endtag(self, tag: str) -> None:
        node: Node | None = self.current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.current = node.parent


def tree(page: str) -> Node:
    parser = _Tree()
    parser.feed(page)
    return parser.root


def check_layout(page: str) -> None:
    """Zustand unabhängig: Raster vorhanden, jede Zelle endet mit ihrem Feld, Leiste am Ende."""
    root = tree(page)
    grids = [node for node in root.walk() if "form-grid" in node.classes]
    assert grids
    for grid in grids:
        for cell in grid.children:
            if cell.tag in FULL_WIDTH or "form-full" in cell.classes:
                continue
            if cell.tag == "input" and cell.attrs.get("type") == "hidden":
                continue
            assert cell.tag == "label" or (cell.tag == "div" and "field" in cell.classes), cell
            # Die Vorschlagsliste (datalist) ist unsichtbar und zählt nicht.
            last = [child for child in cell.children if child.tag != "datalist"][-1]
            assert last.tag in CONTROLS or "combo" in last.classes, (cell.attrs, last.tag)
    # „Weitere Angaben“ gehört zum Formular und steht vor der Speichern-Leiste.
    (more,) = [node for node in root.walk() if "form-more" in node.classes]
    assert more.tag == "details"
    assert more.children[0].tag == "summary"
    assert more.parent is not None
    assert more.parent.tag == "form"
    bars = [node for node in root.walk() if "form-bar" in node.classes]
    assert len(bars) == 1
    assert bars[0].parent is more.parent
    assert more.parent.children.index(more) < more.parent.children.index(bars[0])
    # Reihenfolge nur über den Quelltext, nie über tabindex.
    assert [node for node in more.parent.walk() if "tabindex" in node.attrs] == []


def field_order(page: str, *names: str) -> None:
    """Die Felder stehen in dieser Reihenfolge im Quelltext; „|“ trennt oben von „Weitere“."""
    start = page.index('<div class="form-grid">')
    split = page.index('<details class="form-more"')
    positions = []
    below = False
    for name in names:
        if name == "|":
            below = True
            continue
        found = re.search(rf'\bid="field-{re.escape(name)}"', page)
        assert found, name
        assert (found.start() > split) is below, name
        positions.append(found.start())
    assert positions == sorted(positions)
    assert positions[0] > start


# --- more_open -------------------------------------------------------------------------------


def test_more_open_follows_values_and_errors() -> None:
    empty = {"start_on": "", "tenants": "  ", "kind": "token"}
    assert not more_open(None, empty, ["start_on", "tenants"])
    assert not more_open("Etwas ging schief.", empty, ["start_on", "tenants"])
    assert more_open(None, empty | {"tenants": "100"}, ["start_on", "tenants"])
    # Ein Fehler öffnet auch ohne Wert, ein Fehler an einem anderen Feld nicht.
    assert more_open(FormError.one("start_on", "Kein Datum."), empty, ["start_on"])
    assert not more_open(FormError.one("title", "Fehlt."), empty, ["start_on"])
    # Unbekannte Namen (Erklärkästen ohne Feld) und fehlende Werte zählen nicht.
    assert not more_open(None, empty, ["ref_help", "gibt_es_nicht"])


def test_more_open_knows_groups_defaults_and_objects() -> None:
    @dataclass
    class Values:
        tenants: str = ""
        more: tuple[str, ...] = ()

    # filled beantwortet die Frage für Felder mit Vorgabe; ein Fehler geht trotzdem vor.
    assert not more_open(None, {"kind": "token"}, ["kind"], {"kind": False})
    assert more_open(None, {"kind": ""}, ["kind"], {"kind": True})
    assert more_open(FormError.one("kind", "Unbekannt."), {}, ["kind"], {"kind": False})
    # Eine Zelle aus mehreren Feldern.
    groups = {"deadlines": ["warn_days", "critical_days"], "addresses": ["addr"]}
    assert more_open(None, {"critical_days": "7"}, ["deadlines"], None, groups)
    assert more_open(FormError.one("warn_days", "Keine Zahl."), {}, ["deadlines"], None, groups)
    assert not more_open(None, {"warn_days": ""}, ["deadlines"], None, groups)
    # Zeilen: Der Schlüssel des Fehlers beginnt mit dem Namen und einem Bindestrich.
    assert more_open(
        FormError.one("addr-0-vlan", "1 bis 4094."), Values(), ["addresses"], None, groups
    )
    assert not more_open(FormError.one("address", "Fehlt."), Values(), ["addresses"], None, groups)
    # Werte als Objekt (Server-Formular) statt als Wörterbuch.
    assert more_open(None, Values(tenants="Mandant A"), ["tenants"])
    assert not more_open(None, Values(), ["tenants", "more"])


# --- Stylesheet ------------------------------------------------------------------------------


def test_stylesheet_aligns_cells_and_keeps_the_bar_visible() -> None:
    css = (SRC / "static" / "base.css").read_text(encoding="utf-8")
    block = css[css.index("/* Lange Formulare (Makro form_more") :]
    # Der Baustein steht am Ende der Datei.
    assert block.rstrip().endswith("}")
    grid = re.search(r"\.form-grid \{([^}]*)\}", block)
    assert grid
    # Eine Spalte als Vorgabe; die Zellen einer Zeile schließen unten bündig ab.
    assert "grid-template-columns: minmax(0, 1fr)" in grid[1]
    assert "align-items: end" in grid[1]
    wide = block[block.index("@media (min-width: 960px)") :]
    assert ".form-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in wide
    assert ".form-grid > .form-full, .form-grid > fieldset, .form-grid > p," in block
    assert ".form-grid .grid-2, .form-grid .grid-3 { align-items: end; }" in block
    # Die sichtbare Reihenfolge ist die des Quelltexts.
    assert not re.search(r"(?<![\w-])order\s*:", block)
    assert "grid-auto-flow" not in block
    bar = re.search(r"\.form-bar \{([^}]*)\}", block)
    assert bar
    for part in ("position: sticky", "bottom: 0", "background: var(--surface)", "border-top:"):
        assert part in bar[1]
    assert "html:has(.form-bar) { scroll-padding-bottom: 7rem; }" in block
    # Sammel-Zuordnung (.bar-line): bis 720 px eine Zeile, Beschriftung nur für Screenreader.
    assert ".bar-short { display: none; }" in css
    narrow = css[css.index(".form-bar.bar-line { display: flex;") :]
    narrow = narrow[: narrow.index("\n}\n")]
    before = css[: css.index(".form-bar.bar-line { display: flex;")]
    assert before.rstrip().endswith("@media (max-width: 720px) {")
    assert ".form-bar.bar-line label { flex: 1 1 4.5rem; min-width: 0; margin: 0; }" in narrow
    # Speichern-Leiste bis 720 px: Knöpfe in einer Zeile, langer Knopftext mit Kurzform.
    line = css[css.index("@media (max-width: 720px) {\n  .form-bar .bar-label {") :]
    line = line[: line.index("\n}\n")]
    hidden = re.search(r"\.form-bar \.bar-label \{([^}]*)\}", line)
    assert hidden is not None
    for rule in ("position: absolute;", "width: 1px;", "clip-path: inset(50%);"):
        assert rule in hidden.group(1), rule
    assert ".form-bar .bar-short { display: inline; }" in line
    bar_rule = (
        ".actions.form-bar { display: flex; flex-wrap: nowrap; align-items: center; gap: 6px; }"
    )
    assert bar_rule in line
    assert ".actions.form-bar > * { flex: 0 1 auto; min-width: 0; }" in line
    buttons = re.search(r"\.actions\.form-bar \.button \{([^}]*)\}", line)
    assert buttons is not None
    for rule in ("white-space: nowrap;", "text-overflow: ellipsis;", "max-width: 100%;"):
        assert rule in buttons.group(1), rule
    # Breiter bleibt die Beschriftung über dem Feld; der Platzhalter ist dort nicht zu sehen.
    wide = css[css.index("@media (min-width: 721px) {\n  .form-bar.bar-line") :]
    assert ".form-bar.bar-line ::placeholder { color: transparent; }" in wide[: wide.index("\n}\n")]
    # Die Vorschlagsliste eines Auswahlfelds liegt über der Leiste.
    app = (SRC / "static" / "app.css").read_text(encoding="utf-8")
    combo = re.search(r"\.combo-list \{[^}]*z-index: (\d+)", app)
    layer = re.search(r"z-index: (\d+)", bar[1])
    assert combo
    assert layer
    assert int(combo[1]) > int(layer[1])


def test_each_form_names_its_fields_in_one_place() -> None:
    for path in (
        "tasks/templates/task_form.html",
        "tasks/templates/preset_task_form.html",
        "licenses/templates/license_form.html",
        "licenses/templates/credential_form.html",
        "monitoring/templates/receiver_form.html",
        "templates/server_form.html",
    ):
        text = (SRC / path).read_text(encoding="utf-8")
        top = re.findall(r"\{% set form_top = \[(.*?)\] %\}", text)
        rare = re.findall(r"\{% set form_rare = \[(.*?)\] %\}", text)
        assert len(top) == 1, path
        assert len(rare) == 1, path
        listed = re.findall(r'"([a-z_]+)"', top[0] + "," + rare[0])
        known = re.findall(r'\{%- (?:if|elif) name == "([a-z_]+)" %\}', text)
        # Jedes Feld steht in genau einer der beiden Listen.
        assert sorted(listed) == sorted(known), path
        assert len(set(listed)) == len(listed), path
        assert "more_open(error, values, form_rare, form_filled, form_groups)" in text, path
        assert 'class="actions form-bar"' in text, path


# --- Aufgaben --------------------------------------------------------------------------------


def test_task_form(client: TestClient, settings: Settings) -> None:
    world = build_world(settings)
    token = as_user(client, "anna")
    page = client.get("/tasks/new").text
    assert CLOSED in page
    assert BAR in page
    check_layout(page)
    field_order(
        page,
        "title",
        "team",
        "assignee",
        "status",
        "waiting_for",
        "due_on",
        "priority",
        "description",
        "|",
        "contributors",
        "start_on",
        "recurrence",
        "tenants",
    )
    assert '<section class="card form-card form-wide">' in page
    # Ein Fehler oben lässt „Weitere Angaben“ zu.
    bad = client.post("/tasks/new", data=task_form(token, title=""))
    assert bad.status_code == 400
    assert CLOSED in bad.text
    assert 'href="#field-title"' in bad.text
    # Ein Fehler in „Weitere Angaben“ öffnet sie; die Meldung steht im offenen Bereich.
    bad = client.post("/tasks/new", data=task_form(token, start_on="kein Datum"))
    assert bad.status_code == 400
    assert bad.text.index(OPEN) < bad.text.index('id="field-start_on-error"')
    assert 'href="#field-start_on"' in bad.text
    check_layout(bad.text)
    # Bearbeiten: offen, sobald dort ein Wert steht.
    plain = add_task(world, "Ohne Weiteres", assignee_id=world.ids["anna"])
    assert CLOSED in client.get(f"/tasks/{plain}/edit").text
    for extra in (
        {"start_on": date(2026, 12, 1)},
        {"tenants": "100"},
        {"recurrence": "woechentlich", "due_on": date(2027, 1, 4)},
        {"contributor_ids": (world.ids["carla"],)},
    ):
        task = add_task(world, "Mit Wert", assignee_id=world.ids["anna"], **extra)
        page = client.get(f"/tasks/{task}/edit").text
        assert OPEN in page, extra
        assert BAR in page
        check_layout(page)


def test_task_preset_form(client: TestClient, settings: Settings) -> None:
    world = build_world(settings)
    token = as_user(client, "anna")
    page = client.get("/tasks/templates/tasks/new").text
    assert CLOSED in page
    assert BAR in page
    check_layout(page)
    field_order(
        page,
        "name",
        "team",
        "title",
        "priority",
        "due_days",
        "checklist",
        "description",
        "|",
        "recurrence",
        "tenants",
    )
    form = {
        "csrf_token": token,
        "name": "",
        "team": "Betrieb",
        "title": "",
        "description": "",
        "priority": "normal",
        "tenants": "",
        "recurrence": "",
        "due_days": "",
        "checklist": "",
    }
    bad = client.post("/tasks/templates/tasks/new", data=form)
    assert bad.status_code == 400
    assert CLOSED in bad.text
    # Wiederholung ohne Fälligkeit: Der Fehler steht oben, der Wert in „Weitere Angaben“.
    bad = client.post(
        "/tasks/templates/tasks/new", data={**form, "name": "Woche", "recurrence": "woechentlich"}
    )
    assert bad.status_code == 400
    assert OPEN in bad.text
    assert 'href="#field-due_days"' in bad.text
    check_layout(bad.text)
    presets = PresetRepository(world.database)
    data = TaskPresetInput(team="Betrieb", name="Mit Mandant", tenants="100")
    preset = presets.save_task(None, data, actor="admin", now=utc_now())
    assert OPEN in client.get(f"/tasks/templates/tasks/{preset}/edit").text
    plain = presets.save_task(
        None, TaskPresetInput(team="Betrieb", name="Schlicht"), actor="admin", now=utc_now()
    )
    assert CLOSED in client.get(f"/tasks/templates/tasks/{plain}/edit").text


# --- Lizenzen --------------------------------------------------------------------------------


def _license(client: TestClient, **fields: str) -> dict[str, str]:
    data = {
        "csrf_token": csrf_from(client.get("/account").text),
        "product": "Editor Pro",
        "vendor": "",
        "kind": "subscription",
        "purchased": "",
        "used": "",
        "starts_on": "",
        "ends_on": "",
        "contract": "",
        "notice": "",
        "responsible": "",
        "team": "Betrieb",
        "note": "",
        "warn_days": "",
        "critical_days": "",
        "systems": "",
    }
    data.update(fields)
    return data


def test_license_form(client: TestClient) -> None:
    login(client)
    page = client.get("/licenses/licenses/new").text
    assert CLOSED in page
    assert BAR in page
    check_layout(page)
    field_order(
        page,
        "product",
        "vendor",
        "kind",
        "team",
        "purchased",
        "used",
        "starts_on",
        "ends_on",
        "responsible",
        "systems",
        "note",
        "|",
        "license_number",
        "contract",
        "notice",
        "tenants",
        "pool",
        "warn_days",
        "critical_days",
    )
    bad = client.post("/licenses/licenses/new", data=_license(client, product=""))
    assert bad.status_code == 400
    assert CLOSED in bad.text
    # Fehler an einer eigenen Frist (Zelle aus zwei Feldern).
    bad = client.post("/licenses/licenses/new", data=_license(client, warn_days="viele"))
    assert bad.status_code == 400
    assert bad.text.index(OPEN) < bad.text.index('id="field-warn_days-error"')
    check_layout(bad.text)
    saved = client.post("/licenses/licenses/new", data=_license(client), follow_redirects=False)
    assert saved.status_code == 303
    assert CLOSED in client.get("/licenses/licenses/1").text
    saved = client.post(
        "/licenses/licenses/new",
        data=_license(client, product="Mit Vertrag", contract="V-123"),
        follow_redirects=False,
    )
    assert saved.status_code == 303
    page = client.get("/licenses/licenses/2").text
    assert OPEN in page
    assert BAR in page
    check_layout(page)


def test_credential_form(client: TestClient) -> None:
    login(client)
    page = client.get("/licenses/credentials/new").text
    assert CLOSED in page
    assert BAR in page
    check_layout(page)
    field_order(
        page,
        "name",
        "kind",
        "service",
        "expires_on",
        "owner",
        "team",
        "note",
        "|",
        "systems",
        "warn_days",
        "critical_days",
    )

    def form(**fields: str) -> dict[str, str]:
        data = {
            "csrf_token": csrf_from(client.get("/account").text),
            "name": "Dienstkonto",
            "kind": "token",
            "service": "",
            "owner": "",
            "expires_on": "",
            "team": "Betrieb",
            "note": "",
            "warn_days": "",
            "critical_days": "",
            "systems": "",
        }
        data.update(fields)
        return data

    bad = client.post("/licenses/credentials/new", data=form(name=""))
    assert bad.status_code == 400
    assert CLOSED in bad.text
    bad = client.post("/licenses/credentials/new", data=form(critical_days="bald"))
    assert bad.status_code == 400
    assert bad.text.index(OPEN) < bad.text.index('id="field-critical_days-error"')
    saved = client.post("/licenses/credentials/new", data=form(), follow_redirects=False)
    assert saved.status_code == 303
    assert CLOSED in client.get("/licenses/credentials/1").text
    saved = client.post(
        "/licenses/credentials/new",
        data=form(name="Mit Frist", warn_days="60", critical_days="20"),
        follow_redirects=False,
    )
    assert saved.status_code == 303
    page = client.get("/licenses/credentials/2").text
    assert OPEN in page
    check_layout(page)


# --- Server (Server / Systeme und Firewall-Management teilen sich die Vorlage) ---------------


def test_server_form(client: TestClient) -> None:
    login(client)
    page = client.get("/systems/servers/new").text
    assert CLOSED in page
    assert BAR in page
    check_layout(page)
    field_order(
        page,
        "name",
        "ip_address",
        "network",
        "vlan",
        "team",
        "environment",
        "applications",
        "products",
        "description",
        "|",
        "addr-0-ip_address",
        "tenants",
    )

    def form(**fields: str) -> dict[str, str]:
        data = {
            "csrf_token": csrf_from(page),
            "name": "web01.firma.example",
            "ip_address": "192.0.2.10",
            "team": "Betrieb",
        }
        data.update(fields)
        return data

    bad = client.post("/systems/servers/new", data=form(ip_address=""))
    assert bad.status_code == 400
    assert CLOSED in bad.text
    # Fehler in einer weiteren Adresse: Der Schlüssel heißt addr-<Zeile>-<Feld>.
    bad = client.post(
        "/systems/servers/new",
        data=form(**{"addr-0-ip_address": "192.0.2.20", "addr-0-vlan": "9999"}),
    )
    assert bad.status_code == 400
    assert bad.text.index(OPEN) < bad.text.index('id="field-addr-0-vlan-error"')
    check_layout(bad.text)
    saved = client.post("/systems/servers/new", data=form(), follow_redirects=False)
    assert saved.status_code == 303
    edit = client.get("/systems/servers/1/edit").text
    assert CLOSED in edit
    assert BAR in edit
    saved = client.post(
        "/systems/servers/1/edit",
        data=form(**{"addr-0-ip_address": "192.0.2.20"}),
        follow_redirects=False,
    )
    assert saved.status_code == 303
    edit = client.get("/systems/servers/1/edit").text
    assert OPEN in edit
    check_layout(edit)


# --- Monitoring ------------------------------------------------------------------------------


def test_receiver_form(client: TestClient) -> None:
    login(client)
    page = client.get("/monitoring/receivers/new").text
    assert CLOSED in page
    assert BAR in page
    check_layout(page)
    field_order(page, "name", "kind", "address", "url", "min_severity", "|", "token")
    assert '<section class="card form-wide">' in page
    token = csrf_from(page)
    bad = client.post(
        "/monitoring/receivers/new",
        data={"csrf_token": token, "name": "Mail", "kind": "email", "address": "kaputt"},
    )
    assert bad.status_code == 400
    assert CLOSED in bad.text
    check_layout(bad.text)
    hook = {
        "csrf_token": token,
        "name": "Hook",
        "kind": KIND_WEBHOOK,
        "url": "https://hooks.firma.example/alarm",
        "min_severity": "warning",
        "enabled": "1",
    }
    saved = client.post("/monitoring/receivers/new", data=hook, follow_redirects=False)
    assert saved.status_code == 303
    assert CLOSED in client.get("/monitoring/receivers/1").text
    # Das Token kommt nie zurück in die Seite; dass es eines gibt, öffnet den Bereich.
    saved = client.post(
        "/monitoring/receivers/new",
        data={**hook, "name": "Mit Token", "token": "geheim-123"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    page = client.get("/monitoring/receivers/2").text
    assert OPEN in page
    assert "geheim-123" not in page
    assert "Token entfernen" in page
    check_layout(page)
    saved = client.post(
        "/monitoring/receivers/new",
        data={**hook, "name": "Mit Lebenszeichen", "watchdog": "1"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert OPEN in client.get("/monitoring/receivers/3").text
