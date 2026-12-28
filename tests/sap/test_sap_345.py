"""SAP seit 3.45.0: Messwerte, Alarme, Bereich der Benachrichtigungen, Tagescheck."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.rules import AREA_SAP, RuleInputs, rule_file
from infraportal.notifications.areas import AREAS
from infraportal.sap.config import SapSettings
from infraportal.sap.metrics import sap_families
from infraportal.sap.models import LEVEL_BAD, LEVEL_OK
from infraportal.sap.report import parse_report
from infraportal.sap.repository import SapRepository

from .test_sap import AUTH, as_admin, client, database, live, report, settings  # noqa: F401

NOW = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
RULES = SapSettings()


def stored(settings: Settings, *databases: dict, at: datetime = NOW) -> SapRepository:  # noqa: F811
    store = Database(settings.database_path)
    store.migrate()
    repository = SapRepository(store)
    repository.store(parse_report(report(*databases)), at)
    return repository


def render(families) -> str:
    return "".join(family.render() for family in families)


def test_metrics_carry_level_problems_and_team(settings: Settings) -> None:  # noqa: F811
    bad = database(at=NOW, databases={"rows": [["SYSTEMDB", "NO"], ["H01", "YES"]]})
    repository = stored(settings, bad, database("H01-Tenant", "tenant", at=NOW))
    repository.update_system("H01", "ERP", "Produktion", "Team A")
    text = render(sap_families(repository.systems(), RULES, NOW + timedelta(minutes=1)))
    assert (
        'portal_sap_database_level{art="system",datenbank="H01-System",sachgebiet="Team A",'
        'sid="H01"} 2' in text
    )
    assert 'portal_sap_database_level{art="tenant",datenbank="H01-Tenant"' in text
    assert (
        'portal_sap_problem{art="system",check="databases",datenbank="H01-System",level="bad",'
        'sachgebiet="Team A",sid="H01",title="DB aktiv"} 1' in text
    )
    assert 'portal_sap_database_stale{art="system"' in text
    assert 'type="data"} 32460' in text  # neun Stunden und eine Minute
    assert 'portal_sap_alerts{art="system",datenbank="H01-System",rating="5"' in text


def test_stale_database_has_no_problem_series(settings: Settings) -> None:  # noqa: F811
    repository = stored(settings, database(at=NOW))
    later = NOW + timedelta(hours=2)
    text = render(sap_families(repository.systems(), RULES, later))
    assert "portal_sap_problem{" not in text
    assert 'portal_sap_database_stale{art="system",datenbank="H01-System",sid="H01"} 1' in text
    assert 'portal_sap_database_level{art="system",datenbank="H01-System",sid="H01"} 3' in text


def test_rules_and_area() -> None:
    monitoring = MonitoringSettings(config_dir="x")
    inputs = RuleInputs(
        monitoring, "https://portal.example.test", 30, False, False, False, sap=True
    )
    groups = {group["name"]: group["rules"] for group in rule_file(inputs)["groups"]}
    rules = {rule["alert"]: rule for rule in groups["portal-sap"]}
    assert set(rules) == {"SapFehler", "SapWarnung", "SapBerichtBleibtAus"}
    assert rules["SapFehler"]["labels"]["bereich"] == AREA_SAP
    assert rules["SapFehler"]["labels"]["severity"] == "critical"
    assert rules["SapFehler"]["annotations"]["url"].endswith("/sap/systems/{{ $labels.sid }}")
    off = RuleInputs(monitoring, None, 30, False, False, False)
    assert "portal-sap" not in {group["name"] for group in rule_file(off)["groups"]}
    area = AREAS[AREA_SAP]
    assert area.app == "sap"
    assert area.selection("system").matchers(["H01"]) == [['sid="H01"']]


def test_area_choices_list_the_systems(settings: Settings) -> None:  # noqa: F811
    repository = stored(settings, database(at=NOW))
    repository.update_system("H01", "ERP", "", "")
    with repository.database.connect() as conn:
        assert AREAS[AREA_SAP].selection("system").choices(conn) == [("H01", "H01 - ERP")]


def test_day_keeps_the_worst(settings: Settings) -> None:  # noqa: F811
    bad = database(at=NOW, databases={"rows": [["SYSTEMDB", "NO"], ["H01", "YES"]]})
    repository = stored(settings, bad, at=NOW)
    repository.record_day(["H01"], RULES, NOW)
    repository.store(parse_report(report(database(at=NOW + timedelta(hours=1)))), NOW)
    repository.record_day(["H01"], RULES, NOW + timedelta(hours=1))
    (system,) = repository.systems()
    day = repository.days(NOW.date().isoformat())[system.id][NOW.date().isoformat()]
    assert day.level == LEVEL_BAD
    assert day.problems == ("H01-System: DB aktiv",)
    tomorrow = NOW + timedelta(days=1)
    repository.store(parse_report(report(database(at=tomorrow))), tomorrow)
    repository.record_day(["H01"], RULES, tomorrow)
    next_day = (NOW + timedelta(days=1)).date().isoformat()
    assert repository.days(next_day)[system.id][next_day].level == LEVEL_OK


def test_report_records_the_day_and_page_shows_it(client: TestClient) -> None:  # noqa: F811
    assert client.post("/api/v1/sap/report", json=live(), headers=AUTH).status_code == 200
    as_admin(client)
    page = client.get("/sap/tagescheck")
    assert page.status_code == 200
    assert 'href="/sap/systems/H01"' in page.text
    assert '<span class="cell lv-ok"' in page.text
    assert "SM12" in page.text
    assert 'href="/sap/tagescheck" aria-current="page"' in page.text
    export = client.get("/sap/tagescheck.csv?days=7")
    assert export.status_code == 200
    assert export.text.count("H01") == 7
    assert client.get("/sap/tagescheck?days=5").status_code == 200  # fällt auf 14 zurück


def v2(at: datetime = NOW, **changes: dict) -> dict:
    """Tenant mit den Abfragen von Skript-Version 2 (Schema gesetzt)."""
    today = at.strftime("%Y%m%d")
    queries = {
        "certificates": {
            "rows": [
                ["SSL", "hana01.firma.example", "Firma-CA", "2027-06-01 00:00:00", "01", "AB"],
                ["SAML", "saml", "Firma-CA", "2026-12-20 00:00:00", "02", "CD"],
            ]
        },
        "security": {
            "rows": [
                ["system_deactivated", "TRUE", ""],
                ["auditing", "true", "SYSTEM"],
                ["audit_policies", "3", ""],
                ["pw:minimal_password_length", "8", ""],
            ]
        },
        "backup_sizes": {"rows": [["2026-12-05 23:00:00", "1800", "53687091200", "successful"]]},
        "jobs": {"rows": [["100", "F", "40"], ["100", "A", "1"], ["200", "F", "5"]]},
        "job_failures": {"rows": [["100", "Z_EXPORT", "07150000", today + "061500", "BATCH"]]},
        "shortdumps": {"rows": [["100", today, "2"]]},
        "updates": {"rows": [["100", "3", "1"]]},
        "trfc": {"rows": [["RFC_BW", "SYSFAIL", "4", today + "050000"]]},
        "qrfc": {"rows": [["100", "Q1", "RFC_BW", "READY", "2", today + "070000"]]},
        "idocs": {"rows": [["100", "1", "03", "ORDERS", "10"], ["100", "2", "51", "INVOIC", "2"]]},
    }
    queries.update(changes)
    item = database("H01-Tenant", "tenant", at=at)
    item["queries"].update(queries)
    return item


def checks_of(repository: SapRepository, at: datetime = NOW) -> dict[str, tuple[str, str]]:
    (system,) = repository.systems()
    tenant = next(d for d in system.databases if d.kind == "tenant")
    return {c.key: (c.level, c.text) for c in tenant.checks(at, RULES)}


def test_version_2_queries_are_checked(settings: Settings) -> None:  # noqa: F811
    found = checks_of(stored(settings, database(at=NOW), v2()))
    assert found["certificates"][0] == "warn"  # SAML läuft in 14 Tagen ab (Vorgabe 30)
    assert "saml (20.12.2026)" in found["certificates"][1]
    assert found["security"] == ("ok", "SYSTEM gesperrt, Auditing an")
    assert found["job_failures"] == ("warn", "1 seit gestern")
    assert found["shortdumps"] == ("warn", "Mandant 100: 2")
    assert found["updates"][0] == "warn"
    assert found["trfc"] == ("bad", "SYSFAIL (4)")
    assert found["qrfc"][0] == "ok"
    assert found["idocs"] == ("warn", "2 in sieben Tagen")


def test_version_1_report_has_no_new_checks(settings: Settings) -> None:  # noqa: F811
    found = checks_of(stored(settings, database(at=NOW), database("H01-Tenant", "tenant", at=NOW)))
    assert not {"certificates", "security", "jobs", "trfc", "idocs"} & set(found)


def test_security_findings_and_missing_query_keeps_last_state(settings: Settings) -> None:  # noqa: F811
    weak = {"rows": [["system_deactivated", "FALSE", ""], ["audit_policies", "0", ""]]}
    repository = stored(settings, database(at=NOW), v2(security=weak))
    level, text = checks_of(repository)["security"]
    assert level == "warn"
    assert text == "Benutzer SYSTEM ist aktiv, Auditing aus, keine aktive Audit-Policy"
    later = NOW + timedelta(minutes=15)
    plain = database("H01-Tenant", "tenant", at=later)
    repository.store(parse_report(report(database(at=later), plain)), later)
    assert checks_of(repository, later)["security"][0] == "warn"  # letzter Stand bleibt


def test_jobs_history_failures_and_metrics(settings: Settings) -> None:  # noqa: F811
    repository = stored(settings, database(at=NOW), v2())
    repository.store(parse_report(report(database(at=NOW), v2())), NOW)  # doppelt: ein Eintrag
    (system,) = repository.systems()
    (failure,) = repository.job_failures(system.id)
    assert (failure.client, failure.name, failure.user) == ("100", "Z_EXPORT", "BATCH")
    assert failure.ended == datetime(2026, 12, 6, 6, 15)
    assert repository.job_failures(system.id, "200") == []
    (day,) = repository.job_history(system.id, NOW.date().isoformat())
    assert day.counts == {"F": 45, "A": 1}
    assert repository.job_history(system.id, NOW.date().isoformat(), "200")[0].counts == {"F": 5}
    text = render(sap_families(repository.systems(), RULES, NOW))
    assert 'mandant="100",sid="H01",status="A"} 1' in text
    assert 'portal_sap_backup_size_bytes{art="tenant"' in text
    assert 'portal_sap_backup_duration_seconds{art="tenant",datenbank="H01-Tenant"' in text
    assert 'pse="SAML",sid="H01",subject="saml"} 1180800' in text
    assert 'eintrag="trfc",sid="H01"} 4' in text
    assert 'eintrag="idoc_errors",mandant="100",sid="H01"} 2' in text


def test_system_page_filters_by_client(client: TestClient) -> None:  # noqa: F811
    now = datetime.now(UTC)
    body = report(database(at=now), v2(at=now))
    assert client.post("/api/v1/sap/report", json=body, headers=AUTH).status_code == 200
    as_admin(client)
    page = client.get("/sap/systems/H01").text
    assert "ABAP-System" in page
    assert "Z_EXPORT" in page
    assert "RFC_BW" in page
    assert "Zertifikate der HANA" in page
    assert '<option value="200">200</option>' in page
    # Eigene Reiter; der Filter kommt auf „ABAP“ zurück.
    assert '<a id="tab-abap" href="#abap">ABAP</a>' in page
    assert 'href="#zertifikate">Zertifikate <span class="tab-count">2</span>' in page
    assert '<form class="toolbar" method="get" action="/sap/systems/H01#abap">' in page
    filtered = client.get("/sap/systems/H01?mandant=200").text
    assert 'href="#abap" data-tab-selected' in filtered
    assert '<option value="200" selected>' in filtered
    assert "Z_EXPORT" not in filtered
    assert "ORDERS" not in filtered
    assert client.get("/sap/systems/H01?mandant=x;1").status_code == 200


def test_the_sap_dashboard_is_generated_and_reads_only_sap_series() -> None:
    import importlib.util
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "erzeugen", root / "deploy" / "grafana" / "erzeugen.py"
    )
    generator = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(generator)  # type: ignore[union-attr]
    path = root / "src" / "infraportal" / "monitoring" / "dashboards" / "portal-sap.json"
    text = path.read_text(encoding="utf-8")
    assert text == generator.render(generator.sap)
    board = json.loads(text)
    assert board["uid"] == "portal-sap"
    expressions = [t["expr"] for p in board["panels"] for t in p.get("targets", [])]
    assert expressions
    assert all("portal_sap_" in expr for expr in expressions)
    assert {"Datenbanken", "Befunde", "Jobs heute"} <= {p["title"] for p in board["panels"]}
