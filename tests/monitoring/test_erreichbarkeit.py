"""Seit 3.9.0 (Heartbeat Stufe 2): aktive Prüfungen über den Blackbox Exporter."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from infraportal import dnslookup
from infraportal.db import Database
from infraportal.monitoring import generate
from infraportal.monitoring.config import MonitoringSettings, load_monitoring_settings
from infraportal.monitoring.generate import GenerateInputs, render_all, write_all
from infraportal.monitoring.probes import (
    Check,
    CheckError,
    ProbeRepository,
    blackbox_modules,
    clean_check,
    file_sd,
    host_allowed,
    probe_targets,
)
from infraportal.monitoring.rules import RuleInputs, rule_file
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.systems.models import INVENTORY_AUTO
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, csrf_from, login, make_client

OTHER = "ein-zweites-langes-passwort"


@dataclass
class Address:
    ip: str


@dataclass
class System:
    id: int
    name: str
    inventory: str = INVENTORY_AUTO
    addresses: list[Address] = field(default_factory=list)


def bundle(tmp_path: Path, **changes: object) -> MonitoringSettings:
    return replace(
        MonitoringSettings(
            config_dir=str(tmp_path / "monitoring"),
            prometheus_url="http://prometheus:9090",
            alertmanager_url="http://alertmanager:9093",
            scrape_url="http://portal:8080/api/v1/monitoring/metrics",
            blackbox_url="http://blackbox:9115",
        ),
        **changes,
    )


def targets(systems, checks=(), parents=None, methods=None, resolve=None):
    return probe_targets(
        systems,
        list(checks),
        parents or {},
        methods=methods or {},
        winrm_port=5986,
        ssh_port=22,
        networks=(),
        resolve=resolve or (lambda host: ["10.0.0.9"]),
    )


# --- Eingaben -----------------------------------------------------------------------------------


def test_checks_are_cleaned_and_refused() -> None:
    assert clean_check(" TCP ", " 0443 ", "x") == ("tcp", "443", "")
    assert clean_check("icmp", "egal", "egal") == ("icmp", "", "")
    assert clean_check("http", "https://app.example.test/health", "  alles   gut ") == (
        "http",
        "https://app.example.test/health",
        "alles gut",
    )
    for kind, target in (
        ("tcp", "0"),
        ("tcp", "65536"),
        ("tcp", "44a"),
        ("http", "ftp://app.example.test"),
        ("http", "https://benutzer:geheim@app.example.test"),
        ("http", "https://"),
        ("http", "https://app.example.test/" + "a" * 300),
        ("dns", "x"),
    ):
        with pytest.raises(CheckError):
            clean_check(kind, target, "")
    with pytest.raises(CheckError):
        clean_check("http", "https://app.example.test", "x" * 101)


def test_only_private_or_released_addresses_are_allowed() -> None:
    assert host_allowed("10.1.2.3", ())
    assert not host_allowed("8.8.8.8", ())
    assert host_allowed("8.8.8.8", ("8.8.8.0/24",))
    assert not host_allowed("127.0.0.1", ())
    assert host_allowed("app.example.test", (), lambda host: ["10.0.0.5"])
    # Zeigt ein Name auch nur auf eine fremde Adresse, gilt er als nicht erlaubt.
    assert not host_allowed("app.example.test", (), lambda host: ["10.0.0.5", "1.1.1.1"])

    def unknown(host: str) -> list[str]:
        raise OSError("kein DNS")

    assert not host_allowed("app.example.test", (), unknown)


# --- Ziele --------------------------------------------------------------------------------------


def test_every_automatic_server_gets_a_heartbeat_on_its_query_port() -> None:
    systems = [
        System(1, "web01.example.test", addresses=[Address("10.0.0.1")]),
        System(2, "lin01.example.test", addresses=[Address("10.0.0.2")]),
        System(3, "ext01.example.test", inventory="extern"),
        System(4, "aus01.example.test", inventory="none"),
    ]
    found = targets(systems, methods={2: "ssh"})
    assert [(t.server, t.address, t.check, t.module) for t in found] == [
        ("web01.example.test", "web01.example.test:5986", "heartbeat", "tcp_connect"),
        ("lin01.example.test", "lin01.example.test:22", "heartbeat", "tcp_connect"),
    ]


def test_checks_become_targets_with_labels_and_parent() -> None:
    systems = [
        System(1, "web01.example.test", addresses=[Address("10.0.0.1")]),
        System(2, "host01.example.test", addresses=[Address("10.0.0.2")]),
    ]
    checks = [
        Check(11, 1, "tcp", "443"),
        Check(12, 1, "icmp", ""),
        Check(13, 1, "http", "https://web01.example.test/health", "alles gut"),
        Check(14, 1, "http", "https://web01.example.test/"),
    ]
    found = targets(systems, checks, parents={1: 2})
    mine = [t for t in found if t.server == "web01.example.test"]
    assert [(t.check, t.address, t.module, t.name) for t in mine] == [
        ("heartbeat", "web01.example.test:5986", "tcp_connect", "Port 5986"),
        ("port", "web01.example.test:443", "tcp_connect", "Port 443"),
        ("ping", "web01.example.test", "icmp", "Ping"),
        (
            "http",
            "https://web01.example.test/health",
            "http_keyword_13",
            "https://web01.example.test/health",
        ),
        ("http", "https://web01.example.test/", "http_2xx", "https://web01.example.test/"),
    ]
    assert {t.parent for t in mine} == {"host01.example.test"}
    entry = file_sd(mine)[1]
    assert entry == {
        "targets": ["web01.example.test:443"],
        "labels": {
            "module": "tcp_connect",
            "server": "web01.example.test",
            "server_id": "1",
            "check": "port",
            "probe": "Port 443",
            "parent": "host01.example.test",
        },
    }
    assert "parent" not in file_sd([t for t in found if t.server_id == 2])[0]["labels"]


def test_servers_and_addresses_outside_the_allowed_networks_get_no_target() -> None:
    systems = [
        System(1, "fremd.example.test", addresses=[Address("10.0.0.1"), Address("8.8.8.8")]),
        System(2, "ohne-adresse.example.test"),
        System(3, "intern.example.test", addresses=[Address("10.0.0.3")]),
    ]
    checks = [Check(31, 3, "http", "https://draussen.example.test/")]

    def resolve(host: str) -> list[str]:
        return {"ohne-adresse.example.test": ["10.0.0.2"]}.get(host, ["93.184.216.34"])

    found = targets(systems, checks, resolve=resolve)
    assert [(t.server, t.check) for t in found] == [
        ("ohne-adresse.example.test", "heartbeat"),
        ("intern.example.test", "heartbeat"),
    ]


def test_keyword_is_matched_literally() -> None:
    modules = blackbox_modules(
        [
            Check(5, 1, "http", "https://a.example.test", "Status: OK (v1.2)"),
            Check(6, 1, "tcp", "1"),
        ]
    )["modules"]
    assert set(modules) == {"tcp_connect", "icmp", "http_2xx", "http_keyword_5"}
    pattern = modules["http_keyword_5"]["http"]["fail_if_body_not_matches_regexp"]
    assert pattern == ["Status: OK \\(v1\\.2\\)"]


# --- Erzeugte Konfiguration ---------------------------------------------------------------------


def _inputs(tmp_path: Path, settings: MonitoringSettings, probes=(), checks=()) -> GenerateInputs:
    return GenerateInputs(
        settings=settings,
        rules=RuleInputs(
            settings, "https://portal.example.test", 30, True, False, False, probes=settings.probes
        ),
        receivers=[],
        receiver_secrets=lambda receiver: ("", ""),
        smtp=None,
        base_url="https://portal.example.test",
        probes=list(probes),
        checks=list(checks),
    )


def test_configuration_gets_the_blackbox_job_targets_and_modules(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    found = targets([System(1, "web01.example.test", addresses=[Address("10.0.0.1")])])
    rendered = render_all(_inputs(tmp_path, settings, found))
    write_all(settings, rendered)
    base = tmp_path / "monitoring"
    config = generate.load_generated(base / generate.PROMETHEUS_FILE)
    job = next(j for j in config["scrape_configs"] if j["job_name"] == "blackbox")
    assert job["metrics_path"] == "/probe"
    assert job["file_sd_configs"][0]["files"] == [str(base / generate.TARGETS_FILE)]
    assert {"target_label": "__address__", "replacement": "blackbox:9115"} in job["relabel_configs"]
    listed = json.loads((base / generate.TARGETS_FILE).read_text(encoding="utf-8"))
    assert listed[0]["targets"] == ["web01.example.test:5986"]
    modules = generate.load_generated(base / generate.BLACKBOX_FILE)
    assert modules["modules"]["icmp"]["prober"] == "icmp"
    # Eine geänderte Zieldatei lädt Prometheus selbst; neu geladen wird nur der Blackbox Exporter,
    # wenn sich seine Module ändern.
    again = write_all(settings, render_all(_inputs(tmp_path, settings, [])))
    assert (again.prometheus_changed, again.alertmanager_changed, again.blackbox_changed) == (
        False,
        False,
        False,
    )
    changed = write_all(
        settings,
        render_all(
            _inputs(tmp_path, settings, [], [Check(9, 1, "http", "https://a.example.test", "x")])
        ),
    )
    assert changed.blackbox_changed


def test_without_a_blackbox_exporter_nothing_changes(tmp_path: Path) -> None:
    settings = bundle(tmp_path, blackbox_url="")
    assert not settings.probes
    rendered = render_all(_inputs(tmp_path, settings))
    assert generate.TARGETS_FILE not in rendered.files
    assert generate.BLACKBOX_FILE not in rendered.files
    config = json.loads(
        "\n".join(
            line
            for line in rendered.files[generate.PROMETHEUS_FILE].splitlines()
            if not line.startswith("#")
        )
    )
    assert [job["job_name"] for job in config["scrape_configs"]] == ["portal"]
    groups = [group["name"] for group in rule_file(_inputs(tmp_path, settings).rules)["groups"]]
    assert "portal-erreichbarkeit" not in groups


def test_blackbox_address_comes_from_the_installation() -> None:
    env = {"MONITORING_BLACKBOX_URL": "http://127.0.0.1:9115/"}
    assert load_monitoring_settings(env).blackbox_url == "http://127.0.0.1:9115"
    assert not load_monitoring_settings(env).probes


def test_rules_and_inhibition_follow_the_concept(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    inputs = _inputs(tmp_path, settings)
    groups = {group["name"]: group["rules"] for group in rule_file(inputs.rules)["groups"]}
    rules = {
        (rule["alert"], rule["labels"].get("severity")): rule
        for rule in groups["portal-erreichbarkeit"]
    }
    down = rules[("ServerNichtErreichbar", "critical")]
    assert down["expr"] == (
        'probe_success{job="blackbox",check="heartbeat"} == 0'
        ' or portal_probe_success{check="heartbeat"} == 0'
    )
    assert down["for"] == "3m"
    assert rules[("PingFehlt", "warning")]["for"] == "3m"
    assert rules[("PortNichtErreichbar", "critical")]["for"] == "3m"
    assert "> 2" in rules[("HttpLangsam", "warning")]["expr"]
    assert "< 3 * 86400" in rules[("HttpZertifikatLaeuftAb", "critical")]["expr"]
    assert "< 20 * 86400" in rules[("HttpZertifikatLaeuftAb", "warning")]["expr"]
    assert ">= 4" in rules[("PruefungFlattert", "warning")]["expr"]
    assert rules[("PrueferNichtErreichbar", "warning")]["expr"] == 'up{job="blackbox"} == 0'
    # Der Ausfall noch einmal mit dem Namen im Label parent, ohne eigene Nachricht.
    assert "label_replace(" in rules[("ElternServerNichtErreichbar", "none")]["expr"]
    config = generate.alertmanager_config(inputs, generate.Rendered())
    inhibit = config["inhibit_rules"]
    assert {
        "source_matchers": ['alertname="ServerNichtErreichbar"'],
        "target_matchers": ['source="portal"', 'alertname!="ServerNichtErreichbar"'],
        "equal": ["server"],
    } in inhibit
    assert any(rule["equal"] == ["parent"] for rule in inhibit)


# --- Speicher -----------------------------------------------------------------------------------


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def _system(database: Database, name: str, ip: str = "10.0.0.1") -> int:
    report = parse_report(
        {
            "name": name,
            "fqdn": name,
            "os": {"family": "windows", "name": "Windows Server 2022"},
            "addresses": [{"ip": ip, "prefix": 24}],
            "software": [],
        }
    )
    repository = SystemRepository(database)
    system_id = repository.store_report(report).system_id
    repository.set_inventory(system_id, INVENTORY_AUTO)
    return system_id


def test_checks_are_stored_once_and_go_with_the_server(database: Database) -> None:
    probes = ProbeRepository(database)
    first = _system(database, "web01.example.test")
    check = probes.add(first, "tcp", "443")
    probes.add(first, "icmp", "")
    with pytest.raises(CheckError, match="schon"):
        probes.add(first, "tcp", "0443")
    assert [c.title for c in probes.for_system(first)] == ["Ping", "Port 443"]
    assert probes.delete(first, 9999) is None
    assert probes.delete(first + 1, check.id) is None
    assert probes.delete(first, check.id) == check
    SystemRepository(database).delete_system(first)
    assert probes.all() == []


def test_dependencies_refuse_circles(database: Database) -> None:
    probes = ProbeRepository(database)
    a = _system(database, "a.example.test", "10.0.0.1")
    b = _system(database, "b.example.test", "10.0.0.2")
    c = _system(database, "c.example.test", "10.0.0.3")
    probes.set_parent(a, b)
    probes.set_parent(b, c)
    assert probes.parents() == {a: b, b: c}
    with pytest.raises(CheckError, match="Kreis"):
        probes.set_parent(c, a)
    with pytest.raises(CheckError, match="selbst"):
        probes.set_parent(a, a)
    probes.set_parent(a, None)
    assert probes.parents() == {b: c}
    # Der Server, von dem andere abhängen, verschwindet: Die Abhängigkeit fällt weg.
    SystemRepository(database).delete_system(c)
    assert probes.parents() == {}


# --- Seiten -------------------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
        "MONITORING_BLACKBOX_URL": "http://127.0.0.1:1",
    }
    from infraportal.config import load_settings

    settings = load_settings(env)
    database = Database(settings.database_path)
    database.migrate()
    system_id = _system(database, "web01.example.test")
    monkeypatch.setattr(
        dnslookup,
        "_resolve",
        lambda name: ("10.0.0.7",) if name.startswith("app.") else ("1.1.1.1",),
    )
    with make_client(settings) as client:
        yield client, settings, database, system_id


def test_checks_are_added_on_the_server_page_and_reach_the_target_file(portal) -> None:
    client, settings, database, system_id = portal
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get(f"/systems/systems/{system_id}").text
    assert 'id="erreichbarkeit"' in page
    assert f'action="/monitoring/checks/{system_id}/add"' in page
    add = f"/monitoring/checks/{system_id}/add"
    assert client.post(add, data={"kind": "tcp", "target": "443"}).status_code == 403
    for data, message in (
        ({"kind": "tcp", "target": "443"}, "check_added"),
        ({"kind": "tcp", "target": "443"}, "check_invalid"),
        ({"kind": "tcp", "target": "99999"}, "check_invalid"),
        (
            {"kind": "http", "target": "https://app.example.test/health", "keyword": "ok"},
            "check_added",
        ),
        ({"kind": "http", "target": "https://fremd.example.test/"}, "check_blocked"),
        ({"kind": "icmp", "target": ""}, "check_added"),
    ):
        answer = client.post(add, data={**data, "csrf_token": token}, follow_redirects=False)
        assert answer.status_code == 303, data
        assert f"?msg={message}#erreichbarkeit" in answer.headers["location"], data
    page = client.get(f"/systems/systems/{system_id}").text
    assert "Port 443" in page
    assert "https://app.example.test/health" in page
    listed = json.loads(
        (Path(settings.monitoring.config_dir) / generate.TARGETS_FILE).read_text(encoding="utf-8")
    )
    assert sorted(entry["labels"]["check"] for entry in listed) == [
        "heartbeat",
        "http",
        "ping",
        "port",
    ]
    probes = client.get("/monitoring/probes").text
    assert "web01.example.test" in probes
    assert "Port 5986" in probes
    # Prometheus ist im Test nicht erreichbar: Die Seite sagt das, statt zu scheitern.
    assert "Prometheus nicht erreichbar" in probes
    check = next(c for c in ProbeRepository(database).for_system(system_id) if c.kind == "tcp")
    delete = f"/monitoring/checks/{system_id}/{check.id}/delete"
    answer = client.post(delete, data={"csrf_token": token}, follow_redirects=False)
    assert "msg=check_deleted" in answer.headers["location"]
    assert client.post(delete, data={"csrf_token": token}).status_code == 404
    assert (
        client.post(
            "/monitoring/checks/999999/add", data={"kind": "icmp", "csrf_token": token}
        ).status_code
        == 404
    )


def test_dependency_is_set_on_the_server_page(portal) -> None:
    client, _settings, database, system_id = portal
    other = _system(database, "host01.example.test", "10.0.0.2")
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    path = f"/monitoring/checks/{system_id}/parent"
    answer = client.post(
        path, data={"parent": str(other), "csrf_token": token}, follow_redirects=False
    )
    assert "msg=parent_saved" in answer.headers["location"]
    assert ProbeRepository(database).parents() == {system_id: other}
    assert f'<option value="{other}" selected>' in client.get(f"/systems/systems/{system_id}").text
    back = client.post(
        f"/monitoring/checks/{other}/parent",
        data={"parent": str(system_id), "csrf_token": token},
        follow_redirects=False,
    )
    assert "msg=parent_invalid" in back.headers["location"]
    client.post(path, data={"parent": "", "csrf_token": token})
    assert ProbeRepository(database).parents() == {}


def test_read_only_users_see_checks_but_change_nothing(portal) -> None:
    client, _settings, database, system_id = portal
    ProbeRepository(database).add(system_id, "tcp", "443")
    Repository(database).create_user("liest", OTHER, ROLE_VIEWER, apps=["monitoring", "systems"])
    assert login(client, "liest", OTHER).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get(f"/systems/systems/{system_id}").text
    assert "Port 443" in page
    assert "/monitoring/checks/" not in page
    assert client.get("/monitoring/probes").status_code == 200
    for path, data in (
        (f"/monitoring/checks/{system_id}/add", {"kind": "icmp"}),
        (f"/monitoring/checks/{system_id}/1/delete", {}),
        (f"/monitoring/checks/{system_id}/parent", {"parent": ""}),
    ):
        assert client.post(path, data={**data, "csrf_token": token}).status_code == 403, path


def test_server_page_without_monitoring_access_shows_no_checks(portal) -> None:
    client, _settings, database, system_id = portal
    Repository(database).create_user("nur-server", OTHER, ROLE_VIEWER, apps=["systems"])
    assert login(client, "nur-server", OTHER).status_code == 303
    assert 'id="erreichbarkeit"' not in client.get(f"/systems/systems/{system_id}").text
