"""Portprüfung der Firewall-Regeln (seit 3.68.0): firewall/portcheck.py und die Seiten dazu."""

from __future__ import annotations

import re
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from infraportal import shared
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.firewall import portcheck
from infraportal.firewall.models import RuleMatch
from infraportal.firewall.portcheck import (
    PORT_ERROR,
    PORT_OPEN,
    PORT_REFUSED,
    PORT_TIMEOUT,
    Plan,
    PortCheckError,
    PortCheckService,
    Source,
    make_plan,
    parse_output,
    powershell_script,
    shell_script,
    single_address,
    summarize,
)
from infraportal.firewall.repository import Repository
from infraportal.systems.config import InventorySettings

from ..conftest import base_env
from .conftest import add_rule, create_server, csrf_from, server_id_from, valid_rule, valid_server

ACCOUNT = InventorySettings(enabled=True, username="inventar", password="x")


# --- Bausteine ------------------------------------------------------------------------------


def test_single_address() -> None:
    assert single_address("10.0.0.5") == "10.0.0.5"
    assert single_address("10.0.0.5/32") == "10.0.0.5"
    assert single_address("fd00::1/128") == "fd00::1"
    assert single_address("10.0.0.0/24") is None
    assert single_address("Netz Nord") is None


_NAMES = iter(range(1, 1000))


def _rule(repository: Repository, user, **fields: str):
    number = next(_NAMES)
    server_id = repository.create_server(
        valid_server(name=f"db{number:02d}", ip_address=f"10.0.10.{number + 5}"), user
    )
    rule_id = repository.add_rule(server_id, valid_rule(**fields), user)
    server = repository.get_server(server_id)
    rule = repository.get_rule(server_id, rule_id)
    assert server is not None
    assert rule is not None
    return server, rule


def test_plan_source_and_destination(repository: Repository, user) -> None:
    source = Source(7, "app01.example.org")
    server, rule = _rule(
        repository, user, server_role="source", peer="10.0.20.7", ports="443, 8000-8100"
    )
    plan = make_plan(server, rule, lambda sid, _ip: source if sid == server.id else None)
    assert plan == Plan(7, "app01.example.org", "10.0.20.7", (443, 8000))
    # Server ist Ziel: geprüft wird vom Gegenstück aus, das ein erfasster Server sein muss.
    server, rule = _rule(
        repository, user, server_role="destination", peer="10.0.20.8", ports="5432"
    )
    plan = make_plan(server, rule, lambda sid, ip: source if ip == "10.0.20.8" else None)
    assert isinstance(plan, Plan)
    assert (plan.host, plan.ports) == ("app01.example.org", (5432,))
    assert plan.target == server.ip_address


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"protocol": "udp", "server_role": "source", "peer": "10.0.20.7"}, "UDP"),
        ({"server_role": "source", "peer": "10.0.20.0/24"}, "keine einzelne Adresse"),
        ({"server_role": "destination", "peer": "10.0.20.0/24"}, "Quelle ist keine"),
        ({"server_role": "source", "peer": "10.0.20.7"}, "nicht vom Portal inventarisiert"),
    ],
)
def test_plan_untestable(repository: Repository, user, fields, reason) -> None:
    server, rule = _rule(repository, user, **fields)
    plan = make_plan(server, rule, lambda _sid, _ip: None)
    assert isinstance(plan, str)
    assert reason in plan


def test_ports_capped(repository: Repository, user) -> None:
    ports = ", ".join(str(1000 + 2 * i) for i in range(12))
    server, rule = _rule(repository, user, server_role="source", peer="10.0.20.7", ports=ports)
    plan = make_plan(server, rule, lambda _sid, _ip: Source(1, "a"))
    assert isinstance(plan, Plan)
    assert len(plan.ports) == portcheck.MAX_PORTS
    assert plan.truncated


def test_scripts_contain_only_validated_values() -> None:
    ps = powershell_script("10.0.20.7", (443, 8443), 3)
    assert "@(443, 8443)" in ps
    assert "'10.0.20.7'" in ps
    assert "InterNetwork)" in ps
    assert "InterNetworkV6" in powershell_script("fd00::1", (22,), 3)
    sh = shell_script("10.0.20.7", (443,), 3)
    assert "for p in 443;" in sh
    assert "/dev/tcp/$0/$1" in sh
    assert sh.rstrip().endswith("echo DONE")


def test_parse_and_summarize() -> None:
    output = "PORT 443 open\nPORT 8443 refused\nirgendwas\nDONE\n"
    results = parse_output(output, (443, 8443, 9000))
    assert results == {443: PORT_OPEN, 8443: PORT_REFUSED, 9000: PORT_ERROR}
    assert summarize({443: PORT_OPEN}) == ("open", "443 offen")
    assert summarize({443: PORT_OPEN, 80: PORT_TIMEOUT})[0] == "closed"
    assert summarize({443: PORT_OPEN, 80: PORT_ERROR})[0] == "error"


# --- Dienst ---------------------------------------------------------------------------------


class FakeRunner:
    def __init__(self, output: str = "PORT 443 open\nDONE") -> None:
        self.output = output
        self.calls: list[tuple[Plan, str]] = []

    def __call__(self, plan: Plan, method: str) -> str:
        self.calls.append((plan, method))
        if isinstance(self.output, Exception):
            raise self.output
        return self.output


def _linked(repository: Repository, user, *, peer: str = "10.0.20.7", ports: str = "443"):
    """Server mit verknüpftem System auf „automatisch“ und eine Regel (Server ist Quelle)."""
    server, rule = _rule(repository, user, server_role="source", peer=peer, ports=ports)
    with repository.database.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO systems (name, inventory, first_report_at, last_report_at)"
            " VALUES ('db01.example.org', 'auto', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
        )
        conn.execute("UPDATE servers SET system_id = ? WHERE id = ?", (cursor.lastrowid, server.id))
    return server, rule


def _service(repository: Repository, runner: FakeRunner) -> PortCheckService:
    return PortCheckService(
        repository.database,
        repository,
        ACCOUNT,
        runner=runner,
        resolve=lambda _host, _port: ["10.0.10.6"],
        nightly=True,
    )


NOW = datetime(2026, 12, 17, 2, 0, tzinfo=UTC)


def test_check_confirms_and_stops(repository: Repository, user) -> None:
    server, rule = _linked(repository, user)
    runner = FakeRunner()
    service = _service(repository, runner)
    assert [m.rule.id for m in service.due(NOW)] == [rule.id]
    check = service.check(server, rule, now=NOW)
    assert check.confirmed
    assert check.status == "confirmed"
    assert runner.calls[0][0].host == "db01.example.org"
    assert runner.calls[0][1] == "winrm"
    # Einmal bestätigt: nie wieder fällig, auch Tage später nicht.
    assert service.due(NOW + timedelta(days=30)) == []
    assert service.run_once(now=NOW + timedelta(days=30)) == (0, 0)


def test_a_second_run_is_skipped_while_one_is_running(repository: Repository, user) -> None:
    """Nach dem Neuaufbau prüft der alte Lauf im Thread weiter; der neue Dienst startet keinen
    zweiten daneben. „Jetzt prüfen“ einer einzelnen Regel geht trotzdem."""
    server, rule = _linked(repository, user)
    runner = FakeRunner("PORT 443 timeout\nDONE")
    new = _service(repository, runner)
    running = shared.keep(repository.database.path, "firewall.portcheck.lock", threading.Lock)
    with running:
        assert new.run_once(now=NOW) == (0, 0)
        assert runner.calls == []
        assert new.check(server, rule, now=NOW).status == "closed"
        assert len(runner.calls) == 1
    later = NOW + timedelta(hours=portcheck.RECHECK_HOURS)
    assert new.run_once(now=later) == (1, 0)
    assert len(runner.calls) == 2


def test_closed_is_due_again_next_night(repository: Repository, user) -> None:
    server, rule = _linked(repository, user)
    service = _service(repository, FakeRunner("PORT 443 timeout\nDONE"))
    check = service.check(server, rule, now=NOW)
    assert check.status == "closed"
    assert not check.confirmed
    assert check.state is not None
    assert check.state.detail == "443 keine Antwort"
    assert service.due(NOW + timedelta(hours=2)) == []
    assert len(service.due(NOW + timedelta(hours=portcheck.RECHECK_HOURS))) == 1


def test_changed_rule_loses_confirmation(repository: Repository, user) -> None:
    server, rule = _linked(repository, user)
    service = _service(repository, FakeRunner())
    service.check(server, rule, now=NOW)
    repository.update_rule(
        server.id, rule.id, valid_rule(server_role="source", peer="10.0.20.7", ports="443, 8443")
    )
    changed = repository.get_rule(server.id, rule.id)
    assert changed is not None
    check = service.overview([RuleMatch(server, changed)])[rule.id]
    assert check.status == "unchecked"
    assert [m.rule.id for m in service.due(NOW)] == [rule.id]


def test_recheck_closed_removes_confirmation(repository: Repository, user) -> None:
    server, rule = _linked(repository, user)
    runner = FakeRunner()
    service = _service(repository, runner)
    service.check(server, rule, now=NOW)
    runner.output = "PORT 443 refused\nDONE"
    check = service.check(server, rule, now=NOW + timedelta(days=1))
    assert check.status == "closed"


def test_runner_error_is_shown_without_raw_text(repository: Repository, user) -> None:
    server, rule = _linked(repository, user)
    service = _service(repository, FakeRunner(PortCheckError("Anmeldung abgelehnt")))  # type: ignore[arg-type]
    check = service.check(server, rule, now=NOW)
    assert check.status == "error"
    assert check.state is not None
    assert check.state.detail == "Anmeldung abgelehnt"


def test_blocked_address_is_not_contacted(repository: Repository, user) -> None:
    server, rule = _linked(repository, user)
    runner = FakeRunner()
    service = PortCheckService(
        repository.database, repository, ACCOUNT, runner=runner, resolve=lambda _h, _p: ["8.8.8.8"]
    )
    check = service.check(server, rule, now=NOW)
    assert check.status == "error"
    assert runner.calls == []


def test_deleted_rule_cascades(repository: Repository, user) -> None:
    server, rule = _linked(repository, user)
    _service(repository, FakeRunner()).check(server, rule, now=NOW)
    repository.delete_rule(server.id, rule.id)
    with Database(repository.database.path).connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM firewall_rule_checks").fetchone()[0] == 0


# --- Seiten ---------------------------------------------------------------------------------


@pytest.fixture
def checked(logged_in):
    """Server über das Formular, verknüpftes System auf „automatisch“, Dienst mit Attrappe."""
    server_id = server_id_from(create_server(logged_in, name="app01.example.org"))
    add_rule(logged_in, server_id, server_role="source", peer="10.0.20.7", ports="443")
    service = logged_in.app.state.firewall.state.port_check
    with service._db.transaction() as conn:
        conn.execute(
            "UPDATE systems SET inventory = 'auto' WHERE id ="
            " (SELECT system_id FROM servers WHERE id = ?)",
            (server_id,),
        )
    service._settings = ACCOUNT
    service.runner = FakeRunner()
    service.resolve = lambda _h, _p: ["10.0.10.5"]
    return logged_in, server_id, service


def test_detail_shows_status_and_check_button(checked) -> None:
    client, server_id, _service = checked
    page = client.get(f"/servers/{server_id}")
    assert "noch nicht geprüft" in page.text
    assert "Jetzt prüfen" in page.text
    rule_id = int(page.text.split('id="rule-')[1].split('"')[0])
    response = client.post(
        f"/servers/{server_id}/rules/{rule_id}/check",
        data={"csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/servers/{server_id}?msg=port_confirmed#rule-{rule_id}"
    page = client.get(f"/servers/{server_id}")
    assert "bestätigt offen" in page.text
    assert "Erneut prüfen" in page.text


def test_overview_page(checked) -> None:
    client, _server_id, _service = checked
    page = client.get("/ports")
    assert page.status_code == 200
    assert "Portprüfung" in page.text
    assert "Noch nicht geprüft" in page.text
    rule_id = int(page.text.split('id="rule-')[1].split('"')[0])
    found = re.search(r"/firewall/servers/(\d+)#rule-", page.text)
    assert found is not None
    server_id = int(found.group(1))
    assert f"/firewall/servers/{server_id}/rules/{rule_id}/edit?back=/firewall/ports" in page.text
    response = client.post(
        f"/servers/{server_id}/rules/{rule_id}/check",
        data={"csrf_token": csrf_from(page.text), "back": "ports"},
        follow_redirects=False,
    )
    assert response.headers["location"].startswith("/ports?msg=port_confirmed")


def test_check_unknown_rule_is_404(checked) -> None:
    client, server_id, _service = checked
    page = client.get(f"/servers/{server_id}")
    response = client.post(
        f"/servers/{server_id}/rules/999999/check",
        data={"csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 404


# --- Schalter für die nächtliche Prüfung (seit 3.71.0) ----------------------------------------


def test_nightly_is_off_by_default(repository: Repository, tmp_path: Path) -> None:
    """Bis 3.70.x lief die nächtliche Prüfung mit der Inventarisierung von selbst."""
    assert load_settings(base_env(tmp_path)).firewall_portcheck_nightly is False
    service = PortCheckService(repository.database, repository, ACCOUNT)
    assert service.enabled
    assert not service.nightly


def test_nightly_needs_the_inventory_account(repository: Repository) -> None:
    service = PortCheckService(
        repository.database, repository, InventorySettings(enabled=False), nightly=True
    )
    assert not service.nightly


def test_setting_switches_nightly_on(tmp_path: Path) -> None:
    env = base_env(tmp_path) | {"FIREWALL_PORTCHECK_NIGHTLY": "true"}
    assert load_settings(env).firewall_portcheck_nightly is True


def test_page_says_whether_nightly_runs(checked) -> None:
    client, _server_id, service = checked
    assert "Die nächtliche Prüfung ist ausgeschaltet" in client.get("/ports").text
    service._nightly = True
    page = client.get("/ports").text
    assert "Automatisch nachts zwischen 01:00 und 05:00 Uhr" in page
    assert "Die nächtliche Prüfung ist ausgeschaltet" not in page
    # „Jetzt prüfen“ hängt nicht am Schalter.
    service._nightly = False
    assert "Jetzt prüfen" in client.get("/ports").text


def test_overview_groups_are_tabs_with_counters(checked) -> None:
    """Ein Reiter je Stand der Prüfung."""
    client, server_id, _service = checked
    page = client.get("/ports").text
    keys = ["closed", "error", "unchecked", "confirmed", "untestable"]
    assert re.findall(r'<a id="tab-status-([a-z]+)"', page) == keys
    for key in keys:
        assert f'id="status-{key}" data-tab-panel' in page
        assert page.count(f'id="status-{key}"') == 1
    # Vorn steht der erste Reiter mit Einträgen: die eine, noch nicht geprüfte Regel.
    assert page.count("data-tab-selected") == 1
    assert (
        'href="#status-unchecked" data-tab-selected>Noch nicht geprüft'
        ' <span class="tab-count">1</span></a>' in page
    )
    assert "/-/static/tabs.js" in page
    rule_id = int(page.split('id="rule-')[1].split('"')[0])
    client.post(
        f"/servers/{server_id}/rules/{rule_id}/check",
        data={"csrf_token": csrf_from(page), "back": "ports"},
    )
    page = client.get("/ports").text
    assert 'href="#status-confirmed" data-tab-selected' in page
    confirmed = page.split('id="status-confirmed" data-tab-panel', 1)[1]
    assert f'id="rule-{rule_id}"' in confirmed.split('id="status-untestable"', 1)[0]


def test_server_page_has_tabs_and_keeps_its_anchors(checked) -> None:
    """Kopf oben, die Kästen darunter als Reiter."""
    client, server_id, _service = checked
    page = client.get(f"/servers/{server_id}").text
    tabs = re.findall(r'<a id="tab-([a-z-]+)"', page)
    assert tabs[:2] == ["rules", "referencing"]
    assert set(tabs) <= {"rules", "referencing", "monitoring", "verweise"}
    for key in tabs:
        assert f'id="{key}" data-tab-panel' in page
        assert page.count(f'id="{key}"') == 1
    # Die Regeln stehen vorn; #rule-N liegt in ihrem Bereich.
    assert (
        'href="#rules" data-tab-selected>Firewall-Regeln'
        ' <span class="tab-count">1</span></a>' in page
    )
    assert page.count("data-tab-selected") == 1
    rules = page.split('id="rules" data-tab-panel', 1)[1].split('id="referencing"', 1)[0]
    assert 'id="rule-' in rules
    assert page.index("<h1>app01.example.org") < page.index('class="page-tabs"')
    assert "/-/static/tabs.js" in page
