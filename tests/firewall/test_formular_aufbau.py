"""Seitenaufbau: „Regeln bearbeiten“ und das Formular des Client-Netzes.

Je Regel stehen Mandant, Ticket-Nr. und Formular-Link unter „Weitere Angaben“. Der Bereich ist
offen, sobald eines der drei Felder einen Wert trägt oder einen Fehler meldet: Ein Wert oder
ein Fehler darf nie in einem zugeklappten Bereich verborgen sein.
"""

from __future__ import annotations

import re

from .conftest import PrefixedClient, add_rule, create_server, csrf_from, server_id_from

BAR = '<div class="actions form-bar">'


def more(page: str, index: int) -> str:
    pattern = rf'<details class="form-more" id="rule-{index}-weitere-angaben"( open)?>'
    found = re.search(pattern, page)
    assert found, index
    return "offen" if found.group(1) else "zu"


def test_rare_fields_of_a_rule_open_with_a_value(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    assert add_rule(logged_in, server_id, ports="443").status_code == 303
    assert add_rule(logged_in, server_id, ports="8443", ticket_reference="4711").status_code == 303
    page = logged_in.get(f"/servers/{server_id}/rules/edit").text
    states = {more(page, index) for index in (0, 1)}
    # Eine Regel ohne, eine mit Ticket-Nr.; die leere neue Regel ist zu.
    assert states == {"offen", "zu"}
    assert more(page, 2) == "zu"
    open_block = page[page.index('-weitere-angaben" open>') :]
    assert 'value="4711"' in open_block[: open_block.index("</details>")]
    # Jede Kennung gibt es einmal, und die Leiste gehört zum Formular.
    ids = re.findall(r'id="(rule-\d+-weitere-angaben)"', page)
    assert len(ids) == len(set(ids))
    assert page.count(BAR) == 1
    assert 'class="grid-rule-edit"' in page


def test_rare_fields_of_a_rule_open_with_an_error(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    page = logged_in.get(f"/servers/{server_id}/rules/edit")
    data = {
        "csrf_token": csrf_from(page.text),
        "rule-0-server_role": "destination",
        "rule-0-peer": "10.0.20.0/24",
        "rule-0-protocol": "tcp",
        "rule-0-ports": "443",
        "rule-0-form_url": "kein Link",
    }
    answer = logged_in.post(f"/servers/{server_id}/rules/edit", data=data)
    assert answer.status_code == 400
    assert 'id="field-rule-0-form_url-error"' in answer.text
    assert more(answer.text, 0) == "offen"
    # Die Übersicht springt an das Feld im aufgeklappten Bereich.
    assert 'href="#field-rule-0-form_url"' in answer.text


def test_client_net_form_uses_the_grid_without_folding(logged_in: PrefixedClient) -> None:
    page = logged_in.get("/networks/new").text
    assert '<div class="form-grid">' in page
    assert page.count(BAR) == 1
    # Sechs Felder: nichts wird eingeklappt.
    assert 'class="form-more"' not in page
    order = [page.index(f'id="field-{name}"') for name in ("name", "address", "net_type", "owner")]
    assert order == sorted(order)
