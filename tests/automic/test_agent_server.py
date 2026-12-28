"""Seit 4.13.0: vom Agenten eines Laufs zum Server: Rechnung, Anzeige, Label ``server_id``.

Seit 5.0.0 sagen zwei Einstellungen, wo der Servername im Namen des Agenten steht. Die
meisten Tests hier laufen mit der Regel von 4.13.0 (Trennzeichen ``_``, 2 Teile), die
neuen am Ende mit der Vorgabe und mit anderen Werten."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.automic.agents import AgentServer, ServerIndex, host_of
from infraportal.automic.client import parse_run
from infraportal.automic.config import load_automic_settings
from infraportal.automic.evaluate import Absent, Evaluation, Overdue, Profile, Unusual, evaluate
from infraportal.automic.metrics import automic_families
from infraportal.automic.repository import AutomicRepository, Run
from infraportal.db import Database, utc_now
from infraportal.env import ConfigError
from infraportal.integrations.prometheus.exposition import render
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import DEFINITIONS, SettingsStore, resolve_settings
from infraportal.systems.owners import OwnerStore
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, load_settings_api, login, make_client
from ..kern.test_settings_home import host_client, save
from .fake import NOW, SETTINGS, row
from .test_web import OTHER, READ, env

AGENT = "WIN_PROD_APP01.FIRMA.EXAMPLE"
SERVER = "app01.firma.example"
APP01 = AgentServer(7, SERVER, owner="anna", deputy="ben")
DB01 = AgentServer(8, "db01.firma.example")
OLD_RULE = {"separator": "_", "parts_before_name": 2}
"""Die feste Regel von 4.13.0 bis 4.14.x, seit 5.0.0 eine Einstellung."""
INDEX = ServerIndex([APP01, DB01], **OLD_RULE)


def run(*args: object, **kwargs: object) -> Run:
    return Run(**parse_run(row(*args, **kwargs)).__dict__)  # type: ignore[arg-type]


# --- Rechnung ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("agent", "host"),
    [
        (AGENT, "APP01.FIRMA.EXAMPLE"),
        ("UNIX_TEST_db01.firma.example", "db01.firma.example"),
        # Alles nach dem zweiten Unterstrich gehört zum Namen, auch weitere Unterstriche.
        ("WIN_PROD_APP_01.FIRMA.EXAMPLE", "APP_01.FIRMA.EXAMPLE"),
        ("  WIN_PROD_APP01.FIRMA.EXAMPLE. ", "APP01.FIRMA.EXAMPLE"),
        ("AGENT01", ""),
        ("WIN_APP01.FIRMA.EXAMPLE", ""),
        ("WIN_PROD_", ""),
        ("", ""),
    ],
)
def test_host_is_everything_after_the_second_underscore(agent: str, host: str) -> None:
    assert host_of(agent, "_", 2) == host


def test_agent_finds_its_server_whatever_the_case() -> None:
    assert INDEX.find(AGENT) == APP01
    assert INDEX.find("unix_test_DB01.Firma.Example") == DB01
    upper = ServerIndex([AgentServer(1, "APP01.FIRMA.EXAMPLE")], **OLD_RULE)
    assert upper.find("win_prod_app01.firma.example") == AgentServer(1, "APP01.FIRMA.EXAMPLE")


def test_no_server_without_a_clear_match() -> None:
    assert INDEX.find("WIN_PROD_FREMD.FIRMA.EXAMPLE") is None
    assert INDEX.find("AGENT01") is None
    assert INDEX.find("WIN_APP01.FIRMA.EXAMPLE") is None
    assert INDEX.find("") is None
    # Nur der volle Name zählt, nicht der kurze.
    assert INDEX.find("WIN_PROD_APP01") is None
    assert ServerIndex(**OLD_RULE).find(AGENT) is None


def test_server_with_an_underscore_in_its_name() -> None:
    index = ServerIndex([AgentServer(3, "app_01.firma.example")], **OLD_RULE)
    assert index.find("WIN_PROD_APP_01.FIRMA.EXAMPLE") == AgentServer(3, "app_01.firma.example")
    assert index.find("WIN_PROD_01.FIRMA.EXAMPLE") is None


def test_reported_fqdn_counts_and_two_servers_mean_none() -> None:
    by_fqdn = ServerIndex(
        [AgentServer(4, "alt.firma.example", fqdn="APP01.firma.example")], **OLD_RULE
    )
    assert by_fqdn.find(AGENT) is not None
    # Derselbe Server unter Name und gemeldetem Namen ist einer, nicht zwei.
    same = ServerIndex([AgentServer(5, SERVER, fqdn="APP01.FIRMA.EXAMPLE")], **OLD_RULE)
    assert same.find(AGENT) == AgentServer(5, SERVER, fqdn="APP01.FIRMA.EXAMPLE")
    twice = ServerIndex(
        [AgentServer(4, "alt.firma.example", fqdn=SERVER), AgentServer(5, SERVER)], **OLD_RULE
    )
    assert twice.find(AGENT) is None


# --- Messwerte --------------------------------------------------------------------------------


def _evaluation() -> Evaluation:
    profile = Profile(runs=30, median=600.0, q1=540.0, q3=660.0, upper=1020.0, lower=180.0)
    absent = Absent(
        "JOBS.AUS",
        "JOBS",
        NOW - timedelta(hours=3),
        timedelta(hours=1),
        timedelta(hours=2, minutes=15),
        timedelta(hours=3),
    )
    return Evaluation(
        now=NOW,
        failed=[
            run(1, "JOBS.FEHLER", status=1800, status_text="ENDED_NOT_OK", agent=AGENT),
            run(2, "JOBS.OHNE", status=1800, status_text="ENDED_NOT_OK"),
        ],
        overdue=[
            Overdue(
                run(3, "JOBS.HAENGT", end=None, status=1550, agent=AGENT),
                timedelta(hours=5),
                timedelta(hours=4),
                False,
            )
        ],
        absent=[
            Absent(**{**absent.__dict__, "agent": AGENT}),
            Absent(**{**absent.__dict__, "name": "JOBS.AUS2", "agent": "AGENT01"}),
        ],
        unusual=[Unusual(run(4, "JOBS.LANG", end=None, agent=AGENT), "lang", 2000, profile)],
        fetched=True,
    )


def test_series_of_assigned_runs_carry_the_server() -> None:
    text = render(automic_families(_evaluation(), SETTINGS, INDEX.find))
    assert (
        'portal_automic_run_failed{name="JOBS.FEHLER",run_id="1",server="app01.firma.example",'
        'server_id="7",status="1800",status_text="ENDED_NOT_OK",type="JOBS"} 1'
    ) in text
    assert (
        'portal_automic_run_overdue_seconds{limit_seconds="14400",name="JOBS.HAENGT",'
        'run_id="3",server="app01.firma.example",server_id="7",type="JOBS"} 18000'
    ) in text
    assert (
        'portal_automic_job_absent_seconds{name="JOBS.AUS",server="app01.firma.example",'
        'server_id="7",type="JOBS",usual_seconds="3600"} 10800'
    ) in text
    assert (
        'portal_automic_run_unusual_seconds{kind="lang",median_seconds="600",name="JOBS.LANG",'
        'run_id="4",server="app01.firma.example",server_id="7",type="JOBS"} 2000'
    ) in text
    # Der Zeitpunkt des Fehllaufs hängt nur an run_id: Die Vorlage des Alarms liest ihn so.
    assert 'portal_automic_run_failed_timestamp_seconds{run_id="1"}' in text


def test_series_without_a_server_stay_as_they_were() -> None:
    """Ohne Zuordnung dieselbe Reihe wie vor 4.13.0: kein Alarm wechselt seine Labels."""
    text = render(automic_families(_evaluation(), SETTINGS, INDEX.find))
    plain = (
        'portal_automic_run_failed{name="JOBS.OHNE",run_id="2",status="1800",'
        'status_text="ENDED_NOT_OK",type="JOBS"} 1'
    )
    assert plain in text
    assert (
        'portal_automic_job_absent_seconds{name="JOBS.AUS2",type="JOBS",usual_seconds="3600"}'
        in text
    )
    without = render(automic_families(_evaluation(), SETTINGS))
    assert "server_id" not in without
    assert plain in without


# --- Mit dem Portal ---------------------------------------------------------------------------


def _system(database: Database, name: str = SERVER, team: str = "") -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    number = SystemRepository(database).store_report(report).system_id
    if team:
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
                " VALUES (?, ?, ?, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
                (number, name, team),
            )
    return number


def _user(database: Database, name: str, apps: tuple[str, ...]) -> int:
    Repository(database).create_user(name, OTHER, ROLE_USER, apps=list(apps))
    with database.connect() as conn:
        return int(conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0])


def _fill(database: Database) -> None:
    now = utc_now()
    repository = AutomicRepository(database)
    runs = [
        row(
            1,
            "JOBS.FEHLER",
            status=1800,
            status_text="ENDED_NOT_OK",
            activation=now - timedelta(minutes=30),
            agent=AGENT,
        ),
        row(
            2,
            "JOBS.HAENGT",
            status=1550,
            end=None,
            status_text="Active",
            activation=now - timedelta(hours=5),
            agent=AGENT,
        ),
        row(3, "JOBS.GUT", activation=now - timedelta(minutes=10)),
    ]
    repository.store([parse_run(item) for item in runs], now=now)
    repository.record_fetch(now, ok=True, kind="initial", rows=3, message="3 Läufe gelesen")


@pytest.fixture
def portal(tmp_path: Path):
    settings = load_settings_api(
        env(
            tmp_path,
            API_READ_TOKEN="r" * 40,
            AUTOMIC_TEAM_RULES="JOBS.* = Betrieb",
            AUTOMIC_AGENT_PARTS="2",
        )
    )
    with make_client(settings) as client:
        database = Database(settings.database_path)
        system = _system(database, team="Betrieb")
        anna = _user(database, "anna", ("systems",))
        ben = _user(database, "ben", ("systems",))
        OwnerStore(database).save(system, owner_id=anna, deputy_id=ben, note="", by="admin")
        _fill(database)
        yield client, database, system


def _pages(client: TestClient) -> list[str]:
    return [client.get(path).text for path in ("/automic/", "/automic/runs", "/automic/runs/1")]


def test_agent_links_to_its_server_with_owner_and_deputy(portal) -> None:
    client, _database, system = portal
    assert login(client).status_code == 303
    link = f'<a href="/systems/systems/{system}" title="Server {SERVER}">{AGENT}</a>'
    for page in _pages(client):
        assert link in page
        assert "anna · Vertretung ben" in page
    # Ein Agent ohne Servernamen bleibt Text.
    runs = client.get("/automic/runs").text
    assert '<td data-label="Agent" class="hide-lt-1050">AGENT01</td>' in runs


def test_no_link_without_the_application_systems(portal) -> None:
    client, database, system = portal
    _user(database, "nur-automic", ("automic",))
    assert login(client, "nur-automic", OTHER).status_code == 303
    for page in _pages(client):
        assert AGENT in page
        assert f"/systems/systems/{system}" not in page
        assert "Vertretung ben" not in page


def test_restricted_user_gets_the_link_only_for_own_servers(portal) -> None:
    client, database, system = portal
    foreign = _system(database, "db01.firma.example", team="Einkauf")
    AutomicRepository(database).store(
        [
            parse_run(
                row(
                    9,
                    "JOBS.FREMDER.SERVER",
                    activation=utc_now() - timedelta(minutes=5),
                    agent="WIN_PROD_DB01.FIRMA.EXAMPLE",
                )
            )
        ]
    )
    _user(database, "betrieb", ("automic", "systems"))
    Repository(database).set_teams("betrieb", ("Betrieb",), restricted=True)
    assert login(client, "betrieb", OTHER).status_code == 303
    runs = client.get("/automic/runs").text
    assert f'<a href="/systems/systems/{system}"' in runs
    assert "WIN_PROD_DB01.FIRMA.EXAMPLE" in runs
    assert f"/systems/systems/{foreign}" not in runs


def test_metrics_endpoint_labels_runs_with_their_server(portal) -> None:
    client, _database, system = portal
    text = client.get("/api/v1/monitoring/metrics", headers=READ).text
    assert (
        f'portal_automic_run_failed{{name="JOBS.FEHLER",run_id="1",sachgebiet="Betrieb",'
        f'server="{SERVER}",server_id="{system}",status="1800"'
    ) in text
    assert f'name="JOBS.HAENGT",run_id="2",sachgebiet="Betrieb",server="{SERVER}"' in text
    # Dieselbe Nummer wie an den Reihen des Servers: Darüber gehört der Alarm zu ihm.
    assert "portal_system_info{" in text
    assert f'server_id="{system}"' in text.split("portal_system_info{", 1)[1].split("\n", 1)[0]


def test_absent_job_takes_the_agent_of_its_last_run(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    repository = AutomicRepository(database)
    runs = [
        row(
            number,
            "JOBS.STUENDLICH",
            activation=NOW - timedelta(hours=30 - number),
            agent="AGENT01" if number < 20 else AGENT,
        )
        for number in range(1, 21)
    ]
    repository.store([parse_run(item) for item in runs], now=NOW)
    assert repository.last_agents(["JOBS.STUENDLICH", "JOBS.NIE"]) == {"JOBS.STUENDLICH": AGENT}
    assert repository.last_agents([]) == {}
    result = evaluate(repository, SETTINGS, NOW)
    assert [(job.name, job.agent) for job in result.absent] == [("JOBS.STUENDLICH", AGENT)]


# --- Seit 5.0.0: Wo der Servername steht, ist eine Einstellung --------------------------------

NEW_AGENT = "AGENT_X_APP01.EXAMPLE.COM"
NEW_SERVER = "app01.example.com"


@pytest.mark.parametrize(
    ("agent", "separator", "parts", "host"),
    [
        # 0 Teile (Vorgabe): der ganze Name, das Trennzeichen spielt keine Rolle.
        ("APP01.EXAMPLE.COM", "_", 0, "APP01.EXAMPLE.COM"),
        (NEW_AGENT, "_", 0, NEW_AGENT),
        ("  app01.example.com. ", "_", 0, "app01.example.com"),
        ("APP01.EXAMPLE.COM", "", 0, "APP01.EXAMPLE.COM"),
        # 2 Teile mit Unterstrich: die Regel von 4.13.0.
        (NEW_AGENT, "_", 2, "APP01.EXAMPLE.COM"),
        ("AGENT_X_APP_01.EXAMPLE.COM", "_", 2, "APP_01.EXAMPLE.COM"),
        # Andere Zahl, anderes Trennzeichen, Trennzeichen aus mehreren Zeichen.
        ("AG_APP01.EXAMPLE.COM", "_", 1, "APP01.EXAMPLE.COM"),
        ("AG-PRD-APP01.EXAMPLE.COM", "-", 2, "APP01.EXAMPLE.COM"),
        ("AG--PRD--APP-01.EXAMPLE.COM", "--", 2, "APP-01.EXAMPLE.COM"),
        ("A_B_C_APP01.EXAMPLE.COM", "_", 3, "APP01.EXAMPLE.COM"),
        # Ein Unterstrich ist kein Trennzeichen, wenn ein anderes eingestellt ist.
        (NEW_AGENT, "-", 2, ""),
        # Zu wenige Teile, nichts nach dem letzten Trennzeichen, Leerwerte.
        ("AG_APP01.EXAMPLE.COM", "_", 2, ""),
        ("APP01.EXAMPLE.COM", "_", 1, ""),
        ("AGENT_X_", "_", 2, ""),
        ("AGENT_X_ . ", "_", 2, ""),
        ("", "_", 0, ""),
        ("   ", "_", 0, ""),
        ("", "_", 2, ""),
        (NEW_AGENT, "", 2, ""),
    ],
)
def test_host_follows_separator_and_parts(
    agent: str, separator: str, parts: int, host: str
) -> None:
    assert host_of(agent, separator, parts) == host


def test_default_is_the_whole_agent_name() -> None:
    assert host_of(NEW_AGENT) == NEW_AGENT
    server = AgentServer(1, NEW_SERVER)
    index = ServerIndex([server])
    assert index.find("APP01.EXAMPLE.COM") == server
    assert index.find("app01.example.com.") == server
    # Mit der Vorgabe gehört ein Agent mit Teilen davor zu keinem Server: geraten wird nicht.
    assert index.find(NEW_AGENT) is None
    assert ServerIndex([server], separator="_", parts_before_name=2).find(NEW_AGENT) == server
    assert ServerIndex([server], separator="-", parts_before_name=2).find(NEW_AGENT) is None


def test_settings_default_and_values() -> None:
    plain = load_automic_settings({})
    assert (plain.agent_separator, plain.agent_parts) == ("_", 0)
    empty = load_automic_settings({"AUTOMIC_AGENT_SEPARATOR": " ", "AUTOMIC_AGENT_PARTS": ""})
    assert (empty.agent_separator, empty.agent_parts) == ("_", 0)
    old = load_automic_settings({"AUTOMIC_AGENT_SEPARATOR": "_", "AUTOMIC_AGENT_PARTS": "2"})
    assert (old.agent_separator, old.agent_parts) == ("_", 2)
    other = load_automic_settings({"AUTOMIC_AGENT_SEPARATOR": "--", "AUTOMIC_AGENT_PARTS": "9"})
    assert (other.agent_separator, other.agent_parts) == ("--", 9)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("AUTOMIC_AGENT_PARTS", "10", "eine ganze Zahl von 0 bis 9"),
        ("AUTOMIC_AGENT_PARTS", "-1", "eine ganze Zahl von 0 bis 9"),
        ("AUTOMIC_AGENT_PARTS", "zwei", "eine ganze Zahl von 0 bis 9"),
        ("AUTOMIC_AGENT_PARTS", "1.5", "eine ganze Zahl von 0 bis 9"),
        ("AUTOMIC_AGENT_PARTS", "+2", "eine ganze Zahl von 0 bis 9"),
        ("AUTOMIC_AGENT_SEPARATOR", "______", "1 bis 5 Zeichen ohne Leerzeichen"),
        ("AUTOMIC_AGENT_SEPARATOR", "_ _", "1 bis 5 Zeichen ohne Leerzeichen"),
    ],
)
def test_invalid_settings_name_the_field_and_the_rule(key: str, value: str, message: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load_automic_settings({key: value})
    assert str(caught.value).startswith(f"{key}: ")
    assert message in str(caught.value)


def test_both_settings_belong_to_the_application_with_a_neutral_example() -> None:
    found = {d.key: d for d in DEFINITIONS if d.key.startswith("AUTOMIC_AGENT_")}
    assert sorted(found) == ["AUTOMIC_AGENT_PARTS", "AUTOMIC_AGENT_SEPARATOR"]
    assert {d.group for d in found.values()} == {"Agent und Server"}
    assert all(d.app == "automic" and d.gui_only for d in found.values())
    assert (found["AUTOMIC_AGENT_PARTS"].default, found["AUTOMIC_AGENT_PARTS"].kind) == ("0", "int")
    assert found["AUTOMIC_AGENT_SEPARATOR"].default == "_"
    text = found["AUTOMIC_AGENT_PARTS"].help
    assert "AGENT_APP01.EXAMPLE.COM" in text
    assert "app01.example.com" in text
    # Das Beispiel am Feld stimmt mit der Rechnung überein.
    assert host_of("AGENT_APP01.EXAMPLE.COM", "_", 1).casefold() == "app01.example.com"


def _portal_with(tmp_path: Path, agents: tuple[str, ...], **settings_env: str):
    settings = load_settings_api(env(tmp_path, API_READ_TOKEN="r" * 40, **settings_env))
    client = make_client(settings)
    database = Database(settings.database_path)
    now = utc_now()
    runs = [
        row(
            number,
            f"JOBS.FEHLER{number}",
            status=1800,
            status_text="ENDED_NOT_OK",
            activation=now - timedelta(minutes=30),
            agent=agent,
        )
        for number, agent in enumerate(agents, 1)
    ]
    return client, database, [parse_run(item) for item in runs], now


@pytest.mark.parametrize(
    ("settings_env", "linked", "plain"),
    [
        # Vorgabe einer neuen Installation: Der ganze Name des Agenten ist der Servername.
        ({}, "APP01.EXAMPLE.COM", NEW_AGENT),
        ({"AUTOMIC_AGENT_PARTS": "2"}, NEW_AGENT, "APP01.EXAMPLE.COM"),
        (
            {"AUTOMIC_AGENT_PARTS": "1", "AUTOMIC_AGENT_SEPARATOR": "-"},
            "AG-APP01.EXAMPLE.COM",
            NEW_AGENT,
        ),
    ],
)
def test_setting_reaches_pages_and_alert_labels(
    tmp_path: Path, settings_env: dict[str, str], linked: str, plain: str
) -> None:
    client, database, runs, now = _portal_with(tmp_path, (linked, plain), **settings_env)
    with client:
        system = _system(database, NEW_SERVER)
        repository = AutomicRepository(database)
        repository.store(runs, now=now)
        repository.record_fetch(now, ok=True, kind="initial", rows=2, message="2 Läufe gelesen")
        assert login(client).status_code == 303
        link = f'<a href="/systems/systems/{system}" title="Server {NEW_SERVER}">{linked}</a>'
        for path in ("/automic/", "/automic/runs", "/automic/runs/1"):
            assert link in client.get(path).text
        listing = client.get("/automic/runs").text
        assert f">{plain}</td>" in listing
        assert f">{plain}</a>" not in listing
        text = client.get("/api/v1/monitoring/metrics", headers=READ).text
        failed = [
            line for line in text.splitlines() if line.startswith("portal_automic_run_failed{")
        ]
        assert len(failed) == 2
        with_server = [line for line in failed if 'name="JOBS.FEHLER1"' in line]
        without = [line for line in failed if 'name="JOBS.FEHLER2"' in line]
        assert f'server="{NEW_SERVER}",server_id="{system}"' in with_server[0]
        assert "server_id" not in without[0]


def test_admin_changes_the_rule_in_the_settings(tmp_path: Path) -> None:
    values = base_env(tmp_path)
    with host_client(values) as admin:
        login(admin)
        page = admin.get("/admin/settings?app=automic").text
        assert "Agent und Server" in page
        assert "Teile vor dem Servernamen" in page
        assert "AGENT_APP01.EXAMPLE.COM" in page
        assert resolve_settings(values)[0].automic.agent_parts == 0
        saved = save(admin, AUTOMIC_AGENT_PARTS="2", AUTOMIC_AGENT_SEPARATOR="-")
        assert saved.status_code == 303
        settings = resolve_settings(values)[0]
        assert (settings.automic.agent_separator, settings.automic.agent_parts) == ("-", 2)
        stored = SettingsStore(Database(Path(values["DATABASE_PATH"]))).values()
        assert (stored["AUTOMIC_AGENT_SEPARATOR"], stored["AUTOMIC_AGENT_PARTS"]) == ("-", "2")
        # Ein leeres Feld heißt Vorgabe.
        assert save(admin, AUTOMIC_AGENT_PARTS="", AUTOMIC_AGENT_SEPARATOR="").status_code == 303
        settings = resolve_settings(values)[0]
        assert (settings.automic.agent_separator, settings.automic.agent_parts) == ("_", 0)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("AUTOMIC_AGENT_PARTS", "10", "eine ganze Zahl von 0 bis 9"),
        ("AUTOMIC_AGENT_PARTS", "zwei", "eine ganze Zahl von 0 bis 9"),
        ("AUTOMIC_AGENT_SEPARATOR", "______", "1 bis 5 Zeichen ohne Leerzeichen"),
        ("AUTOMIC_AGENT_SEPARATOR", "_ _", "1 bis 5 Zeichen ohne Leerzeichen"),
    ],
)
def test_invalid_rule_is_refused_at_its_field(
    tmp_path: Path, key: str, value: str, message: str
) -> None:
    values = base_env(tmp_path)
    with host_client(values) as admin:
        login(admin)
        response = save(admin, **{key: value})
        assert response.status_code == 400
        assert f'<a href="#{key}">' in response.text
        assert f'id="{key}-error"' in response.text
        assert message in response.text
        assert key not in SettingsStore(Database(Path(values["DATABASE_PATH"]))).values()
