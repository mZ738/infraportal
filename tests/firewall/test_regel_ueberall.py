"""Eine einzelne Regel bearbeiten und löschen, von jeder Seite aus, die sie zeigt."""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlsplit

import pytest

from infraportal.firewall.repository import Repository
from infraportal.firewall.web import returnto
from infraportal.repository import ROLE_USER, ROLE_VIEWER
from infraportal.repository import Repository as UserRepository

from .conftest import PrefixedClient, add_rule, create_server, csrf_from, login, server_id_from

PASSWORD = "Test-Passwort-2026!"


@pytest.fixture
def two(logged_in: PrefixedClient, repository: Repository) -> tuple[PrefixedClient, int, int, int]:
    """web01 hat eine Regel, deren Gegenstück db01 ist."""
    web = server_id_from(create_server(logged_in))
    db = server_id_from(
        create_server(
            logged_in, name="db01.example.org", ip_address="10.0.20.7", network="10.0.20.0/24"
        )
    )
    assert add_rule(logged_in, web, peer="10.0.20.7", ports="443").status_code == 303
    return logged_in, web, db, repository.list_rules(web)[0].id


def edit_link(page: str, rule_id: int) -> str:
    found = re.search(rf'href="/firewall(/servers/\d+/rules/{rule_id}/edit[^"]*)"', page)
    assert found, "kein Verweis zum Bearbeiten"
    return html.unescape(found.group(1))


def submit(client: PrefixedClient, link: str, **fields: str):
    page = client.get(link)
    assert page.status_code == 200
    form = {
        name: html.unescape(value)
        for name, value in re.findall(
            r'<input[^>]*name="(rule-0-[a-z_]+)" value="([^"]*)"', page.text
        )
        if not name.endswith("peer_unknown")
    }
    form |= {"rule-0-server_role": "destination", "rule-0-protocol": "tcp"}
    form |= {f"rule-0-{name}": value for name, value in fields.items()}
    form["csrf_token"] = csrf_from(page.text)
    return client.post(link, data=form, follow_redirects=False)


@pytest.mark.parametrize(
    ("path", "anchor"),
    [
        ("/servers/{db}", "rule-{rule}"),
        ("/servers/{web}", "rule-{rule}"),
        ("/servers/{web}/rules/confirm", "rule-{rule}"),
        ("/matrix?by=server&von=s{db}&nach=s{web}", "rule-{rule}"),
        ("/?q=10.0.20.0/24", "rule-{rule}"),
    ],
)
def test_every_page_with_the_rule_leads_to_its_form_and_back(two, path: str, anchor: str) -> None:
    client, web, db, rule = two
    page = path.format(web=web, db=db)
    link = edit_link(client.get(page).text, rule)
    assert link.startswith(f"/servers/{web}/rules/{rule}/edit")
    answer = submit(client, link, ports="8443")
    assert answer.status_code == 303, answer.text[:300]
    target = urlsplit(answer.headers["location"])
    assert target.path == urlsplit(page).path
    assert parse_qs(target.query)["msg"] == ["rule_saved"]
    assert target.fragment == anchor.format(rule=rule)
    assert "8443" in client.get(f"/servers/{web}").text


def test_form_names_the_server_and_holds_one_rule(two, repository: Repository) -> None:
    client, web, db, rule = two
    assert add_rule(client, web, peer="10.0.20.7", ports="22").status_code == 303
    page = client.get(edit_link(client.get(f"/servers/{db}").text, rule)).text
    assert ">web01.example.org</a> und bleibt dort" in page
    assert page.count("<fieldset") == 1
    assert "Weitere Regel" not in page
    # Nur die eine Regel ändert sich, die andere bleibt.
    submit(client, f"/servers/{web}/rules/{rule}/edit", ports="8443")
    assert sorted(r.ports for r in repository.list_rules(web)) == ["22", "8443"]


def test_error_keeps_the_input_and_the_way_back(two, repository: Repository) -> None:
    client, web, db, rule = two
    answer = submit(client, edit_link(client.get(f"/servers/{db}").text, rule), ports="99999")
    assert answer.status_code == 400
    assert 'value="99999"' in answer.text
    assert f'/rules/{rule}/edit?back=/firewall/servers/{db}"' in answer.text
    assert f'href="/firewall/servers/{db}#rule-{rule}">Abbrechen' in answer.text
    assert repository.list_rules(web)[0].ports == "443"


def test_form_of_another_rule_is_refused(two, repository: Repository) -> None:
    client, web, _, rule = two
    assert add_rule(client, web, peer="10.0.20.7", ports="22").status_code == 303
    other = next(r.id for r in repository.list_rules(web) if r.id != rule)
    answer = submit(client, f"/servers/{web}/rules/{rule}/edit", id=str(other), ports="1")
    assert answer.status_code == 400
    assert sorted(r.ports for r in repository.list_rules(web)) == ["22", "443"]


def test_delete_returns_to_the_page(two, repository: Repository) -> None:
    client, web, db, rule = two
    link = edit_link(client.get(f"/servers/{db}").text, rule).replace("/edit", "/delete")
    page = client.get(link)
    assert "<strong>web01.example.org</strong>" in page.text
    answer = client.post(link, data={"csrf_token": csrf_from(page.text)}, follow_redirects=False)
    assert answer.headers["location"] == f"/servers/{db}?msg=rule_deleted#referencing"
    assert not repository.list_rules(web)


def test_server_page_of_systems_offers_both(two, repository: Repository) -> None:
    client, _, db, rule = two
    with repository.database.connect() as conn:
        system = conn.execute("SELECT system_id FROM servers WHERE id = ?", (db,)).fetchone()[0]
    path = f"/systems/systems/{system}"
    page = client.get("http://testserver" + path).text
    answer = submit(client, edit_link(page, rule), ports="8443")
    assert answer.headers["location"] == f"{path}?msg=rule_saved#firewall"
    assert (
        "Regel wurde gespeichert."
        in client.get("http://testserver" + path + "?msg=rule_saved").text
    )


def test_viewer_sees_no_actions_and_cannot_open_the_form(two, repository: Repository) -> None:
    client, web, _, rule = two
    users = UserRepository(repository.database)
    users.create_user("leser", PASSWORD, ROLE_USER, must_change_password=False)
    users.set_app_role("leser", "firewall", ROLE_VIEWER)
    client.cookies.clear()
    assert login(client, "leser", PASSWORD).status_code == 303
    page = client.get(f"/servers/{web}")
    assert page.status_code == 200
    assert f"/rules/{rule}/" not in page.text
    assert client.get(f"/servers/{web}/rules/{rule}/edit").status_code == 403
    assert client.get(f"/servers/{web}/rules/{rule}/delete").status_code == 403


@pytest.mark.parametrize(
    "value",
    [
        "https://attacker.example.net/firewall/matrix",
        "//attacker.example.net/firewall/matrix",
        "/logout",
        "/firewall/servers/1/rules/2/delete",
        "/firewall/../admin",
        "/firewall/matrix?q=" + "x" * 2000,
    ],
)
def test_unknown_pages_are_no_way_back(value: str) -> None:
    assert returnto.clean(value) == ""


def test_way_back_keeps_filters_and_drops_old_messages() -> None:
    page = "/firewall/matrix?by=team&von=a+b&msg=rule_saved&grund=x"
    assert returnto.clean(page) == "/firewall/matrix?by=team&von=a+b"
