"""Server verwaltet nur Server / Systeme; das Firewall-Management hat Regeln und Client-Netze.

Geprüft: der Einstieg „Regeln anlegen“, „Alle Regeln löschen“, das Löschen in Systeme samt
Regeln, die Rechte je Anwendung, die Einschränkung auf Teams und der Rückfall ohne Systeme.
"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from infraportal.audit import AuditLog
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import FIREWALL_APP, SYSTEMS_APP
from infraportal.db import to_db_timestamp, utc_now
from infraportal.firewall.repository import Repository
from infraportal.repository import ROLE_USER, ROLE_VIEWER
from infraportal.repository import Repository as UserRepository
from infraportal.systems.repositories import SystemRepository
from infraportal.systems.repositories.systems import ensure_system

from ..certificates.conftest import make_bundle
from ..conftest import TEST_PASSWORD
from .conftest import (
    PrefixedClient,
    add_rule,
    create_server,
    csrf_from,
    login,
    server_id_from,
)
from .test_client_netze import net_id, new_net
from .test_sammelbearbeitung import confirm as bulk_confirm
from .test_sammelbearbeitung import post

PASSWORD = "Ein-anderes-Passwort-2026!"
PORTAL = "http://testserver"
NAME = "web01.example.org"
HINT = "Server anlegen und bearbeiten darf, wer in Server / Systeme die Rolle „Benutzer“ hat."


def with_two_rules(client: TestClient, **fields: str) -> int:
    server_id = server_id_from(create_server(client, **fields))
    for ports in ("443", "80"):
        assert add_rule(client, server_id, ports=ports).status_code == 303
    return server_id


def as_user(
    client: TestClient,
    repository: Repository,
    *,
    firewall: str = ROLE_USER,
    systems: str = ROLE_USER,
    teams: tuple[str, ...] | None = None,
) -> None:
    users = UserRepository(repository.database)
    users.create_user("nutzer", PASSWORD, ROLE_USER, must_change_password=False)
    users.set_app_role("nutzer", FIREWALL_APP, firewall)
    users.set_app_role("nutzer", SYSTEMS_APP, systems)
    if teams is not None:
        users.set_teams("nutzer", teams, restricted=True)
    client.cookies.clear()
    assert login(client, "nutzer", PASSWORD).status_code == 303


def add_certificate(repository: Repository) -> int:
    """Zertifikat, das auf den Server NAME verweist."""
    user = UserRepository(repository.database).authenticate("admin", TEST_PASSWORD)
    assert user is not None
    return CertificateRepository(repository.database).add_certificate(
        parse_certificate_file(make_bundle().leaf_pem).certificate,
        metadata=CertificateMetadata.validated({"system": NAME}),
        source_filename="cert.pem",
        created_by=user,
    )


def confirm(client: TestClient, url: str):
    page = client.get(url)
    assert page.status_code == 200, page.text[:1000]
    return page, client.post(url, data={"csrf_token": csrf_from(page.text)}, follow_redirects=False)


def actions(repository: Repository) -> list[tuple[str, str]]:
    return [(e.action, e.target) for e in AuditLog(repository.database).entries()]


# --- Übersicht und Seite eines Servers ----------------------------------------------------


def test_no_master_data_actions_in_the_firewall(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = with_two_rules(logged_in)
    listing = logged_in.get("/").text
    assert ">Server anlegen</a>" not in listing
    assert ">Regeln anlegen</a>" in listing
    assert ">Client-Netz anlegen</a>" in listing
    assert 'id="bulk"' not in listing  # ohne Client-Netz gibt es nichts auszuwählen
    detail = logged_in.get(f"/servers/{server_id}").text
    assert f"/firewall/servers/{server_id}/delete" not in detail
    assert ">Stammdaten bearbeiten</a>" in detail
    assert ">In Server / Systeme öffnen</a>" in detail
    token = csrf_from(detail)
    assert logged_in.get(f"/servers/{server_id}/delete").status_code == 404
    answer = logged_in.post(f"/servers/{server_id}/delete", data={"csrf_token": token})
    assert answer.status_code == 404
    assert repository.get_server(server_id) is not None


def test_bulk_edit_only_takes_client_nets(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = with_two_rules(logged_in)
    net = net_id(new_net(logged_in, owner="Team Nord"))
    listing = logged_in.get("/").text
    assert "Client-Netze bearbeiten" in listing
    assert f'value="{net}" form="bulk"' in listing
    assert f'value="{server_id}" form="bulk"' not in listing
    for key, shown in (("tenants", True), ("owner", True), ("team", False), ("network", False)):
        assert (f'<option value="{key}" data-list="bulk-list-{key}"' in listing) == shown, key
    # Auch von Hand geschickt: kein Feld der Stammdaten, kein Server.
    refused = post(logged_in, "/servers/bulk", [server_id, net], field="team", value="Netz")
    assert refused.status_code == 400
    refused = post(logged_in, "/servers/bulk", [server_id], field="tenants", value="A")
    assert "Keine Einträge ausgewählt" in refused.text
    every = post(logged_in, "/servers/bulk", [], all="1", field="tenants", value="A")
    assert "Clients Standort Nord" in every.text
    assert NAME not in every.text
    done = bulk_confirm(logged_in, "/servers/bulk", [net], field="owner", value="Team Süd")
    assert done.status_code == 303
    record = repository.get_server(net)
    assert record is not None
    assert record.owner == "Team Süd"


# --- Einstieg „Regeln anlegen“ ------------------------------------------------------------


def test_rule_start_leads_to_the_rules_or_says_what_is_missing(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = server_id_from(create_server(logged_in))
    net = net_id(new_net(logged_in))
    now = to_db_timestamp(utc_now())
    with repository.database.transaction() as conn:
        system_id = ensure_system(conn, "gemeldet.example.org", "report", now)
    page = logged_in.get("/rules/new").text
    for name in (NAME, "gemeldet.example.org"):
        assert f'<option value="{name}">' in page
    assert "Clients Standort Nord" not in page

    def start(name: str):
        return logged_in.get("/rules/new", params={"name": name}, follow_redirects=False)

    assert start(NAME.upper()).headers["location"] == f"/servers/{server_id}/rules/edit"
    assert start("Clients Standort Nord").headers["location"] == f"/servers/{net}#rules"
    form = f"/firewall/servers/new?system={system_id}&back=firewall"
    assert start("gemeldet.example.org").headers["location"] == form.removeprefix("/firewall")
    unknown = start("<b>fehlt</b>").text
    assert "gibt es nicht" in unknown
    assert "<b>fehlt</b>" not in unknown
    assert 'href="/firewall/servers/new?name=%3Cb%3Efehlt%3C%2Fb%3E&amp;back=firewall"' in unknown

    with repository.database.transaction() as conn:
        conn.execute("DELETE FROM server_addresses WHERE server_id = ?", (server_id,))
    empty = logged_in.get(f"/servers/{server_id}/rules/edit")
    assert empty.url.path == f"/firewall/servers/{server_id}/edit"
    assert "Nach dem Speichern geht es mit den Regeln weiter." in empty.text


def test_missing_master_data_is_entered_here_and_stored_once(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    now = to_db_timestamp(utc_now())
    with repository.database.transaction() as conn:
        system_id = ensure_system(conn, "gemeldet.example.org", "report", now)
    page = logged_in.get("/rules/new", params={"name": "gemeldet.example.org"})
    assert 'name="resp_owner"' in page.text  # dieselben Felder wie in Server / Systeme
    owner = re.search(r'name="resp_owner".*?<option value="(\d+)"', page.text, re.S)
    assert owner is not None
    done = logged_in.post(
        "/servers/new",
        data={
            "csrf_token": csrf_from(page.text),
            "back": "firewall",
            "system": str(system_id),
            "name": "gemeldet.example.org",
            "ip_address": "10.0.10.9",
            "team": "Betrieb",
            "resp_owner": owner.group(1),
        },
        follow_redirects=False,
    )
    server_id = SystemRepository(repository.database).system_server_id(system_id)
    assert server_id is not None
    assert done.headers["location"].startswith(f"/servers/{server_id}/rules/edit?msg=server_added")
    assert logged_in.get(f"/servers/{server_id}/rules/edit").status_code == 200
    # Ein Datensatz: Server / Systeme zeigt genau diese Angaben.
    assert SystemRepository(repository.database).count_systems() == 1
    assert "10.0.10.9" in logged_in.get(f"{PORTAL}/systems/systems/{system_id}").text
    # Von der Seite des Servers aus führt das Speichern dorthin zurück.
    edit = logged_in.get(f"/servers/{server_id}/edit").text
    assert f'href="/firewall/servers/{server_id}">Abbrechen</a>' in edit


# --- Alle Regeln löschen ------------------------------------------------------------------


def test_delete_all_rules_keeps_the_server(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = with_two_rules(logged_in)
    other = with_two_rules(logged_in, name="db01.example.org", ip_address="10.0.10.6")
    before = repository.get_server(server_id)
    url = f"/servers/{server_id}/rules/delete"
    assert logged_in.post(url, data={"csrf_token": "x"}).status_code == 403
    assert len(repository.list_rules(server_id)) == 2
    page, done = confirm(logged_in, url)
    assert "Alle 2 Firewall-Regeln" in page.text
    assert done.headers["location"] == f"/servers/{server_id}?msg=all_rules_deleted#rules"
    assert repository.list_rules(server_id) == []
    assert len(repository.list_rules(other)) == 2
    after = repository.get_server(server_id)
    assert before is not None
    assert after is not None
    assert (after.name, after.team, after.addresses) == (before.name, before.team, before.addresses)
    assert ("Firewall-Regeln löschen", f"{NAME}: alle 2 Regel(n)") in actions(repository)
    assert "Alle Regeln löschen" not in logged_in.get(f"/servers/{server_id}").text
    assert logged_in.get(url).status_code == 404


def test_client_net_keeps_its_own_delete(logged_in: PrefixedClient, repository: Repository) -> None:
    net = net_id(new_net(logged_in))
    assert add_rule(logged_in, net, peer="10.0.10.5").status_code == 303
    detail = logged_in.get(f"/servers/{net}").text
    assert "Alle Regeln löschen" not in detail
    assert logged_in.get(f"/servers/{net}/rules/delete").status_code == 404
    page, done = confirm(logged_in, f"/servers/{net}/delete")
    assert "Client-Netz löschen?" in page.text
    assert done.headers["location"] == "/?msg=net_deleted"
    assert repository.get_server(net) is None


# --- Löschen in Server / Systeme ----------------------------------------------------------


def test_systems_deletes_server_and_rules_together(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = with_two_rules(logged_in)
    systems = SystemRepository(repository.database)
    system_id = systems.server_system_id(server_id)
    page, done = confirm(logged_in, f"{PORTAL}/systems/systems/{system_id}/delete")
    assert "<strong>2 Firewall-Regeln</strong> dieses Servers werden mit gelöscht" in page.text
    assert done.headers["location"] == "/systems/?msg=deleted"
    assert repository.get_server(server_id) is None
    assert systems.count_systems() == 0
    assert repository.rule_matches() == []
    assert ("Server löschen (Inventar)", f"{NAME} mit 2 Firewall-Regel(n)") in actions(repository)


def test_a_certificate_still_blocks_and_nothing_is_lost(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = with_two_rules(logged_in)
    system_id = SystemRepository(repository.database).server_system_id(server_id)
    add_certificate(repository)
    _, refused = confirm(logged_in, f"{PORTAL}/systems/systems/{system_id}/delete")
    assert refused.status_code == 400
    assert "in 1 Zertifikat" in refused.text
    assert len(repository.list_rules(server_id)) == 2
    assert not [a for a, _ in actions(repository) if a.startswith("Server löschen")]


# --- Rechte -------------------------------------------------------------------------------


def test_without_write_access_to_systems_there_is_a_hint(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = with_two_rules(logged_in)
    system_id = SystemRepository(repository.database).server_system_id(server_id)
    as_user(logged_in, repository, systems=ROLE_VIEWER)
    detail = logged_in.get(f"/servers/{server_id}").text
    assert HINT in detail
    assert "Stammdaten bearbeiten" not in detail
    assert "In Server / Systeme öffnen" in detail
    unknown = logged_in.get("/rules/new", params={"name": "fehlt.example.org"}).text
    assert HINT in unknown
    assert "/servers/new" not in unknown
    # Auch von Hand aufgerufen oder geschickt: Es gilt das Recht in Server / Systeme.
    token = csrf_from(logged_in.get(f"/servers/{server_id}/rules/edit").text)
    for path in ("/servers/new", f"/servers/{server_id}/edit"):
        assert logged_in.get(path).status_code == 403
        data = {"csrf_token": token, "name": NAME, "ip_address": "10.0.10.99", "team": "Betrieb"}
        assert logged_in.post(path, data=data).status_code == 403
    assert logged_in.get("/servers/new/name-check").status_code == 403
    unchanged = repository.get_server(server_id)
    assert unchanged is not None
    assert unchanged.ip_address == "10.0.10.5"
    with repository.database.transaction() as conn:
        ensure_system(conn, "gemeldet.example.org", "report", to_db_timestamp(utc_now()))
    missing = logged_in.get("/rules/new", params={"name": "gemeldet.example.org"}).text
    assert "hat noch keine Stammdaten" in missing
    assert HINT in missing
    delete = f"{PORTAL}/systems/systems/{system_id}/delete"
    assert logged_in.get(delete).status_code == 403
    token = csrf_from(logged_in.get(f"/servers/{server_id}/rules/delete").text)
    assert logged_in.post(delete, data={"csrf_token": token}).status_code == 403
    bulk = logged_in.post(f"{PORTAL}/systems/bulk", data={"csrf_token": token, "id": "1"})
    assert bulk.status_code == 403
    # Die Regeln darf er löschen.
    _, done = confirm(logged_in, f"/servers/{server_id}/rules/delete")
    assert done.status_code == 303


def test_certificate_form_links_only_with_write_access(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    form = f"{PORTAL}/certmanager/certificates/{add_certificate(repository)}/edit"
    link = 'href="/systems/servers/new?back=certificates"'
    page = logged_in.get(form).text
    assert link in page
    assert HINT not in page
    as_user(logged_in, repository, systems=ROLE_VIEWER)
    page = logged_in.get(form).text
    assert link not in page
    assert HINT in page


def test_viewer_of_the_firewall_deletes_no_rules(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server_id = with_two_rules(logged_in)
    as_user(logged_in, repository, firewall=ROLE_VIEWER)
    assert "Alle Regeln löschen" not in logged_in.get(f"/servers/{server_id}").text
    assert logged_in.get("/rules/new").status_code == 403
    url = f"/servers/{server_id}/rules/delete"
    assert logged_in.get(url).status_code == 403
    # Die Meldung kommt vom Portal selbst; PrefixedClient prüft nur Seiten der Anwendung.
    answer = TestClient.request(logged_in, "POST", url, data={"csrf_token": "x"})
    assert answer.status_code == 403
    assert len(repository.list_rules(server_id)) == 2


def test_restricted_user_deletes_only_in_his_teams(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    own = with_two_rules(logged_in, team="Team A")
    foreign = with_two_rules(logged_in, name="db01.example.org", ip_address="10.0.10.6", team="B")
    systems = SystemRepository(repository.database)
    own_system, foreign_system = (systems.server_system_id(i) for i in (own, foreign))
    # Was an Regel und System hängt, geht in der Kaskade mit (Trigger in teamscope).
    for server_id in (own, foreign):
        rules = repository.list_rules(server_id)
        repository.add_rule_ticket(server_id, {"rows": []}, [rule.id for rule in rules], None)
    with repository.database.transaction() as conn:
        for number in (own_system, foreign_system):
            conn.execute(
                "INSERT INTO system_addresses (system_id, position, ip_address, prefix, network)"
                " VALUES (?, 0, '10.0.10.5', 24, '10.0.10.0/24')",
                (number,),
            )
    as_user(logged_in, repository, teams=("Team A",))
    token = csrf_from(logged_in.get(f"/servers/{own}/rules/delete").text)
    for url in (
        f"/servers/{foreign}/rules/delete",
        f"{PORTAL}/systems/systems/{foreign_system}/delete",
    ):
        assert logged_in.get(url).status_code == 404
        assert logged_in.post(url, data={"csrf_token": token}).status_code == 404
    assert "db01.example.org" not in logged_in.get("/rules/new").text
    first = repository.list_rules(own)[0]
    _, single = confirm(logged_in, f"/servers/{own}/rules/{first.id}/delete")
    assert single.status_code == 303
    _, rules_gone = confirm(logged_in, f"/servers/{own}/rules/delete")
    assert rules_gone.status_code == 303
    assert repository.list_rules(own) == []
    _, gone = confirm(logged_in, f"{PORTAL}/systems/systems/{own_system}/delete")
    assert gone.status_code == 303
    assert repository.get_server(own) is None
    assert len(repository.list_rules(foreign)) == 2
    assert systems.get_system(foreign_system or 0) is not None


# --- Rückfall ohne Server / Systeme -------------------------------------------------------


def test_without_systems_the_firewall_manages_servers(
    without_systems: PrefixedClient, repository: Repository
) -> None:
    fallback = without_systems
    empty = fallback.get("/").text
    assert 'href="/firewall/servers/new">Server anlegen</a>' in empty
    server_id = with_two_rules(fallback)
    detail = fallback.get(f"/servers/{server_id}").text
    assert f'href="/firewall/servers/{server_id}/edit">Bearbeiten</a>' in detail
    assert f'href="/firewall/servers/{server_id}/delete">Löschen</a>' in detail
    assert "/systems/" not in detail
    assert fallback.get(f"/servers/{server_id}/edit").status_code == 200
    certificate = fallback.get(
        f"{PORTAL}/certmanager/certificates/{add_certificate(repository)}/edit"
    ).text
    assert re.search(r'href="/firewall/servers/new\?back=\w+"', certificate)
    unknown = fallback.get("/rules/new", params={"name": "fehlt.example.org"}).text
    assert 'href="/firewall/servers/new?name=fehlt.example.org&amp;back=firewall"' in unknown
    listing = fallback.get("/").text
    assert f'value="{server_id}" form="bulk"' in listing
    preview = post(fallback, "/servers/bulk", [server_id], field="team", value="Netz")
    assert preview.status_code == 200
    assert "<strong>1</strong>" in preview.text
    page, done = confirm(fallback, f"/servers/{server_id}/delete")
    assert "alle 2 Firewall-Regeln" in page.text
    assert done.headers["location"] == "/?msg=server_deleted"
    assert repository.get_server(server_id) is None
