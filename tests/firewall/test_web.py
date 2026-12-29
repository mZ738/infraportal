from __future__ import annotations

import re

import pytest

from infraportal.firewall.models import DuplicateServerError
from infraportal.firewall.repository import Repository

from .conftest import (
    PrefixedClient,
    add_rule,
    create_server,
    csrf_from,
    server_id_from,
    valid_rule,
    valid_server,
)

# --- Grundlagen, Anmeldung, Sicherheit -------------------------------------------------------

DASH = chr(0x2013)  # Gedankenstrich in "1-20 von 57"


def test_security_headers(without_systems: PrefixedClient) -> None:
    response = without_systems.get("/")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def test_oversized_body_is_rejected(logged_in: PrefixedClient) -> None:
    response = create_server(logged_in, description="x" * 600_000)
    assert response.status_code == 413


# --- Server ----------------------------------------------------------------------------------


def test_create_server_and_show_in_list(without_systems: PrefixedClient) -> None:
    response = create_server(without_systems, description="Reverse Proxy\nTicket OPS-42")
    assert response.status_code == 303
    detail = without_systems.get(response.headers["location"])
    assert "Server wurde angelegt" in detail.text
    for expected in (
        "web01.example.org",
        "10.0.10.5",
        "10.0.10.0/24",
        "Ticket OPS-42",
        "von admin",
    ):
        assert expected in detail.text
    assert "https://firewall.example.test/firewall/servers/" in detail.text
    assert "Noch keine Regeln" in detail.text

    listing = without_systems.get("/")
    assert "web01" in listing.text
    assert "1 Server" in listing.text


def test_create_server_validation_keeps_input(logged_in: PrefixedClient) -> None:
    response = create_server(logged_in, name="web<b>02", ip_address="10.0.99.1")
    assert response.status_code == 400
    assert "liegt nicht im Netz" in response.text
    assert 'value="web&lt;b&gt;02"' in response.text
    assert 'value="10.0.99.1"' in response.text
    assert "Noch keine Regeln" in logged_in.get("/").text


def test_duplicate_server_name(logged_in: PrefixedClient) -> None:
    assert create_server(logged_in).status_code == 303
    response = create_server(logged_in, name="WEB01.Example.Org", ip_address="10.0.10.9")
    assert response.status_code == 400
    assert "existiert bereits" in response.text


def test_create_server_requires_csrf(logged_in: PrefixedClient) -> None:
    response = logged_in.post(
        "/servers/new",
        data={"name": "x", "ip_address": "10.0.0.1", "network": "10.0.0.0/24", "csrf_token": "x"},
    )
    assert response.status_code == 403


def test_edit_server_escapes_output(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    form = logged_in.get(f"/servers/{server_id}/edit")
    assert 'value="web01.example.org"' in form.text
    response = logged_in.post(
        f"/servers/{server_id}/edit",
        data={
            "csrf_token": csrf_from(form.text),
            "team": "Betrieb",
            "name": "web01-neu.example.org",
            "ip_address": "10.0.10.8",
            "network": "10.0.10.0/24",
            "description": "<script>alert(1)</script>",
        },
        follow_redirects=True,
    )
    assert "Änderungen am Server wurden gespeichert" in response.text
    assert "web01-neu.example.org" in response.text
    assert "10.0.10.8" in response.text
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


def test_edit_server_validation_error(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    form = logged_in.get(f"/servers/{server_id}/edit")
    response = logged_in.post(
        f"/servers/{server_id}/edit",
        data={
            "csrf_token": csrf_from(form.text),
            "team": "Betrieb",
            "name": "web01.example.org",
            "ip_address": "10.0.10.5",
            "network": "10.0.10.5/24",
        },
    )
    assert response.status_code == 400
    assert "gemeint ist 10.0.10.0/24" in response.text


def test_edit_server_ip_version_conflict(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    assert add_rule(logged_in, server_id).status_code == 303
    form = logged_in.get(f"/servers/{server_id}/edit")
    response = logged_in.post(
        f"/servers/{server_id}/edit",
        data={
            "csrf_token": csrf_from(form.text),
            "team": "Betrieb",
            "name": "web01.example.org",
            "ip_address": "2001:db8::5",
            "network": "2001:db8::/64",
        },
    )
    assert response.status_code == 400
    assert "IP-Version kann nicht geändert werden" in response.text


def test_delete_server_with_rules(without_systems: PrefixedClient) -> None:
    logged_in = without_systems
    server_id = server_id_from(create_server(logged_in))
    add_rule(logged_in, server_id)
    add_rule(logged_in, server_id, ports="80")
    confirm = logged_in.get(f"/servers/{server_id}/delete")
    assert "alle 2 Firewall-Regeln" in confirm.text
    response = logged_in.post(
        f"/servers/{server_id}/delete",
        data={"csrf_token": csrf_from(confirm.text)},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?msg=server_deleted"
    assert logged_in.get(f"/servers/{server_id}").status_code == 404


def test_delete_requires_csrf(without_systems: PrefixedClient) -> None:
    logged_in = without_systems
    server_id = server_id_from(create_server(logged_in))
    response = logged_in.post(f"/servers/{server_id}/delete", data={"csrf_token": "x"})
    assert response.status_code == 403
    assert logged_in.get(f"/servers/{server_id}").status_code == 200


def test_unknown_server_is_404(logged_in: PrefixedClient) -> None:
    for path in ("/servers/999", "/servers/999/edit", "/servers/999/delete"):
        response = logged_in.get(path)
        assert response.status_code == 404, path
        assert "Nicht gefunden" in response.text


def test_search(without_systems: PrefixedClient) -> None:
    web = server_id_from(create_server(without_systems))
    create_server(without_systems, name="db01.example.org", ip_address="10.0.10.6")
    add_rule(without_systems, web, peer="192.0.2.0/24")
    found = without_systems.get("/?q=192.0.2")
    assert "web01" in found.text
    assert "db01" not in found.text
    empty = without_systems.get("/?q=gibt-es-nicht")
    assert "Keine Treffer" in empty.text


# --- Firewall-Regeln -------------------------------------------------------------------------


def test_add_rules_and_show_direction(without_systems: PrefixedClient) -> None:
    server_id = server_id_from(create_server(without_systems))
    response = add_rule(without_systems, server_id, description="HTTPS vom Proxy")
    assert response.status_code == 303
    assert response.headers["location"] == f"/servers/{server_id}?msg=rules_saved#rules"
    add_rule(
        without_systems,
        server_id,
        server_role="source",
        peer="10.0.30.7/32",
        protocol="udp",
        ports="53",
    )

    detail = without_systems.get(f"/servers/{server_id}")
    rows = detail.text[detail.text.index("<tbody>") : detail.text.index("</tbody>")]
    outgoing, incoming = rows.split("</tr>")[:2]
    # Server ist Quelle: Server-IP links, Gegenstück rechts.
    assert outgoing.index("10.0.10.5") < outgoing.index("10.0.30.7")
    assert "UDP" in outgoing
    assert ">53<" in outgoing
    # Server ist Ziel: Gegenstück links, Server-IP rechts.
    assert incoming.index("10.0.20.0/24") < incoming.index("10.0.10.5")
    assert "HTTPS vom Proxy" in incoming
    assert 'Firewall-Regeln <span class="muted">(2)</span>' in detail.text
    assert ">2<" in without_systems.get("/").text


def test_add_rule_validation_keeps_input(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    response = add_rule(logged_in, server_id, server_role="source", peer="10.0.20.0/24", ports="0")
    assert response.status_code == 400
    assert "Port muss zwischen 1 und 65535" in response.text
    assert 'value="source" selected' in response.text
    assert 'value="10.0.20.0/24"' in response.text
    # Nichts gespeichert; die Fehlerseite ist seit 1.24.0 die Bearbeitungsseite selbst.
    assert "Noch keine Regeln" in logged_in.get(f"/servers/{server_id}").text


def test_add_duplicate_rule(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    assert add_rule(logged_in, server_id).status_code == 303
    response = add_rule(logged_in, server_id)
    assert response.status_code == 400
    assert "bereits vorhanden" in response.text


def test_add_rule_requires_csrf(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    response = logged_in.post(
        f"/servers/{server_id}/rules/edit",
        data={"rule-0-server_role": "source", "rule-0-peer": "10.0.0.1", "csrf_token": "x"},
    )
    assert response.status_code == 403


def test_get_rules_url_redirects_to_server(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    response = logged_in.get(f"/servers/{server_id}/rules", follow_redirects=False)
    assert response.headers["location"] == f"/servers/{server_id}#rules"


def test_edit_rule(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    add_rule(logged_in, server_id, ports="7000-7100")
    detail = logged_in.get(f"/servers/{server_id}")
    assert f"/servers/{server_id}/rules/edit" in detail.text

    form = logged_in.get(f"/servers/{server_id}/rules/edit")
    assert 'value="7000-7100"' in form.text
    assert 'value="destination" selected' in form.text
    stamp = re.search(r'name="rule-0-stamp" value="([^"]+)"', form.text).group(1)
    data = {
        "csrf_token": csrf_from(form.text),
        "rule-0-id": "1",
        "rule-0-stamp": stamp,
        "rule-0-server_role": "source",
        "rule-0-peer": "10.0.40.0/24",
        "rule-0-protocol": "udp",
        "rule-0-ports": "514",
        "rule-0-description": "Syslog",
    }
    invalid = logged_in.post(
        f"/servers/{server_id}/rules/edit", data={**data, "rule-0-peer": "2001:db8::1"}
    )
    assert invalid.status_code == 400
    assert "andere IP-Version" in invalid.text

    saved = logged_in.post(f"/servers/{server_id}/rules/edit", data=data, follow_redirects=True)
    assert "Regeln wurden gespeichert" in saved.text
    assert "10.0.40.0/24" in saved.text
    assert "Syslog" in saved.text
    assert "7000-7100" not in saved.text


def test_rule_of_other_server_cannot_be_edited(logged_in: PrefixedClient) -> None:
    first = server_id_from(create_server(logged_in))
    second = server_id_from(
        create_server(logged_in, name="db01.example.org", ip_address="10.0.10.6")
    )
    add_rule(logged_in, first)
    page = logged_in.get(f"/servers/{second}/rules/edit")
    response = logged_in.post(
        f"/servers/{second}/rules/edit",
        data={
            "csrf_token": csrf_from(page.text),
            "rule-0-id": "1",
            "rule-0-stamp": "x",
            "rule-0-server_role": "source",
            "rule-0-peer": "10.0.40.0/24",
            "rule-0-protocol": "udp",
            "rule-0-ports": "514",
        },
    )
    assert response.status_code == 400
    assert "10.0.40.0/24" not in logged_in.get(f"/servers/{first}").text


def test_delete_rule(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    add_rule(logged_in, server_id, description="weg damit")
    confirm = logged_in.get(f"/servers/{server_id}/rules/1/delete")
    assert "10.0.20.0/24 → 10.0.10.5" in confirm.text
    response = logged_in.post(
        f"/servers/{server_id}/rules/1/delete",
        data={"csrf_token": csrf_from(confirm.text)},
        follow_redirects=True,
    )
    assert "Regel wurde gelöscht" in response.text
    assert "weg damit" not in response.text


def test_rule_of_other_server_is_404(logged_in: PrefixedClient) -> None:
    first = server_id_from(create_server(logged_in))
    second = server_id_from(
        create_server(logged_in, name="db01.example.org", ip_address="10.0.10.6")
    )
    add_rule(logged_in, first)
    assert logged_in.get(f"/servers/{second}/rules/1/delete").status_code == 404
    page = logged_in.get(f"/servers/{second}")
    response = logged_in.post(
        f"/servers/{second}/rules/1/delete", data={"csrf_token": csrf_from(page.text)}
    )
    assert response.status_code == 404
    assert "10.0.20.0/24" in logged_in.get(f"/servers/{first}").text


@pytest.mark.parametrize("path", ["/servers/abc", "/servers/1/rules/abc/delete"])
def test_non_numeric_ids_are_rejected(logged_in: PrefixedClient, path: str) -> None:
    assert logged_in.get(path).status_code in {404, 422}


# --- Netzsuche und verlinkte Gegenstücke -----------------------------------------------------


def test_network_search_shows_affected_rules(without_systems: PrefixedClient) -> None:
    web = server_id_from(create_server(without_systems))
    db = server_id_from(
        create_server(without_systems, name="db01.example.org", ip_address="10.0.10.6")
    )
    add_rule(without_systems, web, peer="10.0.20.0/24", description="aus Client-Netz")
    add_rule(without_systems, db, peer="10.0.20.70", description="nur ein Host")

    page = without_systems.get("/?q=10.0.20.7")
    assert 'Regeln, die <span class="mono">10.0.20.7</span> betreffen' in page.text
    assert "aus Client-Netz" in page.text
    # Kein Textvergleich: 10.0.20.70 enthält "10.0.20.7", ist aber eine andere Adresse.
    assert "nur ein Host" not in page.text
    assert f'href="{without_systems.url_prefix}/servers/{web}#rules"' in page.text

    page = without_systems.get("/?q=10.0.20.0/24")
    assert "aus Client-Netz" in page.text
    assert "nur ein Host" in page.text
    assert "überschneidet" in page.text

    empty = without_systems.get("/?q=192.0.2.1")
    assert "Keine Regel betrifft 192.0.2.1" in empty.text
    assert "Keine Treffer" not in empty.text


def test_text_search_still_works_for_partial_addresses(without_systems: PrefixedClient) -> None:
    server_id_from(create_server(without_systems))
    page = without_systems.get("/?q=10.0.10")
    assert "web01" in page.text
    assert "betreffen" not in page.text


def test_peer_that_is_a_server_is_linked(without_systems: PrefixedClient) -> None:
    web = server_id_from(create_server(without_systems))
    db = server_id_from(
        create_server(without_systems, name="db01.example.org", ip_address="10.0.10.6")
    )
    add_rule(without_systems, web, server_role="source", peer="10.0.10.6", ports="5432")
    add_rule(without_systems, web, peer="10.0.10.0/24", ports="22")

    detail = without_systems.get(f"/servers/{web}")
    link = f'<a class="peer-link" href="{without_systems.url_prefix}/servers/{db}"'
    assert detail.text.count(link) == 1
    # Kein Link auf den Server selbst.
    assert f'class="peer-link" href="{without_systems.url_prefix}/servers/{web}"' not in detail.text

    search = without_systems.get("/?q=10.0.10.6")
    assert link in search.text


def test_rules_of_other_servers_are_shown(logged_in: PrefixedClient) -> None:
    web = server_id_from(create_server(logged_in, name="web01.example.org", ip_address="10.0.10.5"))
    app = server_id_from(
        create_server(logged_in, name="app01.example.org", ip_address="10.0.20.7", network="")
    )
    add_rule(logged_in, app, server_role="source", peer="10.0.10.5", ports="8443")
    add_rule(logged_in, app, peer="10.0.10.0/24", ports="22")

    detail = logged_in.get(f"/servers/{web}").text
    section = detail.split('id="referencing"', 1)[1]
    assert (
        'Regeln anderer Server mit web01.example.org als Gegenstück <span class="muted">(1)</span>'
        in detail
    )
    assert f'href="{logged_in.url_prefix}/servers/{app}#rules">app01.example.org</a>' in section
    # Aus Sicht von web01: app01 ist Quelle, web01 ist Ziel
    assert '<span class="pill destination">Ziel</span>' in section
    assert ">8443<" in section
    assert "Weitere Regeln über Netze, die 10.0.10.5 enthalten (1)" in section

    empty = logged_in.get(f"/servers/{app}").text
    assert "Keine Regel eines anderen Servers nennt 10.0.20.7 als Gegenstück." in empty
    assert "Weitere Regeln über Netze" not in empty


# --- Netz optional, VLAN -------------------------------------------------------------------


def test_create_server_without_network_with_vlan(without_systems: PrefixedClient) -> None:
    form = without_systems.get("/servers/new")
    assert 'name="vlan"' in form.text
    assert 'name="network" value="" maxlength="64" required' not in form.text
    response = create_server(without_systems, network="", vlan="20")
    assert response.status_code == 303
    detail = without_systems.get(response.headers["location"])
    assert '<dt>VLAN</dt><dd class="mono">20</dd>' in detail.text
    assert '<dt>Netz</dt><dd class="mono">—</dd>' in detail.text
    listing = without_systems.get("/")
    assert '<td data-label="VLAN" class="num mono">20</td>' in listing.text
    assert "web01" in without_systems.get("/?q=VLAN 20").text


def test_invalid_vlan_keeps_input(logged_in: PrefixedClient) -> None:
    response = create_server(logged_in, vlan="5000")
    assert response.status_code == 400
    assert "VLAN muss zwischen 1 und 4094" in response.text
    assert 'value="5000"' in response.text


def test_edit_server_shows_and_clears_vlan(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in, vlan="30"))
    form = logged_in.get(f"/servers/{server_id}/edit")
    assert 'name="vlan" value="30"' in form.text
    response = logged_in.post(
        f"/servers/{server_id}/edit",
        data={
            "csrf_token": csrf_from(form.text),
            "team": "Betrieb",
            "name": "web01.example.org",
            "ip_address": "10.0.10.5",
            "network": "",
            "vlan": "",
        },
        follow_redirects=True,
    )
    assert '<dt>VLAN</dt><dd class="mono">—</dd>' in response.text


# --- Produkte, Sachgebiet, Mandant, Ticket-Nr., Formular-Link, Vorschlagslisten ----------


def _datalist(html: str, field: str) -> list[str]:
    block = html.split(f'<datalist id="{field}-suggestions">', 1)[1].split("</datalist>", 1)[0]
    return [part.split('"', 1)[0] for part in block.split('<option value="')[1:]]


def test_server_metadata_shown_and_suggested(without_systems: PrefixedClient) -> None:
    server_id = server_id_from(
        create_server(without_systems, products="Jira, Confluence", team="Plattform")
    )
    detail = without_systems.get(f"/servers/{server_id}")
    assert '<span class="chip">Jira</span><span class="chip">Confluence</span>' in detail.text
    assert "<dt>Sachgebiet</dt><dd>Plattform</dd>" in detail.text
    listing = without_systems.get("/")
    assert '<td data-label="Produkte">Jira, Confluence</td>' in listing.text
    assert '<td data-label="Sachgebiet">Plattform</td>' in listing.text

    form = without_systems.get("/servers/new")
    assert _datalist(form.text, "products") == ["Confluence", "Jira"]
    assert _datalist(form.text, "team") == ["Plattform"]
    assert 'id="field-products"' in form.text
    assert "data-multi" in form.text
    assert "/static/combobox.js" in form.text


def test_rule_ticket_fields(without_systems: PrefixedClient) -> None:
    server_id = server_id_from(create_server(without_systems))
    response = add_rule(
        without_systems,
        server_id,
        tenants="Partner A, Partner B",
        ticket_reference="4711",
        form_url="https://forms.example.test/antrag?id=4711&x=1",
    )
    assert response.status_code == 303
    detail = without_systems.get(f"/servers/{server_id}")
    assert '<span class="chip">Partner A</span><span class="chip">Partner B</span>' in detail.text
    assert '<span class="mono">4711</span>' in detail.text
    assert (
        '<a class="form-link" href="https://forms.example.test/antrag?id=4711&amp;x=1"'
        ' target="_blank" rel="noopener noreferrer"' in detail.text
    )

    form = without_systems.get(f"/servers/{server_id}/rules/edit")
    assert _datalist(form.text, "rule-0-tenants")[-2:] == ["Partner A", "Partner B"]
    assert 'name="rule-0-ticket_reference" value="4711"' in form.text
    assert 'value="Partner A, Partner B"' in form.text

    search = without_systems.get("/?q=10.0.20.5")
    assert '<span class="mono">4711</span>' in search.text


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "ftp://x.test/a"])
def test_rule_rejects_dangerous_form_url(logged_in: PrefixedClient, url: str) -> None:
    server_id = server_id_from(create_server(logged_in))
    response = add_rule(logged_in, server_id, form_url=url)
    assert response.status_code == 400
    assert "Formular-Link muss mit http:// oder https:// beginnen" in response.text
    # Nichts gespeichert; die Fehlerseite ist seit 1.24.0 die Bearbeitungsseite selbst.
    assert "Noch keine Regeln" in logged_in.get(f"/servers/{server_id}").text
    assert f'href="{url}"' not in response.text


# --- Einheitliche Feldnamen mit certinv -------------------------------------------------------


def test_server_form_shows_errors_at_fields(logged_in: PrefixedClient) -> None:
    response = create_server(logged_in, name="", ip_address="10.0.0.300", vlan="5000")
    assert response.status_code == 400
    page = response.text
    assert "<title>Fehler: Server anlegen" in page
    assert '<div class="error-summary" role="alert"' in page
    for field in ("name", "ip_address", "vlan"):
        assert f'<a href="#field-{field}">' in page, field
        assert f'id="field-{field}-error"' in page, field
        assert f'id="field-{field}" ' in page or f'id="field-{field}"' in page
    assert 'aria-invalid="true" aria-describedby="field-ip_address-error"' in page
    # Nicht betroffene Felder bleiben unmarkiert.
    assert 'aria-describedby="field-network-error"' not in page
    duplicate_ok = create_server(logged_in)
    assert duplicate_ok.status_code == 303
    duplicate = create_server(logged_in, ip_address="10.0.10.9")
    assert '<a href="#field-name">' in duplicate.text


def test_rule_errors_link_to_fields(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    response = add_rule(logged_in, server_id, peer="kein-netz", ports="0")
    assert response.status_code == 400
    page = response.text
    assert '<a href="#field-rule-0-peer">Neue Regel: ' in page
    assert '<a href="#field-rule-0-ports">Neue Regel: Port muss zwischen 1 und 65535' in page
    assert 'id="field-rule-0-ports" aria-invalid="true"' in page


def test_unified_labels(without_systems: PrefixedClient) -> None:
    form = without_systems.get("/servers/new").text
    assert '<label for="field-name">Server / System' in form
    assert "<span>Notizen <span" in form
    assert 'maxlength="20000"' in form
    server_id = server_id_from(create_server(without_systems, description="Notiz"))
    add_rule(without_systems, server_id, description="HTTPS")
    detail = without_systems.get(f"/servers/{server_id}").text
    assert "<dt>Notizen</dt>" in detail
    assert "<th>Zweck</th>" in detail
    assert '<td data-label="Zweck">HTTPS</td>' in detail
    assert (
        '<label for="field-rule-0-description" class="rule-purpose"><span>Zweck'
        in without_systems.get(f"/servers/{server_id}/rules/edit").text
    )
    listing = without_systems.get("/").text
    assert 'title="Nach Server / System sortieren">Server / System' in listing
    assert '<th class="hide-lt-1250">Notizen</th>' in listing
    duplicate = create_server(without_systems, name="WEB01.Example.Org", ip_address="10.0.10.9")
    assert "Server / System „web01.example.org“ existiert bereits" in duplicate.text


def test_long_notes_with_umlauts_fit_body_limit(logged_in: PrefixedClient) -> None:
    """20 000 Zeichen aus Mehrbyte-Zeichen (URL-kodiert ca. 240 KB) passen ins Anfragelimit."""
    notes = "€" * 20_000
    response = create_server(logged_in, description=notes)
    assert response.status_code == 303
    detail = logged_in.get(response.headers["location"])
    assert notes in detail.text


# --- Querverweis Zertifikatsinventar (certinv) ------------------------------------------------


def test_lookup_by_name_is_exact_and_case_insensitive(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    web = server_id_from(create_server(logged_in, name="web01.example.org"))
    server_id_from(create_server(logged_in, name="web010.example.org", ip_address="10.0.10.6"))
    # Ein Name mit Umlaut ist kein FQDN und geht seit 1.33.0 nicht mehr über das Formular;
    # ältere Namen dieser Art findet der Querverweis weiter.
    umlaut = repository.create_server(valid_server(name="Prüfserver", ip_address="10.0.10.7"), user)

    for name in ("web01.example.org", "WEB01.EXAMPLE.ORG", "  Web01.Example.Org "):
        response = logged_in.get(f"/servers/lookup?name={name}", follow_redirects=False)
        assert response.status_code == 303, name
        assert response.headers["location"] == f"/servers/{web}", name
    response = logged_in.get("/servers/lookup?name=PRÜFSERVER", follow_redirects=False)
    assert response.headers["location"] == f"/servers/{umlaut}"


def test_lookup_without_match_shows_search(without_systems: PrefixedClient) -> None:
    server_id_from(create_server(without_systems, name="web010.example.org"))
    response = without_systems.get("/servers/lookup?name=web01", follow_redirects=False)
    assert response.headers["location"] == "/?q=web01&msg=lookup_not_found"
    page = without_systems.get(response.headers["location"])
    assert "Kein Server mit genau diesem Namen gefunden" in page.text
    assert "web010" in page.text
    assert without_systems.get("/servers/lookup", follow_redirects=False).headers["location"] == "/"


# --- Seiten, Sortierung und Filter der Übersicht ------------------------------------------------


def _many_servers(repository: Repository, user, count: int) -> None:
    for i in range(count):
        repository.create_server(
            valid_server(
                name=f"srv{i:04d}", ip_address=f"10.1.{i // 250}.{i % 250 + 1}", network=""
            ),
            user,
        )


def test_server_list_has_pages(
    without_systems: PrefixedClient, repository: Repository, user
) -> None:
    _many_servers(repository, user, 250)
    prefix = without_systems.url_prefix
    first = without_systems.get("/").text
    row = '<td data-label="Server / System"><a href='
    assert first.count(row) == 200
    assert f"1{DASH}200 von 250 Server" in first
    assert '<nav class="pager" aria-label="Seiten der Serverliste">' in first
    assert f'href="{prefix}/?page=2" rel="next"' in first
    second = without_systems.get("/?page=2").text
    assert second.count(row) == 50
    assert f"201{DASH}250 von 250 Server" in second
    # Suche bleibt in den Seitenlinks erhalten.
    searched = without_systems.get("/?q=srv").text
    assert f'href="{prefix}/?q=srv&amp;page=2" rel="next"' in searched


def test_server_list_sorts_and_filters(
    without_systems: PrefixedClient, repository: Repository, user
) -> None:
    for name, ip, team, products, vlan in (
        ("alpha", "10.0.0.20", "Netz", "Jira", "20"),
        ("beta", "10.0.0.3", "Web", "Jira, Confluence", "10"),
        ("gamma", "10.0.0.100", "Netz", "Confluence", ""),
    ):
        repository.create_server(
            valid_server(
                name=name, ip_address=ip, network="", team=team, products=products, vlan=vlan
            ),
            user,
        )
    prefix = without_systems.url_prefix

    def names(path: str) -> list[str]:
        # Die Server haben keine Regeln; „alle“ statt der Vorgabe (3.70.0).
        page = without_systems.get(path + ("&" if "?" in path else "?") + "regeln=alle").text
        return [
            cell.split(">", 1)[1].split("<", 1)[0]
            for cell in page.split('<td data-label="Server / System">')[1:]
        ]

    assert names("/") == ["alpha", "beta", "gamma"]
    # IP-Adressen numerisch, nicht als Text.
    assert names("/?sort=ip_address") == ["beta", "alpha", "gamma"]
    assert names("/?sort=ip_address&dir=desc") == ["gamma", "alpha", "beta"]
    assert names("/?sort=vlan") == ["beta", "alpha", "gamma"]  # ohne VLAN zuletzt
    assert names("/?team=Netz") == ["alpha", "gamma"]
    assert names("/?product=Confluence") == ["beta", "gamma"]
    assert names("/?vlan=20") == ["alpha"]
    page = without_systems.get("/?team=Netz&sort=ip_address").text
    assert 'aria-sort="ascending"' in page
    assert '<option value="Netz" selected>Netz</option>' in page
    assert f'href="{prefix}/?sort=ip_address&amp;dir=asc" data-filter-reset>' in page
    assert 'data-filter-fields="q team product application tenant vlan kind known"' in page
    assert '<script src="/-/static/filters.js?v=' in page
    assert "Keine Treffer" in without_systems.get("/?team=Netz&vlan=10").text


def test_server_list_filters_by_tenant(
    without_systems: PrefixedClient, repository: Repository, user
) -> None:
    """Seit 1.27.0: Filter Mandant aus den Mandanten der Regeln."""
    for name, ip, tenants in (
        ("alpha", "10.0.0.20", "Mandant A, Mandant B"),
        ("beta", "10.0.0.3", "Mandant B"),
        ("gamma", "10.0.0.100", ""),
    ):
        server_id = repository.create_server(
            valid_server(name=name, ip_address=ip, network=""), user
        )
        repository.add_rule(server_id, valid_rule(ip, peer="10.0.20.0/24", tenants=tenants), user)
    page = without_systems.get("/").text
    assert '<option value="Mandant A">Mandant A</option>' in page
    assert '<option value="Mandant B">Mandant B</option>' in page
    filtered = without_systems.get("/?tenant=mandant b").text
    assert '<td data-label="Server / System">' in filtered
    names = [
        c.split(">", 1)[1].split("<", 1)[0]
        for c in filtered.split('<td data-label="Server / System">')[1:]
    ]
    assert names == ["alpha", "beta"]


def test_rule_editor_offers_return_path(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    """Seit 1.27.0: neue Regeln haben den Knopf „Hin- und Rückweg“, bestehende nicht."""
    server_id = repository.create_server(valid_server(name="db01"), user)
    repository.add_rule(server_id, valid_rule(), user)
    page = logged_in.get(f"/servers/{server_id}/rules/edit").text
    first_new = page.split("<legend>Neue Regel</legend>", 1)[1].split("</fieldset>", 1)[0]
    assert "data-mirror-rule" in first_new
    existing = page.split("<legend>Regel 1</legend>", 1)[1].split("</fieldset>", 1)[0]
    assert "data-mirror-rule" not in existing
    assert "data-editor-status" in page


def test_network_matches_have_pages(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    server_id = repository.create_server(valid_server(name="viel", ip_address="10.0.10.6"), user)
    for port in range(1000, 1210):
        repository.add_rule(server_id, valid_rule("10.0.10.6", ports=str(port)), user)
    prefix = logged_in.url_prefix
    page = logged_in.get("/?q=10.0.20.0/24").text
    assert "(210)" in page
    assert f"1{DASH}200 von 210 Regeln" in page
    assert f'href="{prefix}/?q=10.0.20.0%2F24&amp;rpage=2" rel="next"' in page
    more = logged_in.get("/?q=10.0.20.0/24&rpage=2").text
    assert f"201{DASH}210 von 210 Regeln" in more


# --- Härtung aus dem Code-Review -------------------------------------------------------------


def test_every_post_route_requires_csrf(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    add_rule(logged_in, server_id)
    rule_id = 1
    routes = [
        "/servers/new",
        f"/servers/{server_id}/edit",
        f"/servers/{server_id}/rules/edit",
        f"/servers/{server_id}/rules/{rule_id}/delete",
        f"/servers/{server_id}/rules/delete",
        f"/servers/{server_id}/delete",
    ]
    for path in routes:
        response = logged_in.post(path, data={"value": "x", "name": "y"}, follow_redirects=False)
        assert response.status_code == 403, path
    # Nichts wurde verändert
    assert logged_in.get(f"/servers/{server_id}").status_code == 200


def test_static_files_are_cacheable(logged_in: PrefixedClient) -> None:
    static = logged_in.get("/static/style.css")
    assert static.status_code == 200
    assert "no-store" not in static.headers.get("cache-control", "")
    assert logged_in.get("/").headers["cache-control"] == "no-store"


def test_server_names_unique_with_umlauts(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    # Ein Name mit Umlaut ist kein FQDN und geht seit 1.33.0 nicht mehr über das Formular.
    # Für ältere Namen dieser Art gilt die Eindeutigkeit ohne Groß-/Kleinschreibung weiter.
    repository.create_server(valid_server(name="müller", ip_address="10.0.10.5"), user)
    with pytest.raises(DuplicateServerError, match="existiert bereits"):
        repository.create_server(valid_server(name="MÜLLER", ip_address="10.0.10.9"), user)
    other = repository.create_server(valid_server(name="mueller", ip_address="10.0.10.8"), user)
    with pytest.raises(DuplicateServerError):
        repository.update_server(other, valid_server(name="Müller", ip_address="10.0.10.8"))
    assert logged_in.get(f"/servers/{other}").status_code == 200


def test_server_names_unique_without_case_in_the_form(logged_in: PrefixedClient) -> None:
    assert create_server(logged_in, name="web01.example.org").status_code == 303
    duplicate = create_server(logged_in, name="WEB01.Example.Org", ip_address="10.0.10.9")
    assert duplicate.status_code == 400
    assert "existiert bereits" in duplicate.text
    other = server_id_from(
        create_server(logged_in, name="web02.example.org", ip_address="10.0.10.8")
    )
    page = logged_in.get(f"/servers/{other}/edit")
    renamed = logged_in.post(
        f"/servers/{other}/edit",
        data={
            "name": "Web01.Example.Org",
            "ip_address": "10.0.10.8",
            "network": "10.0.10.0/24",
            "vlan": "",
            "products": "",
            "team": "Betrieb",
            "description": "",
            "csrf_token": csrf_from(page.text),
        },
    )
    assert renamed.status_code == 400
    assert "existiert bereits" in renamed.text


def test_ports_only_ascii_digits(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    response = add_rule(logged_in, server_id, ports="٤٤٣")
    assert response.status_code == 400
