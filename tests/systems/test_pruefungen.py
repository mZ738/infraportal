"""Seit 2.15.0: Prüfungen je Server (Dienste, Support-Ende, Zertifikate, Aufgaben, Neustarts,
Defender) und die neuen Teile der Meldung."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.systems.checks import (
    SUPPORT_ENDED,
    SUPPORT_ENDING,
    SUPPORT_OK,
    CheckService,
    failed_tasks,
    is_windows_task,
    support_end,
)
from infraportal.systems.config import CheckSettings, load_check_settings
from infraportal.systems.models import ScheduledTask
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, login
from .conftest import AUTH, READ_AUTH, REPORT, report

NOW = datetime.now(UTC).replace(microsecond=0)
FQDN = "web01.firma.example"


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def service(name: str, **changes: object) -> dict:
    entry = {
        "name": name,
        "display_name": name.title(),
        "status": "Stopped",
        "start_type": "Automatic",
        "account": "LocalSystem",
        "path": f'"D:\\Apps\\{name}\\{name}.exe"',
        "trigger": False,
    }
    entry.update(changes)
    return entry


def task(path: str, result: object, **changes: object) -> dict:
    entry = {
        "path": path,
        "enabled": True,
        "state": "Ready",
        "last_run": stamp(NOW - timedelta(hours=3)),
        "last_result": result,
        "next_run": stamp(NOW + timedelta(hours=21)),
        "missed": "0",
        "account": "S-1-5-18",
    }
    entry.update(changes)
    return entry


def certificate(sha_byte: str, thumb_byte: str, not_after: datetime, **changes: object) -> dict:
    entry = {
        "store": "My",
        "sha256": sha_byte * 32,
        "thumbprint": thumb_byte * 20,
        "subject": f"CN=dienst-{sha_byte}.firma.example",
        "issuer": "CN=Firmen-CA",
        "not_before": "2025-01-01T00:00:00Z",
        "not_after": stamp(not_after),
        "serial": "01",
        "friendly_name": "",
        "private_key": True,
        "dns": [f"dienst-{sha_byte}.firma.example"],
    }
    entry.update(changes)
    return entry


def full_report(**changes: object) -> dict:
    """Meldung mit allem, was 2.15.0 prüft, und je Prüfung genau einem Treffer."""
    data = report(
        services=[
            service("appdienst"),
            service("laeuft", status="Running"),
            service("ausloeser", trigger=True),
            service("manuell", start_type="Manual"),
            service("wuauserv", path="C:\\Windows\\system32\\svchost.exe -k netsvcs"),
        ],
        tasks=[
            task("\\Sicherung", "-2147024894"),
            task("\\Bericht", "0"),
            task("\\Laeuft", "267009", state="Running"),
            task("\\Aus", "1", enabled=False),
            task("\\MicrosoftEdgeUpdateTaskMachineCore{X}", "1"),
            task("\\Neu", "267011", last_run=""),
        ],
        events=[
            {
                "time": stamp(NOW - timedelta(days=2)),
                "id": "41",
                "source": "Microsoft-Windows-Kernel-Power",
            },
            {"time": stamp(NOW - timedelta(days=9)), "id": "6008", "source": "EventLog"},
        ],
        certificates=[
            certificate("aa", "11", NOW + timedelta(days=10)),
            certificate("bb", "22", NOW + timedelta(days=200)),
            certificate("cc", "33", NOW - timedelta(days=5)),
            certificate("dd", "44", NOW - timedelta(days=5)),
            certificate(
                "ee", "55", NOW + timedelta(days=3), subject="CN=selbst", issuer="CN=selbst"
            ),
        ],
        iis=[
            {
                "site": "Portal",
                "state": "Started",
                "protocol": "https",
                "binding": "*:443:web01.firma.example",
                "host": "",
                "thumbprint": "33" * 20,
                "store": "MY",
            },
            {
                "site": "Portal",
                "state": "Started",
                "protocol": "http",
                "binding": "*:80:",
                "host": "",
                "thumbprint": "",
                "store": "",
            },
        ],
        defender={
            "state": "present",
            "mode": "Normal",
            "realtime": False,
            "signature_updated": stamp(NOW - timedelta(days=1)),
            "source": "cim",
        },
        missing=[],
    )
    data.update(changes)
    return data


# --- Meldung ------------------------------------------------------------------------------------


def test_new_parts_are_parsed_and_none_means_not_reported() -> None:
    parsed = parse_report(full_report())
    assert [t.path for t in parsed.tasks][:2] == ["\\Aus", "\\Bericht"]
    sicherung = next(t for t in parsed.tasks if t.path == "\\Sicherung")
    assert sicherung.last_result == -2147024894
    assert sicherung.result_hex == "0x80070002"
    assert sicherung.name == "Sicherung"
    assert sicherung.folder == "\\"
    assert next(t for t in parsed.tasks if t.path == "\\Neu").last_run is None
    assert [e.event_id for e in parsed.events] == [41, 6008]
    assert parsed.iis[0].host == "web01.firma.example"
    assert parsed.iis[0].thumbprint == "33" * 20
    assert parsed.defender.realtime is False
    assert next(s for s in parsed.services if s.name == "ausloeser").trigger_start is True
    assert parsed.certificates[0].thumbprint
    plain = parse_report(report())
    assert plain.tasks is None
    assert plain.events is None
    assert plain.iis is None
    assert plain.defender is None
    assert plain.missing == ()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"tasks": {}}, "tasks: Liste erwartet"),
        ({"tasks": [{"path": ""}]}, "tasks[0]: path erwartet"),
        ({"tasks": [task("\\A", "x")]}, "tasks[0].last_result: Zahl erwartet"),
        ({"events": [{"time": "", "id": 41}]}, "events[0]: time und id erwartet"),
        ({"iis": [{"site": "A", "thumbprint": "12"}]}, "iis[0].thumbprint: SHA-1"),
        ({"defender": {"state": "irgendwie"}}, "defender.state: present oder absent"),
        ({"missing": "IIS"}, "missing: Liste erwartet"),
    ],
)
def test_invalid_new_parts_name_the_field(changes: dict, message: str) -> None:
    with pytest.raises(ReportError, match=message.replace("[", r"\[").replace("]", r"\]")):
        parse_report(report(**changes))


# --- Support-Ende -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "version", "build", "product", "ends"),
    [
        (
            "Microsoft Windows Server 2025 Standard",
            "24H2",
            "26100",
            "Windows Server 2025",
            date(2034, 11, 14),
        ),
        (
            "Windows Server 2022 Datacenter",
            "21H2",
            "20348",
            "Windows Server 2022",
            date(2031, 10, 14),
        ),
        (
            "Microsoft Windows Server 2019 Standard",
            "",
            "17763",
            "Windows Server 2019",
            date(2029, 1, 9),
        ),
        (
            "Microsoft Windows Server 2016 Standard",
            "",
            "14393",
            "Windows Server 2016",
            date(2027, 1, 12),
        ),
        (
            "Microsoft Windows Server 2012 R2 Standard",
            "",
            "9600",
            "Windows Server 2012 R2",
            date(2023, 10, 10),
        ),
        ("Microsoft Windows 10 Pro", "22H2", "19045", "Windows 10", date(2025, 10, 14)),
        (
            "Microsoft Windows 11 Enterprise",
            "24H2",
            "26100",
            "Windows 11 Enterprise/Education 24H2",
            date(2027, 10, 12),
        ),
        (
            "Microsoft Windows 11 Pro",
            "24H2",
            "26100",
            "Windows 11 Home/Pro 24H2",
            date(2026, 10, 13),
        ),
        (
            "Microsoft Windows 11 Pro Education",
            "25H2",
            "26200",
            "Windows 11 Home/Pro 25H2",
            date(2027, 10, 12),
        ),
        # Ohne WMI-Rechte nennt die Registry Windows 11 „Windows 10“: Der Build entscheidet.
        (
            "Microsoft Windows 10 Pro",
            "23H2",
            "22631",
            "Windows 11 Home/Pro 23H2",
            date(2025, 11, 11),
        ),
    ],
)
def test_support_end_comes_from_the_table(
    name: str, version: str, build: str, product: str, ends: date
) -> None:
    found = support_end(name, version, build)
    assert found is not None
    assert (found.product, found.ends) == (product, ends)


@pytest.mark.parametrize(
    "name",
    [
        "Microsoft Windows 10 Enterprise LTSC 2021",
        "Microsoft Windows 11 IoT Enterprise",
        "Debian",
        "",
    ],
)
def test_unknown_products_have_no_support_end(name: str) -> None:
    assert support_end(name, "24H2", "26100") is None


def test_support_state_follows_the_warning_window() -> None:
    server = support_end("Windows Server 2016 Standard")
    assert server.esu_until == date(2030, 1, 8)
    assert server.state(date(2026, 1, 1), 180) == SUPPORT_OK
    assert server.state(date(2026, 11, 20), 180) == SUPPORT_ENDING
    assert server.state(date(2027, 1, 12), 0) == SUPPORT_ENDING
    assert server.state(date(2027, 1, 13), 0) == SUPPORT_ENDED


# --- Einzelne Regeln ----------------------------------------------------------------------------


def test_windows_tasks_and_ok_codes_do_not_count() -> None:
    assert is_windows_task("\\Microsoft\\Windows\\Defrag\\ScheduledDefrag")
    assert is_windows_task("\\MicrosoftEdgeUpdateTaskMachineUA{1}")
    assert not is_windows_task("\\Firma\\Sicherung")

    def one(result: int | None, **changes: object) -> ScheduledTask:
        values = {
            "path": "\\Firma\\Job",
            "enabled": True,
            "state": "Ready",
            "last_run": None,
            "last_result": result,
            "next_run": None,
        }
        values.update(changes)
        return ScheduledTask(**values)

    ok = [one(0), one(0x41301), one(0x41303), one(0x41325), one(None), one(1, enabled=False)]
    assert failed_tasks(ok, ()) == ()
    bad = [one(1), one(-2147024894), one(0x41306)]
    assert len(failed_tasks(bad, ())) == 3
    assert failed_tasks(bad, ("\\firma\\*",)) == ()
    assert failed_tasks(bad, ("JOB",)) == ()


def test_check_settings_are_read_and_checked(tmp_path: Path) -> None:
    loaded = load_check_settings(
        {
            "SYSTEMS_SUPPORT_WARN_DAYS": "90",
            "SYSTEMS_DEFENDER_SIGNATURE_DAYS": "3",
            "SYSTEMS_SERVICE_EXCLUDE": "gupdate, Google*,gupdate",
            "SYSTEMS_TASK_EXCLUDE": "\\Firma\\*",
        }
    )
    assert loaded == CheckSettings(90, 3, ("gupdate", "Google*"), ("\\Firma\\*",))
    settings = load_settings({**base_env(tmp_path), "SYSTEMS_SERVICE_EXCLUDE": "a"})
    assert settings.systems_checks.service_exclude == ("a",)


# --- Speichern und Auswerten --------------------------------------------------------------------


def test_report_is_stored_and_every_check_finds_exactly_its_case(
    repository: SystemRepository,
) -> None:
    result = repository.store_report(parse_report(full_report()), now=NOW)
    system = repository.get_system(result.system_id)
    assert system.tasks_reported
    assert system.events_reported
    assert system.iis_reported
    assert system.defender.realtime is False
    assert system.defender.source == "cim"
    found = CheckService(repository, CheckSettings()).assess_one(system, NOW)
    assert [s.name for s in found.stopped_services] == ["appdienst"]
    assert [t.path for t in found.failed_tasks] == ["\\Sicherung"]
    # Nur das Ereignis der letzten 7 Tage.
    assert [e.event_id for e in found.restarts] == [41]
    # aa läuft bald ab; cc ist abgelaufen und an IIS gebunden; dd abgelaufen, aber ungebunden;
    # ee ist selbstsigniert. Keines steht im Inventar.
    assert sorted(c.fingerprint_sha256[:2] for c in found.expiring_certificates) == ["AA", "CC"]
    assert sorted(c.fingerprint_sha256[:2] for c in found.unknown_certificates) == [
        "AA",
        "BB",
        "CC",
        "DD",
    ]
    assert found.defender_problems == ("Echtzeitschutz aus",)
    assert found.support.product == "Windows Server 2022"
    assert found.support_state == SUPPORT_OK
    assert repository.uninventoried_counts() == {result.system_id: 4}
    # Dasselbe über alle Server.
    assert CheckService(repository, CheckSettings()).assess([system], NOW)[system.id] == found


def test_a_new_report_without_the_parts_clears_them(repository: SystemRepository) -> None:
    first = repository.store_report(parse_report(full_report()), now=NOW)
    repository.store_report(
        parse_report(report(missing=["geplante Aufgaben", "Systemprotokoll", "IIS"])),
        now=NOW + timedelta(hours=1),
    )
    system = repository.get_system(first.system_id)
    assert not system.tasks_reported
    assert not system.events_reported
    assert not system.iis_reported
    assert system.defender is None
    assert system.missing == ("geplante Aufgaben", "Systemprotokoll", "IIS")
    assert repository.tasks(system.id) == {}
    found = CheckService(repository, CheckSettings()).assess_one(system, NOW)
    assert not (found.failed_tasks)
    assert not (found.restarts)
    assert not (found.defender_problems)


def test_defender_signature_age_counts_at_the_report_and_passive_mode_is_quiet(
    repository: SystemRepository,
) -> None:
    old = {
        "state": "present",
        "mode": "",
        "realtime": True,
        "signature_updated": stamp(NOW - timedelta(days=10)),
        "source": "registry",
    }
    stored = repository.store_report(parse_report(report(defender=old)), now=NOW)
    checks = CheckService(repository, CheckSettings(defender_signature_days=7))
    system = repository.get_system(stored.system_id)
    found = checks.assess_one(system, NOW + timedelta(days=30))
    assert found.defender_problems == ("Signaturen 10 Tage alt",)
    repository.store_report(
        parse_report(report(defender={**old, "mode": "Passive Mode", "realtime": False})), now=NOW
    )
    system = repository.get_system(stored.system_id)
    assert checks.assess_one(system, NOW).defender_problems == ()
    repository.store_report(parse_report(report(defender={"state": "absent"})), now=NOW)
    system = repository.get_system(stored.system_id)
    assert system.defender.state == "absent"
    assert checks.assess_one(system, NOW).defender_problems == ()


def test_exclusions_silence_services(repository: SystemRepository) -> None:
    stored = repository.store_report(parse_report(full_report()), now=NOW)
    system = repository.get_system(stored.system_id)
    checks = CheckService(repository, CheckSettings(service_exclude=("App*",)))
    assert checks.assess_one(system, NOW).stopped_services == ()


# --- Oberfläche und API -------------------------------------------------------------------------


def test_list_detail_export_and_api_show_the_checks(client: TestClient) -> None:
    assert client.post(REPORT, json=full_report(), headers=AUTH).status_code == 200
    login(client)
    page = client.get("/systems/").text
    for title in (
        "Dienst steht (1)",
        "Zertifikat läuft ab (1)",
        "Geplante Aufgabe fehlgeschlagen (1)",
        "Unerwarteter Neustart (1)",
        "Defender (1)",
    ):
        assert title in page
    assert "Support-Ende (" not in page
    only = client.get("/systems/", params={"status": "task_failed"}).text
    assert FQDN in only
    assert 'aria-current="page"' in only
    system_id = int(page.split('href="/systems/systems/')[1].split('"')[0])
    detail = client.get(f"/systems/systems/{system_id}").text
    assert 'id="pruefungen"' in detail
    assert 'id="aufgaben"' in detail
    assert 'id="iis"' in detail
    assert "0x80070002" in detail
    assert "Echtzeitschutz aus" in detail
    assert "selbstsigniert" in detail
    assert "an IIS gebunden" in detail
    assert "14.10.2031" in detail
    export = client.get("/systems/systems.csv").content.decode("utf-8-sig").splitlines()
    ending = ";Hinweise;Mandanten;Verantwortlich;Vertretung;Reifegrad (%);Stufe"
    assert export[0].endswith(ending)
    assert (
        ";Dienst steht, Zertifikat läuft ab, Geplante Aufgabe fehlgeschlagen,"
        " Unerwarteter Neustart, Defender;;;;" in export[1]
    )
    health = client.get("/api/v1/systems/health", headers=READ_AUTH).json()[0]
    assert health["service_stopped"]
    assert health["stopped_services"] == "appdienst"
    assert health["task_failed"]
    assert health["failed_tasks"] == "\\Sicherung"
    assert health["unexpected_restarts"] == 1
    assert health["defender_problem"]
    assert health["defender_issues"] == "Echtzeitschutz aus"
    assert health["cert_expiring"]
    assert health["support_end"] == "2031-10-14"
    assert health["support_state"] == SUPPORT_OK
    assert not health["support_flag"]
    assert "Defender" in health["issues"]
    overview = client.get("/api/v1/overview", headers=READ_AUTH).json()
    assert overview["systems_task_failed"] == 1
    assert overview["systems_support_end"] == 0


def test_support_end_flag_reaches_list_and_api(client: TestClient) -> None:
    old = report()
    old["os"] = {**old["os"], "name": "Microsoft Windows Server 2012 R2 Standard", "build": "9600"}
    assert client.post(REPORT, json=old, headers=AUTH).status_code == 200
    login(client)
    assert "Support-Ende (1)" in client.get("/systems/").text
    health = client.get("/api/v1/systems/health", headers=READ_AUTH).json()[0]
    assert health["support_state"] == SUPPORT_ENDED
    assert health["support_flag"]
    assert health["support_state"] != SUPPORT_ENDING


def test_page_names_what_could_not_be_read(client: TestClient) -> None:
    data = report(missing=["geplante Aufgaben", "Systemprotokoll", "IIS"])
    assert client.post(REPORT, json=data, headers=AUTH).status_code == 200
    login(client)
    page = client.get("/systems/").text
    system_id = int(page.split('href="/systems/systems/')[1].split('"')[0])
    detail = client.get(f"/systems/systems/{system_id}").text
    assert "geplante Aufgaben, Systemprotokoll, IIS" in detail
    assert "nicht gemeldet" in detail


def test_collection_block_reports_the_new_parts() -> None:
    root = Path(__file__).resolve().parents[2]
    block = (root / "src" / "infraportal" / "systems" / "abfrage.ps1").read_text(encoding="utf-8")
    for needle in (
        "Schedule.Service",
        '"geplante Aufgaben"',
        "Id           = 41, 6008",
        '"Systemprotokoll"',
        "Microsoft.Web.Administration.dll",
        '"IIS"',
        "Get-MpComputerStatus",
        "SignaturesLastUpdated",
        "thumbprint    = [string]$cert.Thumbprint",
        '"TriggerInfo"',
        "tasks     = $tasks",
    ):
        assert needle in block, needle
    # Ohne Administratorrechte liefert IIS eine leere Liste statt eines Fehlers: Die Prüfung der
    # Rechte muss vor dem Laden stehen.
    assert block.index('if (-not $admin) { throw "ohne Administratorrechte" }') < block.index(
        "Add-Type -Path (Join-Path $env:windir"
    )
