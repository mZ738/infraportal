"""Regel-Check, akzeptierte Befunde und das Bestätigen der Regeln."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from infraportal.db import to_db_timestamp, utc_now
from infraportal.firewall import rulecheck
from infraportal.firewall.repository import Repository
from infraportal.firewall.reviews import MAX_REASON, ReviewStore, add_months
from infraportal.repository import ROLE_USER, ROLE_VIEWER
from infraportal.repository import Repository as UserRepository
from infraportal.web import create_app

from .conftest import (
    PrefixedClient,
    add_rule,
    create_server,
    csrf_from,
    login,
    server_id_from,
    valid_rule,
    valid_server,
)
from .test_client_netze import net_id, new_net

PASSWORD = "Ein-anderes-Passwort-2026!"


def _codes(repository: Repository, user, *rules: dict[str, str]) -> list[tuple[str, ...]]:
    """Befunde je Regel, in der Reihenfolge der Eingabe."""
    server = repository.create_server(valid_server(), user)
    ids = [repository.add_rule(server, valid_rule(**fields), user) for fields in rules]
    found = {c.match.rule.id: c.codes for c in rulecheck.check(repository.rule_matches())}
    return [found.get(rule_id, ()) for rule_id in ids]


# --- Befunde ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "codes"),
    [
        ({"peer": "10.0.20.0/24", "ports": "443"}, ()),
        ({"peer": "10.0.0.0/16", "ports": "443"}, (rulecheck.WIDE_NET,)),
        ({"peer": "10.0.0.0/17", "ports": "443"}, ()),
        ({"peer": "10.0.20.0/24", "ports": "3389"}, ()),
        ({"peer": "10.0.20.0/23", "ports": "3389"}, (rulecheck.ADMIN_NET,)),
        # Bereich trifft einen Verwaltungsport.
        (
            {"peer": "10.0.20.0/23", "ports": "20-25"},
            (rulecheck.ADMIN_NET, rulecheck.PLAINTEXT),
        ),
        ({"peer": "10.0.20.7", "ports": "23"}, (rulecheck.PLAINTEXT,)),
        ({"peer": "10.0.20.7", "ports": "69", "protocol": "udp"}, (rulecheck.PLAINTEXT,)),
        ({"peer": "10.0.20.7", "ports": "10000-10999"}, ()),
        ({"peer": "10.0.20.7", "ports": "10000-11000"}, (rulecheck.MANY_PORTS,)),
    ],
)
def test_risky_rules(repository: Repository, user, fields, codes) -> None:
    assert _codes(repository, user, fields) == [codes]


def test_admin_port_counts_the_source_only(repository: Repository, user) -> None:
    """Der Server spricht per SSH in ein großes Netz: Die Quelle ist eine einzelne Adresse."""
    rule = {"server_role": "source", "peer": "10.0.16.0/20", "ports": "22"}
    assert _codes(repository, user, rule) == [()]


def test_covered_rules(repository: Repository, user) -> None:
    covered = (rulecheck.COVERED,)
    assert _codes(
        repository,
        user,
        {"peer": "10.0.20.0/24", "ports": "440-450"},
        {"peer": "10.0.20.9", "ports": "443"},
        {"peer": "10.0.20.9", "ports": "443,8443"},
        {"peer": "10.0.21.9", "ports": "443"},
        {"peer": "10.0.20.9", "ports": "443", "protocol": "udp"},
        {"server_role": "source", "peer": "10.0.20.9", "ports": "443"},
    ) == [(), covered, (), (), (), ()]


def test_covered_only_within_one_server(repository: Repository, user) -> None:
    for name, ip in (("db01", "10.0.10.6"), ("db02", "10.0.10.7")):
        server = repository.create_server(valid_server(name=name, ip_address=ip), user)
        repository.add_rule(server, valid_rule(ip), user)
    assert rulecheck.check(repository.rule_matches()) == []


# --- Fälligkeit ------------------------------------------------------------------------------


def test_add_months_keeps_within_the_month() -> None:
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2027, 12, 15), 12) == date(2028, 12, 15)


def _store(repository: Repository, settings, months: int) -> ReviewStore:
    return ReviewStore(repository.database, months, settings.display_timezone)


def _age(repository: Repository, rule_id: int, days: int) -> None:
    stamp = to_db_timestamp(utc_now() - timedelta(days=days))
    with repository.database.transaction() as conn:
        conn.execute("UPDATE firewall_rules SET created_at = ? WHERE id = ?", (stamp, rule_id))


def test_due_after_the_interval_until_confirmed(repository: Repository, settings, user) -> None:
    server = repository.create_server(valid_server(), user)
    old = repository.add_rule(server, valid_rule(), user)
    new = repository.add_rule(server, valid_rule(ports="8443"), user)
    _age(repository, old, 400)
    store = _store(repository, settings, 12)
    reviews = store.reviews(repository.list_rules(server))
    assert (reviews[old].due, reviews[new].due) == (True, False)
    off = _store(repository, settings, 0).reviews(repository.list_rules(server))
    assert not off[old].due

    rule = next(r for r in repository.list_rules(server) if r.id == old)
    assert store.confirm(server, {old: "2001-01-01 00:00:00"}, "ops") == 0
    assert store.confirm(server + 1, {old: rule.stamp}, "ops") == 0
    assert store.confirm(server, {old: rule.stamp}, "ops") == 1
    review = store.reviews([rule])[old]
    assert not review.due
    assert review.confirmation is not None
    assert review.confirmation.by == "ops"


# --- Seiten ----------------------------------------------------------------------------------


def _seed(client: PrefixedClient, repository: Repository) -> tuple[int, int]:
    server = server_id_from(create_server(client))
    assert add_rule(client, server, peer="10.0.0.0/16", ports="443").status_code == 303
    return server, repository.list_rules(server)[0].id


def _accept(client: PrefixedClient, server: int, rule: int, reason: str, signature: str = ""):
    page = client.get("/regelcheck").text
    if not signature:
        signature = page.split('name="signature" value="')[1].split('"')[0]
    return client.post(
        f"/servers/{server}/rules/{rule}/accept",
        data={"csrf_token": csrf_from(page), "signature": signature, "reason": reason},
        follow_redirects=False,
    )


def test_accept_with_a_reason_until_the_rule_changes(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server, rule = _seed(logged_in, repository)
    assert "sehr großes Netz" in logged_in.get(f"/regelcheck?befund={rulecheck.WIDE_NET}").text
    assert "Keine auffällige Regel mit" in logged_in.get("/regelcheck?befund=covered").text

    empty = _accept(logged_in, server, rule, " ")
    assert empty.status_code == 400
    assert "Bitte begründen" in empty.text
    long = _accept(logged_in, server, rule, "x" * (MAX_REASON + 1))
    assert long.status_code == 400
    stale = _accept(logged_in, server, rule, "passt", signature="anders")
    assert "msg=finding_changed" in stale.headers["location"]

    assert (
        "finding_accepted" in _accept(logged_in, server, rule, "Lastverteiler").headers["location"]
    )
    page = logged_in.get("/regelcheck").text
    assert "Lastverteiler" in page
    assert "Keine auffällige Regel" in page
    csv = logged_in.get("/regelcheck.csv").text
    assert "Lastverteiler" in csv

    # Andere Ports: Die Annahme zählt nicht mehr.
    with repository.database.transaction() as conn:
        conn.execute("UPDATE firewall_rules SET ports = '8443' WHERE id = ?", (rule,))
    assert "Keine auffällige Regel" not in logged_in.get("/regelcheck").text


def test_withdraw_an_acceptance(logged_in: PrefixedClient, repository: Repository) -> None:
    server, rule = _seed(logged_in, repository)
    _accept(logged_in, server, rule, "Lastverteiler")
    token = csrf_from(logged_in.get("/regelcheck").text)
    logged_in.post(f"/servers/{server}/rules/{rule}/accept/withdraw", data={"csrf_token": token})
    page = logged_in.get("/regelcheck").text
    assert "Lastverteiler" not in page
    assert "Keine auffällige Regel" not in page


def test_confirm_on_the_server_page(logged_in: PrefixedClient, repository: Repository) -> None:
    server, rule = _seed(logged_in, repository)
    page = logged_in.get(f"/servers/{server}/rules/confirm")
    assert page.status_code == 200
    assert " checked" not in page.text
    stamp = repository.list_rules(server)[0].stamp
    assert f'value="{rule}|{stamp}"' in page.text

    def send(*values: str) -> str:
        data = {"csrf_token": csrf_from(page.text), "rule": list(values)}
        answer = logged_in.post(
            f"/servers/{server}/rules/confirm", data=data, follow_redirects=False
        )
        assert answer.status_code == 303
        return answer.headers["location"]

    assert "confirm_none" in send()
    assert "confirm_none" in send("kein|wert")
    assert "confirm_changed" in send(f"{rule}|2001-01-01 00:00:00")
    assert "bestätigt " not in logged_in.get(f"/servers/{server}").text
    assert "rules_confirmed" in send(f"{rule}|{stamp}")
    assert "bestätigt " in logged_in.get(f"/servers/{server}").text


def test_due_rules_are_listed_only_with_an_interval(settings, repository: Repository, user) -> None:
    server = repository.create_server(valid_server(), user)
    _age(repository, repository.add_rule(server, valid_rule(), user), 400)
    for months, shown in ((0, False), (12, True)):
        app = create_app(replace(settings, firewall_review_months=months), start_scheduler=False)
        with PrefixedClient(app, "/firewall") as client:
            assert login(client, "ops").status_code == 303
            assert ("noch nie bestätigt" in client.get("/regelcheck").text) is shown
            assert ("nicht bestätigt." in client.get(f"/servers/{server}").text) is shown


@pytest.fixture
def people(logged_in: PrefixedClient, repository: Repository) -> dict[str, int]:
    ids = {}
    for name, ip, team in (
        ("own01.example.org", "10.0.10.5", "Team A"),
        ("foreign01.example.org", "10.0.20.5", "Netz"),
    ):
        net = ip.rsplit(".", 1)[0] + ".0/24"
        ids[name] = server_id_from(
            create_server(logged_in, name=name, ip_address=ip, network=net, team=team)
        )
        add_rule(logged_in, ids[name], peer="10.0.0.0/16", ports="443")
    ids["net"] = net_id(new_net(logged_in))
    add_rule(logged_in, ids["net"], server_role="source", peer="10.0.10.5", ports="23")
    users = UserRepository(repository.database)
    users.create_user("writer", PASSWORD, ROLE_USER, apps=["firewall"])
    users.set_teams("writer", ("Team A",), restricted=True)
    users.create_user("reader", PASSWORD, ROLE_VIEWER, apps=["firewall"])
    return ids


def test_restricted_users_see_and_change_only_their_team(
    logged_in: PrefixedClient, repository: Repository, people: dict[str, int]
) -> None:
    logged_in.cookies.clear()
    assert login(logged_in, "writer", PASSWORD).status_code == 303
    page = logged_in.get("/regelcheck").text
    assert ">own01.example.org</a>" in page
    assert ">foreign01.example.org</a>" not in page
    token = csrf_from(logged_in.get("http://testserver/account").text)
    assert (
        logged_in.get(f"/servers/{people['foreign01.example.org']}/rules/confirm").status_code
        == 404
    )
    # Das Client-Netz ist lesbar, aber gesperrt.
    net = people["net"]
    assert "unverschlüsselter Fernzugang" in page
    assert f"/servers/{net}/rules/" not in page
    rule = repository.list_rules(net)[0]
    for path, data in (
        (f"/servers/{net}/rules/confirm", {"rule": f"{rule.id}|{rule.stamp}"}),
        (f"/servers/{net}/rules/{rule.id}/accept", {"reason": "x", "signature": "x"}),
        (f"/servers/{net}/rules/{rule.id}/accept/withdraw", {}),
    ):
        answer = logged_in.post(path, data={"csrf_token": token, **data}, follow_redirects=False)
        assert answer.status_code == 403, path


def test_readers_only_look(logged_in: PrefixedClient, people: dict[str, int]) -> None:
    logged_in.cookies.clear()
    assert login(logged_in, "reader", PASSWORD).status_code == 303
    page = logged_in.get("/regelcheck").text
    assert ">own01.example.org</a>" in page
    assert "Akzeptieren<" not in page
    assert logged_in.get(f"/servers/{people['own01.example.org']}/rules/confirm").status_code == 403
