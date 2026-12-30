"""Monitoring (seit 3.0.0): Messwerte, Regeln, erzeugte Konfiguration, Ziele, Seiten."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.certificates.config import SmtpConfig
from infraportal.db import Database
from infraportal.integrations.prometheus.exposition import render
from infraportal.monitoring import generate, metrics
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.generate import (
    ALERTMANAGER_FILE,
    PROMETHEUS_FILE,
    RULES_FILE,
    GenerateInputs,
    read_scrape_token,
    render_all,
    write_all,
)
from infraportal.monitoring.receivers import (
    KIND_EMAIL,
    KIND_TEAMS,
    KIND_WEBHOOK,
    SEVERITY_CRITICAL,
    ReceiverError,
    ReceiverInput,
    ReceiverStore,
)
from infraportal.monitoring.rules import RuleInputs, rule_file
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.secretstore import SecretBox
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
TEAMS_URL = "https://prod.example.test/workflows/abc/triggers/manual/paths/invoke?sig=geheim-123"


def bundle(tmp_path: Path, **changes: object) -> MonitoringSettings:
    return replace(
        MonitoringSettings(
            config_dir=str(tmp_path / "monitoring"),
            prometheus_url="http://prometheus:9090",
            alertmanager_url="http://alertmanager:9093",
            scrape_url="http://portal:8080/api/v1/monitoring/metrics",
        ),
        **changes,
    )


@pytest.fixture
def store(tmp_path: Path) -> ReceiverStore:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    box = SecretBox(tmp_path / "portal.key")
    return ReceiverStore(database, lambda: box)


# --- Messwerte --------------------------------------------------------------------------------


@dataclass
class _Disk:
    name: str
    size_bytes: int
    free_bytes: int


@dataclass
class _System:
    id: int
    name: str
    disks: list[_Disk]
    os_family: str = "windows"
    inventory: str = "auto"
    has_report: bool = True
    last_report_at: datetime = NOW - timedelta(days=1)
    reboot_pending: bool = False


@dataclass
class _Forecast:
    days: int | None
    uncertain: bool = False


@dataclass
class _Health:
    forecasts: dict[str, _Forecast]


@dataclass
class _Cert:
    not_after: datetime | None


@dataclass
class _Findings:
    stopped_services: tuple = ()
    expiring_certificates: tuple = ()
    defender_problems: tuple = ()
    failed_tasks: tuple = ()
    restarts: tuple = ()
    support_state: str = ""


@dataclass
class _View:
    systems: list
    health: dict = field(default_factory=dict)
    findings: dict = field(default_factory=dict)
    failed_ids: set = field(default_factory=set)
    missing_ids: set = field(default_factory=set)


def test_system_metrics_carry_server_labels_and_checks() -> None:
    view = _View(
        systems=[_System(7, 'web"01.example.org', [_Disk("C:", 100, 4)], reboot_pending=True)],
        health={7: _Health({"C:": _Forecast(5), "D:": _Forecast(None)})},
        findings={
            7: _Findings(
                stopped_services=("W3SVC",),
                expiring_certificates=(
                    _Cert(NOW - timedelta(days=1)),
                    _Cert(NOW + timedelta(days=5)),
                ),
                defender_problems=("Echtzeitschutz aus",),
            )
        },
        missing_ids={7},
    )
    text = render(metrics.system_families(view, NOW))
    server = 'server="web\\"01.example.org",server_id="7"'
    assert f'portal_system_disk_free_ratio{{disk="C:",{server}}} 0.04' in text
    assert f'portal_system_disk_forecast_days{{disk="C:",{server},uncertain="false"}} 5' in text
    assert "D:" not in text  # ohne Prognose keine Reihe
    for check in ("service", "cert_expired", "cert_expiring", "defender_realtime"):
        assert f'portal_system_finding{{check="{check}",{server}}} 1' in text
    assert 'check="defender",' not in text
    assert f"portal_system_patch_missing{{{server}}} 1" in text
    assert f"portal_system_reboot_pending{{{server}}} 1" in text
    assert f"portal_system_report_stale{{{server}}} 0" in text


def test_system_without_inventory_reports_nothing_to_alert_on() -> None:
    """Auf „keine“ prüft niemand: nur die Info-Reihe, kein Befund aus dem alten Stand."""
    old = _System(
        8,
        "alt.example.org",
        [_Disk("C:", 100, 1)],
        inventory="none",
        last_report_at=NOW - timedelta(days=90),
        reboot_pending=True,
    )
    view = _View(
        systems=[old, _System(9, "extern.example.org", [], inventory="extern")],
        health={8: _Health({"C:": _Forecast(2)})},
        findings={8: _Findings(failed_tasks=("x",), stopped_services=("y",))},
        failed_ids={8, 9},
        missing_ids={8},
    )
    text = render(metrics.system_families(view, NOW))
    lines = [line for line in text.splitlines() if 'server_id="8"' in line]
    assert len(lines) == 1
    assert lines[0].startswith("portal_system_info{")
    assert 'inventory="none"' in lines[0]
    # „extern“ fragt das Portal nicht ab: Ein altes Ergebnis ist keine gescheiterte Abfrage.
    assert 'portal_system_inventory_failed{server="extern.example.org",server_id="9"} 0' in text


def test_endpoint_metric_has_only_a_stable_label() -> None:
    family = metrics.endpoint_family(
        [metrics.EndpointVerdict("app.example.org:443", True, "other", "Altes Zertifikat")]
    )
    assert (
        'portal_endpoint_certificate_mismatch{endpoint="app.example.org:443"} 1' in family.render()
    )


# --- Regeln -----------------------------------------------------------------------------------


def _rules(tmp_path: Path, **changes: object) -> dict:
    inputs = RuleInputs(
        settings=bundle(tmp_path, **changes),
        base_url="https://portal.example.test",
        forecast_warn_days=30,
        systems=True,
        certificates=True,
        endpoints=True,
    )
    return rule_file(inputs)


def test_rules_follow_the_decided_severities(tmp_path: Path) -> None:
    rules = {
        (r["alert"], r["labels"].get("severity"), r["expr"])
        for g in _rules(tmp_path)["groups"]
        for r in g["rules"]
    }
    names = {(name, severity) for name, severity, _ in rules}
    for critical in ("DienstSteht", "ZertifikatAufServerAbgelaufen", "DefenderEchtzeitschutzAus"):
        assert (critical, "critical") in names
    for warning in (
        "PatchdayFehlt",
        "SupportEnde",
        "UnerwarteterNeustart",
        "GeplanteAufgabeFehlgeschlagen",
    ):
        assert (warning, "warning") in names
    assert ("LaufwerkFastVoll", "warning", "portal_system_disk_free_ratio < 0.1") in rules
    assert ("LaufwerkFastVoll", "critical", "portal_system_disk_free_ratio < 0.05") in rules
    assert (
        "LaufwerkLaeuftVoll",
        "critical",
        'portal_system_disk_forecast_days{uncertain="false"} <= 7',
    ) in rules
    assert ("Watchdog", "none", "vector(1)") in rules


def test_thresholds_come_from_the_settings(tmp_path: Path) -> None:
    text = json.dumps(_rules(tmp_path, disk_warn_percent=20, forecast_critical_days=3))
    assert "portal_system_disk_free_ratio < 0.2" in text
    assert "<= 3" in text


def test_rule_links_point_to_the_portal(tmp_path: Path) -> None:
    text = json.dumps(_rules(tmp_path))
    assert "https://portal.example.test/systems/systems/{{ $labels.server_id }}" in text
    assert (
        "https://portal.example.test/certmanager/certificates/{{ $labels.certificate_id }}" in text
    )


# --- Erzeugte Konfiguration -------------------------------------------------------------------


def _inputs(tmp_path: Path, store: ReceiverStore, smtp: SmtpConfig | None = None) -> GenerateInputs:
    settings = bundle(tmp_path)
    return GenerateInputs(
        settings=settings,
        rules=RuleInputs(settings, "https://portal.example.test", 30, True, True, False),
        receivers=store.list(),
        receiver_secrets=store.secrets,
        smtp=smtp,
        base_url="https://portal.example.test",
    )


SMTP = SmtpConfig(
    host="mail.example.test",
    port=587,
    security="starttls",
    username="portal",
    password="smtp-geheim-456",
    sender="portal@example.test",
)


def test_alertmanager_routes_and_secret_files(tmp_path: Path, store: ReceiverStore) -> None:
    store.add(ReceiverInput("Betrieb", KIND_TEAMS, url=TEAMS_URL, watchdog=True))
    store.add(
        ReceiverInput(
            "Leitung", KIND_EMAIL, address="a@example.test", min_severity=SEVERITY_CRITICAL
        )
    )
    rendered = render_all(_inputs(tmp_path, store, SMTP))
    config = rendered.files[ALERTMANAGER_FILE]
    # Kein Secret in der Konfiguration, nur Verweise auf Dateien.
    assert "geheim" not in config
    assert TEAMS_URL in rendered.secret_files.values()
    assert "smtp-geheim-456" in rendered.secret_files.values()
    data = json.loads(config.split("\n", 2)[2])
    routes = data["route"]["routes"]
    teams = [r for r in routes if r["receiver"] == "ziel-1"]
    mail = [r for r in routes if r["receiver"] == "ziel-2"]
    # Teams: kritisch und Warnung; E-Mail nur kritisch. Der Test geht an ziel-N-test (3.0.3).
    assert [r["matchers"][-1] for r in teams] == ['severity="critical"', 'severity="warning"']
    assert [r["matchers"][-1] for r in mail] == ['severity="critical"']
    critical = next(r for r in teams if r["matchers"][-1] == 'severity="critical"')
    assert critical["repeat_interval"] == "60m"
    assert critical["continue"] is True
    watchdog = next(r for r in routes if r["matchers"] == ['alertname="Watchdog"'])
    assert watchdog["receiver"] == "watchdog"
    assert watchdog["repeat_interval"] == "24h"
    assert data["global"]["smtp_auth_password_file"].endswith("smtp-password")
    assert data["route"]["group_wait"] == "30s"
    assert data["route"]["group_interval"] == "5m"
    assert rendered.problems == []


def test_email_without_smtp_is_a_problem_not_a_broken_config(
    tmp_path: Path, store: ReceiverStore
) -> None:
    store.add(ReceiverInput("Mail", KIND_EMAIL, address="a@example.test"))
    rendered = render_all(_inputs(tmp_path, store))
    data = json.loads(rendered.files[ALERTMANAGER_FILE].split("\n", 2)[2])
    assert [r["name"] for r in data["receivers"]] == ["keiner"]
    assert any("SMTP" in p for p in rendered.problems)


def test_write_all_only_reports_real_changes(tmp_path: Path, store: ReceiverStore) -> None:
    store.add(
        ReceiverInput("Hook", KIND_WEBHOOK, url="https://hook.example.test/x", token="t-geheim")
    )
    settings = bundle(tmp_path)
    first = write_all(settings, render_all(_inputs(tmp_path, store)))
    assert first.prometheus_changed
    assert first.alertmanager_changed
    again = write_all(settings, render_all(_inputs(tmp_path, store)))
    assert not again.prometheus_changed
    assert not again.alertmanager_changed
    assert len(read_scrape_token(settings)) >= 32
    prometheus = (settings.directory / PROMETHEUS_FILE).read_text(encoding="utf-8")
    assert "scrape-token" in prometheus
    assert read_scrape_token(settings) not in prometheus
    assert (settings.directory / RULES_FILE).exists()
    # Entfernte Ziele hinterlassen keine Secret-Datei.
    store.delete(store.list()[0].id)
    write_all(settings, render_all(_inputs(tmp_path, store)))
    assert list((settings.directory / "secrets").glob("ziel-*")) == []


def test_reload_reports_without_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    assert generate.reload("http://127.0.0.1:9").startswith("nicht erreichbar")


# --- Ziele ------------------------------------------------------------------------------------


def test_receiver_keeps_secret_when_url_left_empty(store: ReceiverStore) -> None:
    receiver_id = store.add(ReceiverInput("Betrieb", KIND_TEAMS, url=TEAMS_URL))
    store.update(receiver_id, ReceiverInput("Betrieb neu", KIND_TEAMS, url=""))
    receiver = store.get(receiver_id)
    assert receiver is not None
    assert receiver.name == "Betrieb neu"
    assert store.secrets(receiver) == (TEAMS_URL, "")
    assert TEAMS_URL not in repr(receiver)
    assert receiver.secret.startswith("enc:v1:")


@pytest.mark.parametrize(
    ("data", "field_name"),
    [
        (ReceiverInput("", KIND_EMAIL, address="a@example.test"), "name"),
        (ReceiverInput("x", KIND_EMAIL, address="kein-mail"), "address"),
        (ReceiverInput("x", KIND_TEAMS, url=""), "url"),
        (ReceiverInput("x", KIND_TEAMS, url="ftp://x"), "url"),
        (ReceiverInput("x", "sms"), "kind"),
    ],
)
def test_receiver_validation(store: ReceiverStore, data: ReceiverInput, field_name: str) -> None:
    with pytest.raises(ReceiverError) as info:
        store.add(data)
    assert info.value.field == field_name


def test_receiver_names_are_unique(store: ReceiverStore) -> None:
    store.add(ReceiverInput("Betrieb", KIND_EMAIL, address="a@example.test"))
    with pytest.raises(ReceiverError):
        store.add(ReceiverInput("betrieb", KIND_EMAIL, address="b@example.test"))


# --- Lieferumfang -----------------------------------------------------------------------------


def test_compose_and_windows_package_use_the_same_versions() -> None:
    root = Path(__file__).parent.parent.parent
    compose = (root / "deploy" / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    pins = json.loads((root / "deploy" / "monitoring-bundle.json").read_text(encoding="utf-8"))
    for component in pins["components"]:
        image = component.get("image", component["name"])
        # Grafana (seit 3.38.0) heißt mit Herausgeber und ohne "v" vor der Version.
        full = image if "/" in image else f"prom/{image}"
        match = re.search(rf"image: {re.escape(full)}:v?([0-9.]+)@sha256:[0-9a-f]{{64}}", compose)
        assert match, component["name"]
        assert match.group(1) == component["version"]
        assert re.fullmatch(r"[0-9a-f]{64}", component["sha256"])


# --- Seiten und API ---------------------------------------------------------------------------


def test_metrics_need_a_token(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_READ_TOKEN": "r" * 40}
    settings = load_settings_api(env)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        assert client.get("/api/v1/monitoring/metrics").status_code == 401
        ok = client.get(
            "/api/v1/monitoring/metrics", headers={"Authorization": "Bearer " + "r" * 40}
        )
        assert ok.status_code == 200
        assert ok.headers["content-type"].startswith("text/plain")
        assert "portal_build_info" in ok.text


def test_metrics_accept_the_bundle_token(tmp_path: Path) -> None:
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:9",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:9",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:8090/api/v1/monitoring/metrics",
    }
    settings = load_settings_api(env)
    token = generate.ensure_scrape_token(settings.monitoring)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        ok = client.get("/api/v1/monitoring/metrics", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200
        wrong = client.get("/api/v1/monitoring/metrics", headers={"Authorization": "Bearer x" * 5})
        assert wrong.status_code in (401, 404)


def test_pages_without_bundle_show_a_notice(client: TestClient) -> None:
    assert login(client).status_code == 303
    page = client.get("/monitoring/")
    assert page.status_code == 200
    assert "nicht eingerichtet" in page.text
    for path in (
        "/monitoring/silences",
        "/monitoring/acknowledged",
        "/monitoring/receivers",
        "/monitoring/status",
    ):
        assert client.get(path).status_code == 200, path


def test_admin_manages_receivers_and_secret_never_returns(client: TestClient) -> None:
    assert login(client).status_code == 303
    form = client.get("/monitoring/receivers/new")
    token = csrf_from(form.text)
    created = client.post(
        "/monitoring/receivers/new",
        data={
            "csrf_token": token,
            "name": "Betrieb",
            "kind": KIND_TEAMS,
            "url": TEAMS_URL,
            "min_severity": "warning",
            "watchdog": "1",
            "enabled": "1",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    detail = client.get(created.headers["location"])
    assert "Betrieb" in detail.text
    assert "geheim-123" not in detail.text
    listing = client.get("/monitoring/receivers")
    assert "Teams (Workflow)" in listing.text
    assert "geheim-123" not in listing.text
    bad = client.post(
        "/monitoring/receivers/new",
        data={"csrf_token": token, "name": "Mail", "kind": KIND_EMAIL, "address": "kaputt"},
    )
    assert bad.status_code == 400
    assert "Keine gültige E-Mail-Adresse" in bad.text


def test_every_package_with_templates_ships_them() -> None:
    """Ohne Eintrag fehlten Vorlagen und CSS im gebauten Paket.

    Die Muster unter "*" gelten für jedes Paket. Geprüft wird deshalb jede
    Datei, die kein Python ist: Sie muss von einem Muster ihres Pakets oder von "*" erfasst sein.
    """
    import tomllib

    root = Path(__file__).parent.parent.parent
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    listed = data["tool"]["setuptools"]["package-data"]
    src = root / "src"
    missing = []
    for init in (src / "infraportal").rglob("__init__.py"):
        folder = init.parent
        package = ".".join(folder.relative_to(src).parts)
        patterns = [*listed.get("*", []), *listed.get(package, [])]
        shipped = {path for pattern in patterns for path in folder.glob(pattern)}
        for path in folder.rglob("*"):
            if not path.is_file() or path.suffix in (".py", ".pyc") or "__pycache__" in path.parts:
                continue
            # Dateien eines Unterpakets prüft dessen eigener Durchlauf.
            owner = next(p for p in path.parents if (p / "__init__.py").is_file())
            if owner == folder and path not in shipped:
                missing.append(path.relative_to(src).as_posix())
    assert not missing, missing


# --- Funde der Code-Analyse (3.0.3) ----------------------------------------------------------

OTHER = "ein-zweites-langes-passwort"


def test_certificate_severity_follows_days_not_a_stage_label(tmp_path: Path) -> None:
    inputs = RuleInputs(
        settings=bundle(tmp_path),
        base_url=None,
        forecast_warn_days=30,
        systems=False,
        certificates=True,
        endpoints=False,
        certificate_critical_days=7,
    )
    rules = [r for g in rule_file(inputs)["groups"] for r in g["rules"]]
    certificate = {
        r["labels"]["severity"]: r["expr"] for r in rules if r["alert"] == "ZertifikatLaeuftAb"
    }
    assert certificate == {
        "warning": "portal_certificate_due > 7",
        "critical": "portal_certificate_due <= 7",
    }
    family = metrics.certificate_family([metrics.CertificateDue(3, "app", 12, "web01")])
    assert "stage" not in family.render()


def test_test_route_has_its_own_quiet_receiver(tmp_path: Path, store: ReceiverStore) -> None:
    store.add(ReceiverInput("Hook", KIND_WEBHOOK, url="https://hook.example.test/x"))
    data = json.loads(
        render_all(_inputs(tmp_path, store)).files[ALERTMANAGER_FILE].split("\n", 2)[2]
    )
    receivers = {r["name"]: r for r in data["receivers"]}
    assert receivers["ziel-1"]["webhook_configs"][0]["send_resolved"] is True
    assert receivers["ziel-1-test"]["webhook_configs"][0]["send_resolved"] is False
    test_route = next(r for r in data["route"]["routes"] if r["receiver"] == "ziel-1-test")
    assert test_route["group_by"] == ["receiver_id", "nonce"]
    portal_down = data["inhibit_rules"][1]
    assert portal_down["source_matchers"] == ['alertname="PortalNichtAbfragbar"']


def test_the_alert_about_the_portal_ends_when_the_portal_is_back(
    tmp_path: Path, store: ReceiverStore
) -> None:
    """Die übrigen Alarme werden gehalten; er nicht, sonst unterdrückte er sie noch 30 Minuten."""
    text = render_all(_inputs(tmp_path, store)).files[RULES_FILE]
    held = {
        rule["alert"]: rule.get("keep_firing_for")
        for group in json.loads(text.split("\n", 2)[2])["groups"]
        for rule in group["rules"]
    }
    assert held["PortalNichtAbfragbar"] is None
    assert held["PortalBackupGescheitert"] == "30m"


def test_email_gets_its_own_html_and_plain_text(tmp_path: Path, store: ReceiverStore) -> None:
    """Bis 3.50.1 bekam die E-Mail den Markdown-Text für Teams und keinen HTML-Teil."""
    store.add(ReceiverInput("Leitung", KIND_EMAIL, address="a@example.test", watchdog=True))
    store.add(ReceiverInput("Betrieb", KIND_TEAMS, url=TEAMS_URL))
    rendered = render_all(_inputs(tmp_path, store, SMTP))
    receivers = {
        r["name"]: r
        for r in json.loads(rendered.files[ALERTMANAGER_FILE].split(chr(10), 2)[2])["receivers"]
    }
    mails = [c for r in receivers.values() for c in r.get("email_configs", [])]
    assert mails
    for mail in mails:
        assert mail["html"] == '{{ template "portal.mail.html" . }}'
        assert mail["text"] == '{{ template "portal.mail.text" . }}'
    # Teams behält den Text mit Markdown.
    assert receivers["ziel-2"]["msteamsv2_configs"][0]["text"] == '{{ template "portal.text" . }}'

    text = generate.template_text('https://portal.example.test/"x')
    plain = text.split('{{ define "portal.mail.text" }}')[1].split(
        '{{ define "portal.mail.html" }}'
    )[0]
    assert "**" not in plain
    assert "](" not in plain
    assert "Im Portal ansehen und quittieren: https://portal.example.test/" in plain
    page = text.split('{{ define "portal.mail.html" }}')[1]
    assert '<a href="{{ .Annotations.url }}">Öffnen</a>' in page
    assert "**" not in page
    # Die Adresse des Portals steht maskiert im Attribut.
    assert 'href="https://portal.example.test/&quot;x/monitoring/"' in page
    assert (
        "portal.mail"
        not in generate.template_text(None).split('{{ define "portal.mail.text" }}')[0]
    )
    assert "quittieren" not in generate.template_text(None)


def test_title_never_glues_summaries_together() -> None:
    text = generate.template_text(None)
    assert "{{ range .Alerts }}" not in text
    assert "range .Alerts.Resolved" in text
    assert "range .Alerts.Firing" in text


def _user(client: TestClient, settings, name: str, role: str) -> str:
    database = Database(settings.database_path)
    database.migrate()
    Repository(database).create_user(name, OTHER, role, apps=["monitoring"])
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def test_read_only_users_read_but_change_nothing(client: TestClient, settings) -> None:
    token = _user(client, settings, "liest", ROLE_VIEWER)
    for path in (
        "/monitoring/",
        "/monitoring/silences",
        "/monitoring/acknowledged",
        "/monitoring/receivers",
        "/monitoring/status",
    ):
        assert client.get(path).status_code == 200, path
    assert "Ziel anlegen" not in client.get("/monitoring/receivers").text
    assert client.get("/monitoring/receivers/new").status_code == 403
    for path in (
        "/monitoring/receivers/new",
        "/monitoring/receivers/1",
        "/monitoring/receivers/1/delete",
        "/monitoring/receivers/1/test",
        "/monitoring/alerts/abc/ack",
        "/monitoring/silences/maintenance",
        "/monitoring/silences/abc/expire",
        "/monitoring/status/sync",
    ):
        assert client.post(path, data={"csrf_token": token}).status_code == 403, path


def test_users_with_role_manage_receivers_and_delete_needs_confirmation(
    client: TestClient, settings
) -> None:
    token = _user(client, settings, "schreibt", ROLE_USER)
    created = client.post(
        "/monitoring/receivers/new",
        data={
            "csrf_token": token,
            "name": "Leitung",
            "kind": KIND_EMAIL,
            "address": "leitung@example.test",
            "url": "",
            "token": "",
            "min_severity": "critical",
            "watchdog": "",
            "enabled": "1",
            "drop_token": "",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    location = created.headers["location"].split("?")[0]
    unconfirmed = client.post(
        f"{location}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert "confirm_delete" in unconfirmed.headers["location"]
    assert "Leitung" in client.get("/monitoring/receivers").text
    deleted = client.post(
        f"{location}/delete", data={"csrf_token": token, "confirm": "1"}, follow_redirects=False
    )
    assert "deleted" in deleted.headers["location"]
    assert "Leitung" not in client.get("/monitoring/receivers").text


# --- Geplante Aufgaben: je Aufgabe ein Alarm, Ergebnis im Klartext (seit 3.1.0) -----------------


def test_failed_task_gets_its_own_series_with_result_and_last_run() -> None:
    from infraportal.systems.models import ScheduledTask

    ran = NOW - timedelta(hours=3)
    failed = ScheduledTask(r"\Betrieb\Sicherung", True, "Ready", ran, -2147024894, None)
    never = ScheduledTask(r"\Betrieb\Export", True, "Ready", None, -2147023651, None)
    view = _View(
        systems=[_System(7, "web01.example.org", [])],
        findings={7: _Findings(failed_tasks=(failed, never))},
    )
    text = render(metrics.system_families(view, NOW))
    server = 'server="web01.example.org",server_id="7"'
    assert (
        'portal_system_task_failed{result="0x80070002",result_text="Datei nicht gefunden",'
        f'{server},task="\\\\Betrieb\\\\Sicherung"}} {int(ran.timestamp())}' in text
    )
    # Ohne Zeitpunkt der Wert 1; der Zeitpunkt ist nie ein Label.
    assert 'result="0x800704DD",result_text="Konto nicht angemeldet"' in text
    assert f'{server},task="\\\\Betrieb\\\\Export"}} 1' in text
    assert f'portal_system_finding{{check="task",{server}}} 1' in text


def test_task_rule_names_task_result_and_time(tmp_path: Path) -> None:
    rule = next(
        r
        for g in _rules(tmp_path)["groups"]
        for r in g["rules"]
        if r["alert"] == "GeplanteAufgabeFehlgeschlagen"
    )
    assert rule["expr"] == "portal_system_task_failed > 0"
    assert "{{ $labels.task }}" in rule["annotations"]["summary"]
    assert "{{ $labels.result }}" in rule["annotations"]["hint"]
    assert "humanizeTimestamp" in rule["annotations"]["hint"]


def test_task_result_titles() -> None:
    from infraportal.systems import task_results

    assert task_results.title(0x41306).startswith("beendet")
    assert task_results.title(-1073741510).startswith("Programm abgebrochen")  # 0xC000013A
    assert task_results.title(259) == "Rückgabewert 259 des Programms"
    assert task_results.title(0x80131500) == ""
    assert task_results.title(None) == ""


def test_small_task_results_are_named_as_return_values() -> None:
    """Unter Windows gilt: „exit 3“ meldet 3, keinen Windows-Fehler."""
    from infraportal.systems import task_results

    assert task_results.title(3).startswith("Rückgabewert 3 des Programms")
    assert task_results.title(1) == "Rückgabewert 1 des Programms"


# --- Anmeldung an Prometheus (seit 3.3.0) -------------------------------------------------------


def _web_users(settings) -> dict:
    return generate.load_generated(settings.directory / generate.WEB_FILE)["basic_auth_users"]


def test_web_config_holds_only_hashes_and_stays_when_nothing_changed(tmp_path: Path) -> None:
    import bcrypt

    settings = bundle(tmp_path)
    token = "lese-token-" + "x" * 30
    assert generate.ensure_web_config(settings, token) == ""
    users = _web_users(settings)
    assert set(users) == {"portal", "token"}
    password = generate.read_prometheus_password(settings)
    assert len(password) >= 32
    assert bcrypt.checkpw(password.encode(), users["portal"].encode())
    assert bcrypt.checkpw(token.encode(), users["token"].encode())
    text = (settings.directory / generate.WEB_FILE).read_text("utf-8")
    assert password not in text
    assert token not in text
    # Gleicher Stand: Die Datei bleibt (neues Salz hieße sonst bei jedem Abgleich eine Änderung).
    generate.ensure_web_config(settings, token)
    assert _web_users(settings) == users
    # Neues Lese-Token: nur dieser Hash wechselt mit; ohne Token fällt der Benutzer weg.
    generate.ensure_web_config(settings, "anderes-token-" + "y" * 30)
    assert not bcrypt.checkpw(token.encode(), _web_users(settings)["token"].encode())
    generate.ensure_web_config(settings, "")
    assert set(_web_users(settings)) == {"portal"}


def test_read_token_longer_than_bcrypt_checks_is_refused(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    problem = generate.ensure_web_config(settings, "z" * 73)
    assert "länger als 72" in problem
    assert set(_web_users(settings)) == {"portal"}


def test_portal_authenticates_its_own_calls(tmp_path: Path) -> None:
    import base64

    settings = bundle(tmp_path)
    assert generate.prometheus_auth(settings) == {}
    generate.ensure_web_config(settings)
    header = generate.prometheus_auth(settings)["Authorization"]
    user, _, password = base64.b64decode(header.removeprefix("Basic ")).decode().partition(":")
    assert user == "portal"
    assert password == generate.read_prometheus_password(settings)


def test_bundle_starts_prometheus_with_the_web_config() -> None:
    root = Path(__file__).resolve().parents[2]
    compose = (root / "deploy" / "docker" / "docker-compose.yml").read_text("utf-8")
    assert "--web.config.file=/monitoring/prometheus/web.yml" in compose
    install = (root / "deploy" / "windows-iis" / "install.ps1").read_text("utf-8-sig")
    assert '--web.config.file=`"$promWebConfig`"' in install
    assert "(Test-Path $promWebConfig)" in install


# --- Angaben für die Tabellen in Grafana (seit 3.4.0) -------------------------------------------


@dataclass
class _Folder:
    path: str
    size_bytes: int
    file_count: int
    exists: bool = True
    complete: bool = True


@dataclass
class _Row:
    """Zeile der Lese-API, wie die Messwerte sie lesen (nur die genutzten Felder)."""

    fields: dict

    def __getattr__(self, name: str) -> object:
        try:
            return self.fields[name]
        except KeyError:
            raise AttributeError(name) from None


def test_system_metrics_carry_what_the_dashboard_tables_need() -> None:
    booted = NOW - timedelta(days=3)
    system = _System(7, "web01.example.org", [_Disk("C:", 1000, 250)])
    system.os_label = "Windows Server 2022 Standard"
    system.build_label = "20348.2849"
    system.last_update = "2026-11-12"
    system.last_boot = booted
    system.folders = [_Folder("D:/Daten", 5000, 12), _Folder("D:/weg", 0, 0, exists=False)]
    view = _View(systems=[system])
    text = render(metrics.system_families(view, NOW))
    server = 'server="web01.example.org",server_id="7"'
    assert 'os="Windows Server 2022 Standard"' in text
    assert 'build="20348.2849"' in text
    assert 'last_update="2026-11-12"' in text
    assert f"portal_system_boot_timestamp_seconds{{{server}}} {int(booted.timestamp())}" in text
    assert f"portal_system_last_report_timestamp_seconds{{{server}}} " in text
    assert f'portal_system_disk_size_bytes{{disk="C:",{server}}} 1000' in text
    assert f'portal_system_disk_free_bytes{{disk="C:",{server}}} 250' in text
    assert f'portal_system_folder_size_bytes{{path="D:/Daten",{server}}} 5000' in text
    assert f'portal_system_folder_files{{path="D:/Daten",{server}}} 12' in text
    assert "D:/weg" not in text


def test_certificate_endpoint_and_update_rows_become_series() -> None:
    expires = NOW + timedelta(days=40)
    certs = metrics.certificate_inventory_family(
        [
            _Row(
                {
                    "id": 3,
                    "name": "shop.example.org",
                    "not_after": expires,
                    "status": "aktiv",
                    "team": "Web",
                    "systems": "web01",
                    "ticket_id": None,
                }
            )
        ]
    ).render()
    assert (
        'portal_certificate_expiry_timestamp_seconds{certificate="shop.example.org",'
        f'certificate_id="3",status="aktiv",systems="web01",team="Web",ticket=""}} '
        f"{int(expires.timestamp())}" in certs
    )
    info, served, checked = metrics.endpoint_state_families(
        [
            _Row(
                {
                    "host": "shop.example.org",
                    "port": 443,
                    "status": "other",
                    "origin": "auto",
                    "served_not_after": expires,
                    "last_check_at": NOW,
                }
            ),
            _Row(
                {
                    "host": "alt.example.org",
                    "port": 8443,
                    "status": "unreachable",
                    "origin": "manual",
                    "served_not_after": None,
                    "last_check_at": None,
                }
            ),
        ]
    )
    assert 'endpoint="shop.example.org:443",origin="auto",status="other"} 1' in info.render()
    assert (
        'endpoint="alt.example.org:8443",origin="manual",status="unreachable"} 1' in info.render()
    )
    assert "alt.example.org" not in served.render()
    assert f'{{endpoint="shop.example.org:443"}} {int(NOW.timestamp())}' in checked.render()
    update = metrics.software_update_family(
        [
            _Row(
                {
                    "system": "web01.example.org",
                    "system_id": 7,
                    "product": "Editor",
                    "installed": "1.0",
                    "available": "1.1",
                }
            )
        ]
    ).render()
    assert (
        'portal_software_update_available{available="1.1",installed="1.0",product="Editor",'
        'server="web01.example.org",server_id="7"} 1' in update
    )


def test_collect_adds_the_table_series_only_with_their_sources() -> None:
    plain = metrics.collect(metrics.MetricSources(), NOW)
    assert "portal_certificate_expiry_timestamp_seconds" not in plain
    full = metrics.collect(
        metrics.MetricSources(
            certificate_rows=lambda: [],
            monitor_rows=lambda: None,
            software_updates=lambda: [],
        ),
        NOW,
    )
    assert "# TYPE portal_certificate_expiry_timestamp_seconds gauge" in full
    assert "# TYPE portal_software_update_available gauge" in full
    # Überwachung aus: keine Reihen dazu.
    assert "portal_endpoint_info" not in full


def test_install_sets_up_prometheus_https_by_default_and_never_fails_on_it() -> None:
    """Seit 3.4.1: Port 9443 ohne Angabe; was die Einrichtung verhindert, ist eine Warnung."""
    root = Path(__file__).resolve().parents[2]
    install = (root / "deploy" / "windows-iis" / "install.ps1").read_text("utf-8-sig")
    assert "[int] $PrometheusPort = 9443" in install
    assert "braucht die HTTPS-Bindung" not in install
    assert 'Write-Warning "Prometheus über HTTPS nicht eingerichtet: $promSkip.' in install
    assert "catch {" in install.split("# --- 5b.")[1].split("# --- 6.")[0]


# --- Quittieren: 14 und 30 Tage, unbegrenzt nur mit Grund (seit 3.12.0) -------------------------


@pytest.fixture
def bundle_portal(tmp_path: Path):
    """Portal mit eingerichtetem Bündel; den Alertmanager ersetzen die Tests."""
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }
    settings = load_settings_api(env)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        yield client, settings


def test_acknowledge_offers_longer_times_and_forever_needs_a_reason(
    bundle_portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = bundle_portal
    from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient
    from infraportal.monitoring.web import alerts as alerts_web

    alert = Alert(
        fingerprint="abc",
        labels={"alertname": "LaufwerkVoll", "server": "web01.example.test"},
        annotations={"summary": "Laufwerk voll"},
        starts_at=NOW,
        state="active",
        silenced_by=(),
        inhibited_by=(),
    )
    created: list[tuple[float, str]] = []
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: [alert])
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [])
    monkeypatch.setattr(
        AlertmanagerClient,
        "create_silence",
        lambda self, matchers, *, hours, created_by, comment, starts_at=None: (
            created.append((hours, comment)) or "s1"
        ),
    )
    token = _user(client, settings, "schreibt", ROLE_USER)
    page = client.get("/monitoring/").text
    for label in (">14 Tage<", ">30 Tage<", ">unbegrenzt<"):
        assert label in page, label
    # Seit 3.13.1 zweizeilig: Einzeilig war der Hinweis im Feld abgeschnitten.
    assert 'name="comment" class="ack-reason" rows="2"' in page
    assert 'placeholder="Grund (bei unbegrenzt nötig)"' in page
    ack = "/monitoring/alerts/abc/ack"

    def post(hours: str, comment: str = "") -> str:
        answer = client.post(
            ack,
            data={"csrf_token": token, "hours": hours, "comment": comment},
            follow_redirects=False,
        )
        assert answer.status_code == 303
        return answer.headers["location"].split("msg=")[1]

    assert post("336") == "acked"
    assert post("720", "Ersatz bestellt") == "acked"
    assert post("0") == "ack_reason"
    assert post("0", "   ") == "ack_reason"
    assert post("0", "Altsystem, wird nicht mehr gepflegt") == "acked"
    assert post("5") == "ack_failed"
    assert post("-1", "x") == "ack_failed"
    assert created == [
        (336, "Quittiert im Portal"),
        (720, "Ersatz bestellt"),
        (alerts_web.FOREVER_HOURS, "Altsystem, wird nicht mehr gepflegt"),
    ]
    assert (
        "Unbegrenzt quittieren geht nur mit einem Grund."
        in client.get("/monitoring/?msg=ack_reason").text
    )


def test_unlimited_silences_are_shown_as_unlimited(
    bundle_portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = bundle_portal
    from infraportal.monitoring.alertmanager import AlertmanagerClient, Silence

    now = datetime.now(UTC)
    silences = [
        Silence(
            "s1",
            (("server", "a", False),),
            now,
            now + timedelta(days=3650),
            "x",
            "für immer",
            "active",
        ),
        Silence(
            "s2",
            (("server", "b", False),),
            now,
            now + timedelta(days=30),
            "x",
            "ein Monat",
            "active",
        ),
    ]
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: silences)
    _user(client, settings, "liest", ROLE_VIEWER)
    page = client.get("/monitoring/silences").text
    assert page.count(">unbegrenzt<") == 1


# --- Quittierte Alarme in eigener Ansicht (seit 3.55.0) -------------------------------------


def _alerts_with_one_acknowledged(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Ein offener und ein quittierter Alarm; liefert die IDs der aufgehobenen Stummschaltungen."""
    from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient, Silence

    def alert(fingerprint: str, summary: str, silenced_by: tuple[str, ...]) -> Alert:
        return Alert(
            fingerprint=fingerprint,
            labels={"alertname": "LaufwerkVoll", "server": f"{fingerprint}.example.test"},
            annotations={"summary": summary},
            starts_at=NOW,
            state="suppressed" if silenced_by else "active",
            silenced_by=silenced_by,
            inhibited_by=(),
        )

    now = datetime.now(UTC)
    silence = Silence(
        "s1",
        (("server", "quittiert.example.test", False),),
        now,
        now + timedelta(days=3650),
        "schreibt",
        "Altsystem, wird abgelöst",
        "active",
    )
    expired: list[str] = []
    monkeypatch.setattr(
        AlertmanagerClient,
        "alerts",
        lambda self: [
            alert("offen", "Laufwerk C voll", ()),
            alert("quittiert", "Laufwerk D voll", ("s1",)),
        ],
    )
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [silence])
    monkeypatch.setattr(AlertmanagerClient, "expire_silence", lambda self, sid: expired.append(sid))
    return expired


def test_start_page_shows_only_open_alerts_and_links_the_acknowledged(
    bundle_portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = bundle_portal
    _alerts_with_one_acknowledged(monkeypatch)
    _user(client, settings, "liest", ROLE_VIEWER)
    start = client.get("/monitoring/").text
    assert "Laufwerk C voll" in start
    assert "Laufwerk D voll" not in start
    assert "1 quittiert" in start
    assert 'href="/monitoring/acknowledged"' in start

    page = client.get("/monitoring/acknowledged").text
    assert "Laufwerk D voll" in page
    assert "Laufwerk C voll" not in page
    assert "Altsystem, wird abgelöst" in page
    assert ">unbegrenzt<" in page
    assert ">schreibt<" in page
    assert 'aria-current="page">Quittiert<' in page
    # Lesende sehen die Ansicht, heben aber nichts auf.
    assert ">Wieder öffnen</button>" not in page


def test_only_acknowledged_alerts_leave_an_empty_start_page_with_a_link(
    bundle_portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = bundle_portal
    from infraportal.monitoring.alertmanager import AlertmanagerClient

    _alerts_with_one_acknowledged(monkeypatch)
    everything = AlertmanagerClient.alerts
    monkeypatch.setattr(
        AlertmanagerClient, "alerts", lambda self: [a for a in everything(self) if a.silenced_by]
    )
    _user(client, settings, "liest", ROLE_VIEWER)
    start = client.get("/monitoring/").text
    assert "Kein offener Alarm." in start
    assert 'href="/monitoring/acknowledged"' in start


def test_reopen_from_the_acknowledged_page_returns_there(
    bundle_portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = bundle_portal
    expired = _alerts_with_one_acknowledged(monkeypatch)
    token = _user(client, settings, "schreibt", ROLE_USER)
    assert ">Wieder öffnen</button>" in client.get("/monitoring/acknowledged").text

    def expire(back: str) -> str:
        answer = client.post(
            "/monitoring/silences/s1/expire",
            data={"csrf_token": token, "back": back},
            follow_redirects=False,
        )
        assert answer.status_code == 303
        return answer.headers["location"]

    assert expire("acknowledged") == "/monitoring/acknowledged?msg=expired"
    assert expire("") == "/monitoring/silences?msg=expired"
    # Nur bekannte Ziele: Ein fremder Wert führt nicht aus dem Portal hinaus.
    assert expire("https://example.test/") == "/monitoring/silences?msg=expired"
    assert expired == ["s1", "s1", "s1"]


def test_acknowledged_page_without_silences_still_lists_the_alerts(
    bundle_portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings = bundle_portal
    from infraportal.monitoring.alertmanager import AlertmanagerClient, BundleError

    _alerts_with_one_acknowledged(monkeypatch)

    def broken(self: object) -> list[object]:
        raise BundleError("Der Alertmanager antwortet nicht.")

    monkeypatch.setattr(AlertmanagerClient, "silences", broken)
    _user(client, settings, "liest", ROLE_VIEWER)
    page = client.get("/monitoring/acknowledged").text
    assert "Der Alertmanager antwortet nicht." in page
    assert "Laufwerk D voll" in page
