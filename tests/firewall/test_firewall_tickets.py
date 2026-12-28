"""Popup "Regeln bearbeiten": gemeinsames Speichern, gemeinsames Ticket, Verlauf, API."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.env import ConfigError
from infraportal.firewall.config import FirewallTicketSettings
from infraportal.firewall.tickets import build_draft, new_port_ranges
from infraportal.firewall.validation import parse_ports
from infraportal.web import create_app

from ..conftest import (
    FakeWorkItems,
    base_env,
    csrf_from,
    hold_pat,
    load_settings_api,
    login,
    use_own_pat,
)

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
AZDO_ENV = {
    "AZDO_URL": "https://devops.example.test/Sammlung",
    "AZDO_PAT": "pat-geheim",
    "BASE_URL": "https://portal.example.test",
    "API_TOKEN": TOKEN,
    "FIREWALL_TICKETS_PROJECT": "Projekt B",
    "FIREWALL_TICKETS_ASSIGNED_TO": "FIRMA\\netz",
    "FIREWALL_TICKETS_PARENT_ID": "77",
    "CERT_TICKETS_PROJECT": "Anderes Projekt",
    "CERT_TICKETS_ASSIGNED_TO": "FIRMA\\zert",
    "CERT_TICKETS_PARENT_ID": "88",
}
LINK = "https://devops.example.test/Sammlung/Projekt%20B/_workitems/edit/"


@pytest.fixture
def fake() -> FakeWorkItems:
    return FakeWorkItems()


@pytest.fixture
def portal(tmp_path: Path, fake: FakeWorkItems) -> Iterator[TestClient]:
    settings = load_settings_api({**base_env(tmp_path), **AZDO_ENV})
    app = create_app(settings, start_scheduler=False, work_items=fake)
    with TestClient(app, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        # Ein Ticket legt nur an, wer ein eigenes Zugriffstoken hinterlegt hat.
        hold_pat(client)
        yield client


def _server(client: TestClient) -> str:
    token = csrf_from(client.get("/systems/servers/new?back=firewall").text)
    created = client.post(
        "/systems/servers/new?back=firewall",
        data={
            "csrf_token": token,
            "name": "web01.example.org",
            "ip_address": "10.99.1.10",
            "network": "10.99.1.0/24",
            "team": "Betrieb",
        },
        follow_redirects=False,
    )
    return created.headers["location"].split("?")[0]


def _row(index: int, peer: str = "10.99.2.0/24", ports: str = "443", **fields: str) -> dict:
    values = {"server_role": "destination", "protocol": "tcp", "peer": peer, "ports": ports}
    values.update(fields)
    return {f"rule-{index}-{name}": value for name, value in values.items()}


@dataclass
class Saved:
    location: str
    status: int
    text: str


def _save(client: TestClient, server: str, *rows: dict, ticket: bool = True) -> Saved:
    page = client.get(server + "/rules/edit")
    data: dict[str, str] = {"csrf_token": csrf_from(page.text)}
    for row in rows:
        data.update(row)
    if ticket:
        data["create_ticket"] = "1"
    response = client.post(server + "/rules/edit", data=data, follow_redirects=False)
    return Saved(response.headers.get("location", ""), response.status_code, response.text)


def _existing(client: TestClient, server: str, index: int) -> dict:
    """Die Felder einer bestehenden Regel, wie sie das Popup absendet."""
    page = client.get(server + "/rules/edit").text
    prefix = f"rule-{index}-"
    fields = dict(re.findall(rf'name="({prefix}[a-z_]+)" value="([^"]*)"', page))
    # Ein Browser sendet einen Haken nur, wenn er gesetzt ist (seit 3.33.0: peer_unknown).
    if f'name="{prefix}peer_unknown" value="1" data-peer-unknown checked' not in page:
        fields.pop(prefix + "peer_unknown", None)
    for name in ("server_role", "protocol"):
        block = page[page.index(f'name="{prefix}{name}"') :]
        fields[prefix + name] = re.search(r'value="([a-z]+)" selected', block).group(1)
    return fields


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ((443, 443), (443, 445), [(444, 445)]),
        ((443, 445), (445, 447), [(446, 447)]),
        ((443, 445), (443, 443), []),
        ((443, 443), (443, 443), []),
        ((100, 200), (50, 300), [(50, 99), (201, 300)]),
        ((443, 443), (8000, 8100), [(8000, 8100)]),
    ],
)
def test_new_port_ranges(old, new, expected) -> None:
    assert new_port_ranges([old], [new]) == expected


def test_new_port_ranges_of_lists() -> None:
    old = parse_ports("22, 443")
    assert new_port_ranges(old, parse_ports("22, 443, 8080")) == [(8080, 8080)]
    assert new_port_ranges(old, parse_ports("22-23, 440-450")) == [
        (23, 23),
        (440, 442),
        (444, 450),
    ]
    assert new_port_ranges(old, parse_ports("443")) == []


def test_port_list_in_rule_and_ticket(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    assert "msg=rules_saved_ticket" in _save(portal, server, _row(0, ports="443, 22")).location
    assert "TCP/22, 443" in fake.drafts[-1].description_html
    page = portal.get(server).text
    assert ">22, 443<" in page
    assert page.count("<tbody>") >= 1

    row = {**_existing(portal, server, 0), "rule-0-ports": "22, 443, 8000-8100"}
    assert "msg=rules_saved_ticket" in _save(portal, server, row).location
    text = fake.drafts[-1].description_html
    assert "<div><b>Protokoll/Neue Ports:</b> TCP/8000-8100</div>" in text
    assert "<div><b>Bisherige Ports:</b> 22, 443</div>" in text

    # Dieselben Ports in anderer Schreibweise sind dieselbe Regel.
    saved = _save(portal, server, _row(1, ports="8000-8100,443,22"))
    assert saved.status == 400
    assert "bereits vorhanden" in saved.text


def test_server_page_has_no_add_form_only_the_button(portal: TestClient) -> None:
    server = _server(portal)
    page = portal.get(server).text
    assert "Regel hinzufügen" not in page
    assert f'href="{server}/rules/edit"' in page
    assert 'name="create_ticket"' not in page
    editor = portal.get(server + "/rules/edit").text
    # Eigene Seite seit 1.24.0, kein Dialog über der Serverseite.
    assert "<h1>Regeln bearbeiten</h1>" in editor
    assert "<dialog" not in editor
    assert "<title>Regeln bearbeiten" in editor
    assert 'name="create_ticket" value="1" checked' in editor
    assert "rule-editor.js" in editor


def test_several_new_rules_in_one_ticket(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    saved = _save(
        portal,
        server,
        _row(
            0,
            tenants="Mandant A",
            description="Web <Zugriff>",
            form_url="https://f.example.test/1",
        ),
        _row(1, peer="10.99.3.5", ports="8000-8100", protocol="udp"),
        _row(2, peer="", ports=""),  # leere Zeile wird ignoriert
    )
    assert saved.status == 303
    assert "msg=rules_saved_ticket" in saved.location
    assert len(fake.drafts) == 1

    draft = fake.drafts[0]
    assert draft.title == "Firewall-Freischaltung web01.example.org: 2 Regel(n)"
    assert draft.project == "Projekt B"
    assert draft.assigned_to == "FIRMA\\netz"
    assert draft.parent_id == 77
    assert draft.due_date is not None
    text = draft.description_html
    assert "<div><b>Server:</b> web01.example.org (10.99.1.10)</div>" in text
    assert f"<div><b>Portal:</b> https://portal.example.test{server}</div>" in text
    assert text.count("<hr>") == 2
    assert "<div><b>Art:</b> neu</div>" in text
    assert "<div><b>Quelle:</b> 10.99.2.0/24</div><div><b>Ziel:</b> 10.99.1.10</div>" in text
    assert "<div><b>Protokoll/Neue Ports:</b> TCP/443</div>" in text
    assert "<div><b>Protokoll/Neue Ports:</b> UDP/8000-8100</div>" in text
    assert "<div><b>Bisherige Ports:</b> —</div>" in text
    assert "<div><b>Zweck:</b> Web &lt;Zugriff&gt;</div>" in text
    assert "<div><b>Formular:</b> https://f.example.test/1</div>" in text

    page = portal.get(server).text
    # Die Nummer steht an beiden Regeln, das Feld Ticket-Nr. bleibt frei.
    assert page.count(f'href="{LINK}5001/"') == 2


def test_only_new_ports_of_a_change(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    _save(portal, server, _row(0, ports="443"))
    row = {**_existing(portal, server, 0), "rule-0-ports": "443-445"}
    saved = _save(portal, server, row, _row(1, peer="10.99.9.9", ports="22"))
    assert "msg=rules_saved_ticket" in saved.location

    text = fake.drafts[-1].description_html
    assert fake.drafts[-1].title == "Firewall-Freischaltung web01.example.org: 2 Regel(n)"
    assert "<div><b>Art:</b> erweitert</div>" in text
    assert "<div><b>Protokoll/Neue Ports:</b> TCP/444-445</div>" in text
    assert "<div><b>Bisherige Ports:</b> 443</div>" in text
    assert "<div><b>Protokoll/Neue Ports:</b> TCP/22</div>" in text

    # Verlauf: Die erste Regel hat jetzt zwei Tickets.
    page = portal.get(server).text
    assert f'href="{LINK}5001/"' in page
    assert page.count(f'href="{LINK}5002/"') == 2


def test_changed_connection_counts_as_new(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    _save(portal, server, _row(0, ports="443"))
    row = {**_existing(portal, server, 0), "rule-0-peer": "10.99.4.4"}
    _save(portal, server, row)
    text = fake.drafts[-1].description_html
    assert "<div><b>Art:</b> neu</div>" in text
    assert "<div><b>Protokoll/Neue Ports:</b> TCP/443</div>" in text


@pytest.mark.parametrize(
    "change",
    [{"rule-0-ports": "443"}, {"rule-0-description": "nur Text"}],
)
def test_no_new_ports_no_ticket(portal: TestClient, fake: FakeWorkItems, change: dict) -> None:
    server = _server(portal)
    _save(portal, server, _row(0, ports="443-445"))
    before = len(fake.drafts)
    saved = _save(portal, server, {**_existing(portal, server, 0), **change})
    assert "msg=rules_saved_no_ports" in saved.location
    assert len(fake.drafts) == before


def test_unchanged_and_switch_off(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    saved = _save(portal, server, _row(0), ticket=False)
    assert "msg=rules_saved" in saved.location
    assert "ticket" not in saved.location
    assert fake.drafts == []
    assert 'href="' + LINK not in portal.get(server).text

    again = _save(portal, server, _existing(portal, server, 0))
    assert "msg=rules_unchanged" in again.location
    assert fake.drafts == []


def test_typed_ticket_reference_means_no_new_ticket(
    portal: TestClient, fake: FakeWorkItems
) -> None:
    server = _server(portal)
    saved = _save(portal, server, _row(0, ticket_reference="OPS-1"))
    assert "msg=rules_saved_no_ports" in saved.location
    assert fake.drafts == []
    # Eine spätere Erweiterung braucht ihr eigenes Ticket, die Ticket-Nr. bleibt.
    row = {**_existing(portal, server, 0), "rule-0-ports": "443-444"}
    assert "msg=rules_saved_ticket" in _save(portal, server, row).location
    assert "TCP/444" in fake.drafts[-1].description_html
    assert "OPS-1" in portal.get(server).text


def test_error_saves_nothing(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    saved = _save(portal, server, _row(0), _row(1, peer="2001:db8::1"))
    assert saved.status == 400
    assert "andere IP-Version" in saved.text
    assert "<title>Fehler: Regeln bearbeiten" in saved.text
    # Die Eingaben bleiben stehen.
    assert 'value="2001:db8::1"' in saved.text
    assert 'value="10.99.2.0/24"' in saved.text
    assert fake.drafts == []
    assert "Noch keine Regeln" in portal.get(server).text


def test_duplicate_in_one_save_rolls_back(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    saved = _save(portal, server, _row(0), _row(1))
    assert saved.status == 400
    assert "bereits vorhanden" in saved.text
    assert "Noch keine Regeln" in portal.get(server).text
    assert fake.drafts == []


def test_concurrent_change_is_rejected(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    _save(portal, server, _row(0))
    stale = {**_existing(portal, server, 0), "rule-0-stamp": "2000-01-01T00:00:00Z"}
    saved = _save(portal, server, stale)
    assert saved.status == 400
    assert "inzwischen von jemand anderem" in saved.text


def test_failed_ticket_keeps_rules_and_can_be_retried(
    portal: TestClient, fake: FakeWorkItems
) -> None:
    server = _server(portal)
    fake.fail_on = "Firewall-Freischaltung"
    saved = _save(portal, server, _row(0))
    assert "msg=rules_saved_ticket_failed" in saved.location

    page = portal.get(server).text
    assert "10.99.2.0/24" in page
    assert "Ticket noch nicht angelegt" in page
    assert "TCP/443" in page
    retry = re.search(r'action="([^"]+/retry)"', page).group(1)
    token = csrf_from(page)

    still = portal.post(retry, data={"csrf_token": token}, follow_redirects=False)
    assert "msg=rules_ticket_failed" in still.headers["location"]

    assert portal.post(retry, data={"csrf_token": "x"}).status_code == 403
    fake.fail_on = None
    done = portal.post(retry, data={"csrf_token": token}, follow_redirects=False)
    assert "msg=rules_ticket_created" in done.headers["location"]
    page = portal.get(server).text
    assert "Ticket noch nicht angelegt" not in page
    assert f'href="{LINK}5001/"' in page
    assert portal.post(retry, data={"csrf_token": token}).status_code == 404
    assert len(fake.drafts) == 1


def test_failed_ticket_can_be_discarded(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    fake.fail_on = "Firewall-Freischaltung"
    _save(portal, server, _row(0))
    page = portal.get(server).text
    discard = re.search(r'action="([^"]+/discard)"', page).group(1)
    done = portal.post(discard, data={"csrf_token": csrf_from(page)}, follow_redirects=False)
    assert "msg=rules_ticket_discarded" in done.headers["location"]
    assert "Ticket noch nicht angelegt" not in portal.get(server).text


def test_stored_template_is_used(tmp_path: Path, fake: FakeWorkItems) -> None:
    text = "Titel: {server}\nKopf\nRegel: <p>{neue_ports}</p>\n"
    env = {**base_env(tmp_path), **AZDO_ENV, "FIREWALL_TICKETS_TEMPLATE": text}
    app = create_app(load_settings_api(env), start_scheduler=False, work_items=fake)
    with TestClient(app, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        hold_pat(client)
        server = _server(client)
        _save(client, server, _row(0), _row(1, peer="10.99.3.3", ports="22"))
    assert fake.drafts[0].title == "web01.example.org"
    assert fake.drafts[0].description_html == "Kopf\n<p>443</p>\n<p>22</p>"


def test_template_with_unknown_placeholder_is_rejected(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "FIREWALL_TICKETS_TEMPLATE": "Titel: {neue_ports}\n"}
    with pytest.raises(ConfigError, match="unbekannte Platzhalter: neue_ports"):
        load_settings_api(env)


def test_api_for_rule_without_ticket(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    _save(portal, server, _row(0), ticket=False)
    rule = re.search(r"/rules/(\d+)/delete", portal.get(server).text).group(1)
    server_id = server.rsplit("/", 1)[1]
    url = f"/api/v1/firewall/servers/{server_id}/rules/{rule}/ticket"
    assert portal.post(url).status_code == 401
    missing = f"/api/v1/firewall/servers/{server_id}/rules/9999/ticket"
    assert portal.post(missing, headers=AUTH).status_code == 404

    created = portal.post(url, headers=AUTH)
    assert created.status_code == 200
    assert created.json() == {"work_item_id": 5001, "url": f"{LINK}5001/"}
    assert portal.post(url, headers=AUTH).status_code == 409
    assert len(fake.drafts) == 1
    assert "/api/v1/firewall/servers/{server_id}/rules/{rule_id}/ticket" in portal.get("/api").text


def test_api_failure_leaves_pending_ticket(portal: TestClient, fake: FakeWorkItems) -> None:
    server = _server(portal)
    _save(portal, server, _row(0), ticket=False)
    rule = re.search(r"/rules/(\d+)/delete", portal.get(server).text).group(1)
    fake.fail_on = "Firewall-Freischaltung"
    url = f"/api/v1/firewall/servers/{server.rsplit('/', 1)[1]}/rules/{rule}/ticket"
    assert portal.post(url, headers=AUTH).status_code == 502
    assert "Ticket noch nicht angelegt" in portal.get(server).text


@pytest.mark.parametrize("env", [{}, {k: v for k, v in AZDO_ENV.items() if "FIREWALL" not in k}])
def test_without_firewall_tickets(tmp_path: Path, env: dict) -> None:
    settings = load_settings_api({**base_env(tmp_path), **env})
    app = create_app(settings, start_scheduler=False, work_items=FakeWorkItems())
    with TestClient(app, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        server = _server(client)
        assert "create_ticket" not in client.get(server + "/rules/edit").text
        saved = _save(client, server, _row(0))
        assert saved.status == 303
        assert "msg=rules_saved" in saved.location
        assert "ticket" not in saved.location


# --- Liste Server / System -------------------------------------------------------------------


def _options(html: str) -> list[str]:
    block = html.split('<datalist id="name-suggestions">', 1)[1].split("</datalist>", 1)[0]
    return re.findall(r'<option value="([^"]+)">', block)


def test_new_server_form_suggests_only_free_names(portal: TestClient) -> None:
    content = b"web01.example.org\nWEB02.example.org\nweb03.example.org\n"
    assert (
        portal.post("/api/v1/suggestions/system", headers=AUTH, content=content).status_code == 200
    )
    # Seit 1.34.0 ist die Liste die Liste der Systeme: gespeichert wird klein geschrieben.
    assert sorted(_options(portal.get("/systems/servers/new?back=firewall").text)) == [
        "web01.example.org",
        "web02.example.org",
        "web03.example.org",
    ]
    _server(portal)  # legt web01.example.org an
    assert sorted(_options(portal.get("/systems/servers/new?back=firewall").text)) == [
        "web02.example.org",
        "web03.example.org",
    ]


def test_server_counts_as_used_value_for_certificates(portal: TestClient) -> None:
    _server(portal)
    # Für das Zertifikatsinventar: Ein angelegter Server gilt als verwendeter Wert der Liste.
    assert "web01.example.org" in portal.get("/suggestions?field=system").text
    # Seit 1.34.0 ist die Liste die Liste der Systeme: Der Server hat sein System schon
    # angelegt, ein Import desselben Namens legt nichts mehr an.
    answer = portal.post("/api/v1/suggestions/system", headers=AUTH, content=b"web01.example.org\n")
    assert answer.json() == {"received": 1, "added": 0, "already_present": 1}
    again = portal.post(
        "/api/v1/suggestions/system",
        headers=AUTH,
        content=b"WEB01.EXAMPLE.ORG\nweb02.example.org\n",
    )
    assert again.json() == {"received": 2, "added": 1, "already_present": 1}


def _rename(client: TestClient, old: str, new: str):
    page = client.get("/suggestions?field=system").text
    return client.post(
        "/suggestions/system/rename",
        data={"csrf_token": csrf_from(page), "old": old, "new": new, "apply": "1"},
        follow_redirects=False,
    )


def test_rename_in_list_is_done_in_server_systeme(portal: TestClient) -> None:
    # Seit 2.5.0 benennt man Server in Server / Systeme um; die Liste zeigt sie nur noch.
    server = _server(portal)
    page = portal.get("/suggestions?field=system").text
    assert "Hier lassen sie sich nur ansehen." in page
    assert 'action="/suggestions/system/rename"' not in page
    assert 'action="/suggestions/system/add"' not in page
    refused = _rename(portal, "web01.example.org", "web99.example.org")
    assert refused.status_code == 400
    assert "Server legt man in Server / Systeme an und benennt sie dort um" in refused.text
    assert "<h1>web01.example.org</h1>" in portal.get(server).text


def test_api_retries_reuse_the_pending_ticket(portal: TestClient, fake: FakeWorkItems) -> None:
    """Bis 2.6.3 hinterließ jeder Fehlversuch ein eigenes offenes Ticket zur selben Regel."""
    server = _server(portal)
    _save(portal, server, _row(0), ticket=False)
    rule = re.search(r"/rules/(\d+)/delete", portal.get(server).text).group(1)
    url = f"/api/v1/firewall/servers/{server.rsplit('/', 1)[1]}/rules/{rule}/ticket"
    fake.fail_on = "Firewall-Freischaltung"
    for _ in range(3):
        assert portal.post(url, headers=AUTH).status_code == 502
    repository = portal.app.state.firewall.state.repository
    assert repository.count_pending_tickets() == 1
    fake.fail_on = None
    assert portal.post(url, headers=AUTH).status_code == 200
    assert repository.count_pending_tickets() == 0
    assert len(fake.drafts) == 1
    assert "Ticket noch nicht angelegt" not in portal.get(server).text
    assert portal.post(url, headers=AUTH).status_code == 409


def test_own_token_creates_and_retries_the_ticket(portal: TestClient, fake: FakeWorkItems) -> None:
    """Seit 4.2.0: Mit eigenem Zugriffstoken läuft nichts mehr über das gemeinsame."""
    own = use_own_pat(portal, fake)
    server = _server(portal)
    own.fail_on = "web01"
    assert "ticket_failed" in _save(portal, server, _row(0)).location
    own.fail_on = None
    page = portal.get(server).text
    retry = re.search(r'action="([^"]*/tickets/\d+/retry)"', page)
    assert retry
    portal.post(retry.group(1), data={"csrf_token": csrf_from(page)})
    assert len(own.drafts) == 1
    assert fake.drafts == []


def _drop_pat(client: TestClient) -> None:
    token = csrf_from(client.get("/account").text)
    client.post("/account/devops", data={"csrf_token": token, "remove": "1"})


def test_without_an_own_token_rules_are_saved_only_without_a_ticket(
    portal: TestClient, fake: FakeWorkItems
) -> None:
    """Kein Ticket ohne eigenes Zugriffstoken: Hinweis und Schalter aus vor dem Absenden; wer
    das Ticket trotzdem verlangt, speichert nichts."""
    server = _server(portal)
    assert "Kein eigenes Zugriffstoken" not in portal.get(server + "/rules/edit").text
    _drop_pat(portal)
    page = portal.get(server + "/rules/edit").text
    assert "Kein eigenes Zugriffstoken" in page
    assert 'href="/account#devops"' in page
    assert 'name="create_ticket" value="1" disabled' in page

    refused = _save(portal, server, _row(0))
    assert refused.status == 403
    assert "Nichts angelegt" in refused.text
    assert 'value="10.99.2.0/24"' in refused.text  # die Eingabe bleibt stehen
    assert not re.search(r"/rules/\d+/delete", portal.get(server).text)  # nichts gespeichert
    assert fake.drafts == []

    saved = _save(portal, server, _row(0), ticket=False)
    assert "msg=rules_saved" in saved.location
    assert re.search(r"/rules/\d+/delete", portal.get(server).text)
    assert fake.drafts == []


def test_without_an_own_token_a_pending_ticket_is_not_retried(
    portal: TestClient, fake: FakeWorkItems
) -> None:
    server = _server(portal)
    fake.fail_on = "web01"
    assert "ticket_failed" in _save(portal, server, _row(0)).location
    fake.fail_on = None
    _drop_pat(portal)
    page = portal.get(server).text
    assert "Ticket noch nicht angelegt" in page
    assert "Kein eigenes Zugriffstoken" in page
    retry = re.search(r'action="([^"]*/tickets/\d+/retry)"', page)
    assert retry
    answer = portal.post(
        retry.group(1), data={"csrf_token": csrf_from(page)}, follow_redirects=False
    )
    assert "msg=pat_required" in answer.headers["location"]
    shown = portal.get(answer.headers["location"]).text
    assert "Kein Ticket angelegt: Dafür brauchst du ein eigenes Zugriffstoken" in shown
    assert "Ticket noch nicht angelegt" in shown
    assert fake.drafts == []
    # Mit eigenem Token geht derselbe Knopf, und nichts läuft über das gemeinsame.
    hold_pat(portal)
    portal.post(retry.group(1), data={"csrf_token": csrf_from(page)})
    assert len(fake.drafts) == 1
    assert fake.own == fake.drafts


def test_api_for_scripts_keeps_the_shared_token(portal: TestClient, fake: FakeWorkItems) -> None:
    """Ohne Person (API mit API-Token) gilt weiter das gemeinsame Token des technischen Kontos,
    auch wenn niemand ein eigenes hinterlegt hat."""
    server = _server(portal)
    _save(portal, server, _row(0), ticket=False)
    _drop_pat(portal)
    rule = re.search(r"/rules/(\d+)/delete", portal.get(server).text).group(1)
    url = f"/api/v1/firewall/servers/{server.rsplit('/', 1)[1]}/rules/{rule}/ticket"
    assert portal.post(url, headers=AUTH).status_code == 200
    assert len(fake.drafts) == 1
    assert fake.own == []


# --- Gemeinsamer Ablauf (devopstickets): Grund auf der Seite, Änderungsprotokoll, Fälligkeit ----

REASON = "Azure DevOps antwortete mit HTTP 400: Feld fehlt"


def _ticket_log(tmp_path: Path) -> list[tuple[str, str, str]]:
    path = load_settings_api({**base_env(tmp_path), **AZDO_ENV}).database_path
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action LIKE 'Firewall-Ticket%'"
            " ORDER BY id"
        ).fetchall()


def test_created_ticket_is_logged_with_its_number(
    portal: TestClient, fake: FakeWorkItems, tmp_path: Path
) -> None:
    server = _server(portal)
    assert (
        "msg=rules_saved_ticket#"
        in _save(
            portal, server, _row(0), _row(1, peer="10.99.3.5", ports="8000-8100", protocol="udp")
        ).location
    )
    assert _ticket_log(tmp_path) == [
        ("Firewall-Ticket anlegen", "#5001 web01.example.org: 2 Regel(n)", "ok")
    ]


def test_failed_ticket_shows_its_reason_and_is_logged(
    portal: TestClient, fake: FakeWorkItems, tmp_path: Path
) -> None:
    """Bis 4.11.0 stand der Grund nur im Log, und ein Fehlschlag hatte keinen eigenen Eintrag."""
    server = _server(portal)
    fake.fail_on = "Firewall-Freischaltung"
    saved = _save(portal, server, _row(0))
    assert "msg=rules_saved_ticket_failed&grund=" in saved.location
    assert REASON not in saved.location  # in der Adresse steht nur der Schlüssel
    page = portal.get(saved.location).text
    assert f"Regeln wurden gespeichert, das Ticket aber nicht angelegt. Grund: {REASON}." in page
    # Ein fremder oder abgelaufener Schlüssel zeigt keinen Text aus der Adresse.
    other = portal.get(server + "?msg=rules_saved_ticket_failed&grund=Erfunden").text
    assert "nicht angelegt. Der Grund steht im Änderungsprotokoll." in other
    assert "Erfunden" not in other

    retry = re.search(r'action="([^"]+/retry)"', page).group(1)
    still = portal.post(retry, data={"csrf_token": csrf_from(page)}, follow_redirects=False)
    assert "msg=rules_ticket_failed&grund=" in still.headers["location"]
    again = portal.get(still.headers["location"]).text
    assert f"Das Ticket wurde nicht angelegt. Grund: {REASON}." in again

    fake.fail_on = None
    portal.post(retry, data={"csrf_token": csrf_from(page)})
    failed = f"web01.example.org: 1 Regel(n) ({REASON})"
    assert _ticket_log(tmp_path) == [
        ("Firewall-Ticket anlegen", failed, "fehlgeschlagen"),
        ("Firewall-Ticket erneut anlegen", failed, "fehlgeschlagen"),
        ("Firewall-Ticket erneut anlegen", "#5001 web01.example.org: 1 Regel(n)", "ok"),
    ]


def test_due_date_counts_in_the_portal_time_zone() -> None:
    """Bis 4.11.0 in UTC: kurz nach Mitternacht einen Tag zu früh."""
    row = dict.fromkeys(
        (
            "art",
            "quelle",
            "ziel",
            "protokoll",
            "neue_ports",
            "bisherige_ports",
            "mandant",
            "zweck",
            "formular",
        ),
        "x",
    )
    payload: dict[str, object] = {
        "server": "web01",
        "server_ip": "10.0.0.1",
        "link": "",
        "rows": [row],
    }
    settings = FirewallTicketSettings(project="Projekt B", parent_id=77)
    late = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    draft = build_draft(payload, settings, late, ZoneInfo("Europe/Berlin"))
    assert draft.due_date == date(2027, 1, 31)
    assert build_draft(payload, settings, late, UTC).due_date == date(2027, 1, 30)
    assert (draft.project, draft.parent_id) == ("Projekt B", 77)
