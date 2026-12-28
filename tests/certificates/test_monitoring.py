"""Überwachung: Ziele aus den DNS-Namen, Prüfung, Pausieren, Seiten und API."""

from __future__ import annotations

import socket
import ssl
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.audit import AuditLog
from infraportal.certificates import monitoring
from infraportal.certificates.monitoring import (
    RESULT_BLOCKED,
    RESULT_OK,
    RESULT_UNREACHABLE,
    AddressPolicy,
    MonitorService,
    ProbeResult,
    TargetError,
    certificate_hosts,
    common_name_suggestion,
    host_matches,
    normalize_host,
    parse_port,
    tls_probe,
)
from infraportal.db import Database, utc_now
from infraportal.repository import ROLE_VIEWER
from infraportal.repository import Repository as UserRepository
from infraportal.web import create_app

from ..conftest import load_settings_api
from .conftest import (
    TEST_PASSWORD,
    CertBundle,
    PrefixedClient,
    csrf_from,
    login,
    make_bundle,
    upload,
)

# --- Bausteine -------------------------------------------------------------------------------


def test_normalize_host() -> None:
    assert normalize_host(" App.Example.COM. ") == "app.example.com"
    assert normalize_host("[2001:db8::1]") == "2001:db8::1"
    assert normalize_host("10.0.0.5") == "10.0.0.5"
    for bad in ("", "*.example.com", "http://x", "a b", "-x.example", "x" * 64 + ".example"):
        with pytest.raises(TargetError):
            normalize_host(bad)


def test_parse_port() -> None:
    assert parse_port("") == 443
    assert parse_port(" 8443 ") == 8443
    for bad in ("0", "65536", "abc"):
        with pytest.raises(TargetError):
            parse_port(bad)


def test_host_matches_wildcard_one_label() -> None:
    assert host_matches("*.example.com", "www.example.com")
    assert not host_matches("*.example.com", "a.b.example.com")
    assert not host_matches("*.example.com", "example.com")
    assert host_matches("App.Example.com", "app.example.com")


def test_certificate_hosts() -> None:
    hosts, wildcards = certificate_hosts(
        [
            "DNS:a.example.com",
            "DNS:*.example.com",
            "IP:10.0.0.1",
            "E-Mail:x@y.example",
            "DNS:a.example.com",
        ]
    )
    assert hosts == ["a.example.com", "10.0.0.1"]
    assert wildcards == ["*.example.com"]


def test_common_name_suggestion_without_san() -> None:
    # SAP-Zertifikat aus STRUST: nur CN, kein SAN. Kein automatisches Ziel, nur ein Vorschlag.
    assert certificate_hosts([]) == ([], [])
    assert common_name_suggestion([], "sap01.hosting.example") == "sap01.hosting.example"
    assert common_name_suggestion(["E-Mail:x@y.example"], "10.0.0.5") == "10.0.0.5"
    # Mit DNS-Namen im SAN gibt es Ziele, also keinen Vorschlag.
    assert common_name_suggestion(["DNS:a.example.com"], "b.example.com") == ""
    for cn in ("SAPSYS", "SAP Web AS", "localhost", "fw.localdomain", "*.example.com", None, ""):
        assert common_name_suggestion([], cn) == "", cn


def test_certificate_hosts_skip_local_only_names() -> None:
    # So sieht das SAN eines selbstsignierten Geräte-Zertifikats typischerweise aus.
    hosts, _ = certificate_hosts(
        [
            "DNS:fw.example.com",
            "DNS:localhost",
            "DNS:a.localhost",
            "DNS:fw.localdomain",
            "DNS:dc01.firma.example",
            "IP:127.0.0.1",
            "IP:::1",
            "IP:fe80::1",
            "IP:169.254.1.1",
            "IP:0.0.0.0",
            "IP:::ffff:127.0.0.1",
            "IP:10.0.0.1",
        ]
    )
    # .local bleibt: viele Active-Directory-Domänen heißen so.
    assert hosts == ["fw.example.com", "dc01.firma.example", "10.0.0.1"]


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        ("10.1.2.3", True),
        ("172.16.0.1", True),
        ("192.168.1.1", True),
        ("127.0.0.1", False),
        ("::1", False),
        ("::ffff:127.0.0.1", False),
        ("fd00::1", True),
        ("::ffff:10.0.0.1", True),
        ("8.8.8.8", False),
        ("2a00:1450::1", False),
        ("169.254.169.254", False),
        ("224.0.0.1", False),
        ("0.0.0.0", False),  # noqa: S104 - nur geprüft, nicht gebunden
    ],
)
def test_address_policy_private_only(address: str, allowed: bool) -> None:
    assert AddressPolicy().allows(address) is allowed


def test_address_policy_extra_network() -> None:
    policy = AddressPolicy(["8.8.8.0/24"])
    assert policy.allows("8.8.8.8")
    assert not policy.allows("8.8.4.4")


def test_address_policy_loopback_only_when_released() -> None:
    policy = AddressPolicy(["127.0.0.0/8", "::1/128"])
    assert policy.allows("127.0.0.1")
    assert policy.allows("::1")
    assert not policy.allows("169.254.169.254")  # Link-Local nie, auch nicht freigegeben


# Die echten TLS-Prüfungen laufen gegen einen Server auf 127.0.0.1; dafür ausdrücklich freigegeben.
LOOPBACK = AddressPolicy(["127.0.0.0/8"])


def test_allowed_networks_setting(tmp_path: Path) -> None:
    env = {"DATABASE_PATH": str(tmp_path / "x.sqlite3"), "MONITOR_ALLOWED_NETWORKS": "8.8.8.8/24"}
    assert load_settings_api(env).certificates.monitoring.extra_networks == ("8.8.8.0/24",)
    from infraportal.env import ConfigError

    for bad in ("0.0.0.0/0", "kein-netz"):
        with pytest.raises(ConfigError):
            load_settings_api({**env, "MONITOR_ALLOWED_NETWORKS": bad})


# --- Echte TLS-Prüfung gegen einen lokalen Server --------------------------------------------


@pytest.fixture
def tls_server(tmp_path: Path, bundle: CertBundle) -> Iterator[int]:
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_bytes(bundle.leaf_pem)
    key_file.write_bytes(bundle.key_pem)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.2)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                with context.wrap_socket(conn, server_side=True):
                    pass
            except (ssl.SSLError, OSError):
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        thread.join(timeout=2)
        listener.close()


def test_tls_probe_reads_served_certificate(tls_server: int, bundle: CertBundle) -> None:
    result = tls_probe("127.0.0.1", tls_server, 3.0, LOOPBACK)
    assert result.result == RESULT_OK
    assert result.der == bundle.leaf_der
    fingerprint, subject, not_after = monitoring.describe_der(result.der)
    assert fingerprint.count(":") == 31
    assert "app.firma.example" in subject
    assert not_after == bundle.leaf_cert.not_valid_after_utc


def test_tls_probe_closed_port() -> None:
    with socket.create_server(("127.0.0.1", 0)) as sock:
        port = sock.getsockname()[1]
    result = tls_probe("127.0.0.1", port, 2.0, LOOPBACK)
    assert result.result == RESULT_UNREACHABLE
    # Linux lehnt ab, Windows wiederholt den Verbindungsaufbau bis zur Zeitüberschreitung.
    assert result.error in {"Verbindung abgelehnt", "Zeitüberschreitung"}


def test_tls_probe_never_connects_to_public_address() -> None:
    result = tls_probe("8.8.8.8", 443, 2.0, AddressPolicy())
    assert result.result == RESULT_BLOCKED
    assert "nicht erlaubt" in result.error


def test_tls_probe_loopback_blocked_by_default(tls_server: int) -> None:
    result = tls_probe("127.0.0.1", tls_server, 2.0, AddressPolicy())
    assert result.result == RESULT_BLOCKED


# --- Ablauf mit gefälschter Prüfung ----------------------------------------------------------


class FakeProbe:
    def __init__(self) -> None:
        self.answers: dict[str, ProbeResult] = {}
        self.calls: list[str] = []

    def __call__(self, host: str, port: int, timeout: float, policy: AddressPolicy) -> ProbeResult:
        self.calls.append(f"{host}:{port}")
        return self.answers.get(host, ProbeResult(RESULT_UNREACHABLE, "Zeitüberschreitung"))


@pytest.fixture
def monitor(logged_in: PrefixedClient, bundle: CertBundle) -> MonitorService:
    assert upload(logged_in, bundle.leaf_pem).status_code == 303
    service: MonitorService = logged_in.app.state.certificates.state.monitor
    service.probe = FakeProbe()
    return service


def _shift_clock(monkeypatch: pytest.MonkeyPatch, days: float) -> None:
    moved = utc_now() + timedelta(days=days)
    monkeypatch.setattr(monitoring, "utc_now", lambda: moved)


def test_targets_from_dns_names(monitor: MonitorService) -> None:
    added, removed = monitor.sync_targets()
    assert (added, removed) == (3, 0)
    assert sorted(t.endpoint for t in monitor.targets()) == [
        "192.0.2.10:443",
        "alt.firma.example:443",
        "app.firma.example:443",
    ]
    assert monitor.sync_targets() == (0, 0)


def test_run_marks_match_and_unknown(monitor: MonitorService, bundle: CertBundle) -> None:
    other = make_bundle("fremd.firma.example", serial=0x99)
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    probe.answers["app.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.5", bundle.leaf_der)
    probe.answers["alt.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.6", other.leaf_der)
    probe.answers["192.0.2.10"] = ProbeResult(RESULT_BLOCKED, "Adresse nicht erlaubt (192.0.2.10)")
    summary = monitor.run_once()
    assert (summary.checked, summary.ok, summary.blocked) == (3, 2, 1)
    status = {v.target.host: v.status for v in monitor.views()}
    assert status == {
        "app.firma.example": "ok",
        "alt.firma.example": "unknown",
        "192.0.2.10": "blocked",
    }
    # Im Takt nicht noch einmal geprüft.
    probe.calls.clear()
    assert monitor.run_once().checked == 0
    assert probe.calls == []


def test_unreachable_target_is_paused_after_days(
    monitor: MonitorService, monkeypatch: pytest.MonkeyPatch, core_settings
) -> None:
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    monitor.run_once()
    target = next(t for t in monitor.targets() if t.host == "app.firma.example")
    assert target.failing_since is not None
    assert not target.paused
    _shift_clock(monkeypatch, 6)
    monitor.run_once()
    assert not monitor.get(target.id).paused  # type: ignore[union-attr]
    _shift_clock(monkeypatch, 7.1)
    summary = monitor.run_once()
    assert "app.firma.example:443" in summary.paused
    paused = monitor.get(target.id)
    assert paused is not None
    assert paused.paused
    assert paused.paused_by == "automatisch"
    entries = AuditLog(Database(core_settings.database_path)).entries()
    assert any(e.actor == "Überwachung" and e.target == "app.firma.example:443" for e in entries)
    # Pausiert: im normalen Takt nicht mehr geprüft.
    probe.calls.clear()
    _shift_clock(monkeypatch, 8)
    monitor.run_once()
    assert "app.firma.example:443" not in probe.calls


def test_paused_target_retried_and_resumed(
    monitor: MonitorService, monkeypatch: pytest.MonkeyPatch, bundle: CertBundle
) -> None:
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    monitor.run_once()
    _shift_clock(monkeypatch, 8)
    monitor.run_once()
    target = next(t for t in monitor.targets() if t.host == "app.firma.example")
    assert target.paused
    probe.answers["app.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.5", bundle.leaf_der)
    _shift_clock(monkeypatch, 20)
    monitor.run_once()
    assert monitor.get(target.id).paused  # type: ignore[union-attr]  # noch keine 30 Tage
    _shift_clock(monkeypatch, 39)
    summary = monitor.run_once()
    assert "app.firma.example:443" in summary.resumed
    resumed = monitor.get(target.id)
    assert resumed is not None
    assert not resumed.paused
    assert resumed.result == RESULT_OK


def test_manual_pause_is_not_retried(monitor: MonitorService, monkeypatch) -> None:
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    monitor.sync_targets()
    target = monitor.targets()[0]
    assert monitor.set_paused(target.id, True, actor="admin")
    _shift_clock(monkeypatch, 90)
    monitor.run_once()
    assert target.endpoint not in probe.calls
    assert monitor.set_paused(target.id, False, actor="admin")
    monitor.run_once()
    assert target.endpoint in probe.calls


def test_manual_target_on_other_port(monitor: MonitorService) -> None:
    monitor.sync_targets()
    target = monitor.add_manual("app.firma.example", "8443", actor="admin", certificate_id=None)
    assert target.origin == "manual"
    # Der automatische Eintrag für Port 443 bleibt daneben bestehen.
    assert {t.endpoint for t in monitor.targets()} >= {
        "app.firma.example:443",
        "app.firma.example:8443",
    }
    assert monitor.delete_manual(target.id)
    assert not monitor.delete_manual(monitor.targets()[0].id)  # automatische nicht löschbar


def test_archived_certificate_loses_auto_targets(
    monitor: MonitorService, logged_in: PrefixedClient
) -> None:
    monitor.sync_targets()
    page = logged_in.get("/certificates/1")
    logged_in.post(
        "/certificates/1/archive",
        data={"csrf_token": csrf_from(page.text), "archived": "1"},
        follow_redirects=False,
    )
    assert monitor.sync_targets() == (0, 3)


# --- Seiten, Rollen, API ---------------------------------------------------------------------


def test_monitoring_page_and_detail(monitor: MonitorService, logged_in, bundle) -> None:
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    probe.answers["app.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.5", bundle.leaf_der)
    page = logged_in.get("/monitoring")
    assert page.status_code == 200
    assert "noch keiner" in page.text
    run = logged_in.post(
        "/monitoring/run", data={"csrf_token": csrf_from(page.text)}, follow_redirects=False
    )
    # Im Hintergrund: Die Antwort wartet nicht auf die Ziele.
    assert run.status_code == 303
    assert run.headers["location"].endswith("/monitoring?msg=run_started")
    monitor.wait(10)
    assert not monitor.running
    run = logged_in.get("/monitoring?msg=run_started")
    assert "läuft im Hintergrund" in run.text
    assert "3 geprüft" in run.text  # Letzter Lauf
    assert '<p class="muted small">passt: 1 · nicht erreichbar: 2</p>' in run.text
    assert "app.firma.example:443" in run.text
    assert "passt" in run.text
    detail = logged_in.get("/certificates/1")
    assert "Ausgeliefert an" in detail.text
    # Mit SAN: kein Vorschlag aus dem Common Name.
    assert 'autocomplete="off" value=""></label>' in detail.text
    assert "kein automatisches Ziel" not in detail.text
    assert "liefert dieses Zertifikat aus" in detail.text
    overview = logged_in.get("/")

    assert '<span aria-hidden="true">⚠ </span>2' in overview.text


def test_second_run_is_refused_while_one_runs(monitor: MonitorService, logged_in) -> None:
    release = threading.Event()
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]

    def slow(host: str, port: int, timeout: float, policy: AddressPolicy) -> ProbeResult:
        release.wait(10)
        return probe(host, port, timeout, policy)

    monitor.probe = slow
    try:
        assert monitor.start_background()
        assert monitor.running
        assert not monitor.start_background()
        page = logged_in.get("/monitoring")
        assert "läuft gerade" in page.text
        busy = logged_in.post(
            "/monitoring/run", data={"csrf_token": csrf_from(page.text)}, follow_redirects=False
        )
        assert busy.headers["location"].endswith("/monitoring?msg=run_busy")
    finally:
        release.set()
        monitor.wait(10)
    assert not monitor.running
    assert monitor.last_run() is not None


def test_add_target_from_form(monitor: MonitorService, logged_in) -> None:
    page = logged_in.get("/monitoring")
    token = csrf_from(page.text)
    bad = logged_in.post(
        "/monitoring/targets", data={"csrf_token": token, "host": "*.x.example", "port": "70000"}
    )
    assert bad.status_code == 400
    assert "kein gültiger Hostname" in bad.text
    # Beide Fehler am Feld, oben als Übersicht mit Sprunglinks (seit 1.24.0).
    assert '<a href="#field-host">' in bad.text
    assert '<a href="#field-port">Der Port muss zwischen 1 und 65535 liegen.</a>' in bad.text
    assert 'id="field-host" name="host"' in bad.text
    assert 'aria-describedby="field-port-error"' in bad.text
    assert "<title>Fehler: Überwachung" in bad.text
    ok = logged_in.post(
        "/monitoring/targets",
        data={"csrf_token": token, "host": "intern.firma.example", "port": "8443"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert any(t.endpoint == "intern.firma.example:8443" for t in monitor.targets())
    from_detail = logged_in.post(
        "/monitoring/targets",
        data={
            "csrf_token": token,
            "host": "x.firma.example",
            "certificate_id": "1",
            "back": "certificate",
        },
        follow_redirects=False,
    )
    assert from_detail.headers["location"] == "/certificates/1?msg=target_added"
    # Die Seite kommt auf dem Reiter der Adressen zurück.
    back = logged_in.get("/certificates/1?msg=target_added").text
    assert 'href="#ausgeliefert" data-tab-selected' in back
    linked = next(t for t in monitor.targets() if t.host == "x.firma.example")
    assert linked.certificate_id == 1


def test_delete_target_needs_checkbox(monitor: MonitorService, logged_in) -> None:
    page = logged_in.get("/monitoring")
    token = csrf_from(page.text)
    logged_in.post(
        "/monitoring/targets",
        data={"csrf_token": token, "host": "weg.firma.example", "port": "443"},
        follow_redirects=False,
    )
    target = next(t for t in monitor.targets() if t.host == "weg.firma.example")
    page = logged_in.get("/monitoring").text
    assert '<details class="confirm-delete">' in page
    assert 'name="confirm" value="1" required' in page
    refused = logged_in.post(f"/monitoring/targets/{target.id}/delete", data={"csrf_token": token})
    assert refused.status_code == 400
    assert "Bitte das Löschen bestätigen." in refused.text
    assert monitor.get(target.id) is not None
    done = logged_in.post(
        f"/monitoring/targets/{target.id}/delete",
        data={"csrf_token": token, "confirm": "1"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert monitor.get(target.id) is None


def test_viewer_reads_but_cannot_change(monitor: MonitorService, logged_in, core_settings) -> None:
    UserRepository(Database(core_settings.database_path)).create_user(
        "leser", TEST_PASSWORD, ROLE_VIEWER
    )
    monitor.sync_targets()
    target = monitor.targets()[0]
    with PrefixedClient(logged_in.app, "/certmanager") as viewer:
        assert login(viewer, "leser").status_code == 303
        page = viewer.get("/monitoring")
        assert page.status_code == 200
        assert "Überwachung" in viewer.get("/").text
        denied = viewer.post(
            f"/monitoring/targets/{target.id}/pause",
            data={"csrf_token": csrf_from(page.text)},
            follow_redirects=False,
        )
        assert denied.status_code == 403
    assert not monitor.get(target.id).paused  # type: ignore[union-attr]


def test_disabled_monitoring_hides_everything(tmp_path: Path) -> None:
    settings = load_settings_api(
        {
            "DATABASE_PATH": str(tmp_path / "t.sqlite3"),
            "COOKIE_SECURE": "false",
            "NOTIFY_ENABLED": "false",
            "MONITOR_ENABLED": "false",
            "BOOTSTRAP_ADMIN_USERNAME": "admin",
            "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
            "API_TOKEN": "t" * 40,
        }
    )
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/certmanager") as client:
        assert login(client).status_code == 303
        assert client.get("/monitoring").status_code == 404
        assert "/certmanager/monitoring" not in client.get("/").text
        api = client.get(
            "http://testserver/api/v1/certmanager/monitoring",
            headers={"Authorization": "Bearer " + "t" * 40},
        )
        assert api.status_code == 404


def test_api_lists_targets(tmp_path: Path, bundle: CertBundle) -> None:
    token = "r" * 40
    settings = load_settings_api(
        {
            "DATABASE_PATH": str(tmp_path / "t.sqlite3"),
            "COOKIE_SECURE": "false",
            "NOTIFY_ENABLED": "false",
            "BOOTSTRAP_ADMIN_USERNAME": "admin",
            "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
            "API_READ_TOKEN": token,
        }
    )
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/certmanager") as client:
        assert login(client).status_code == 303
        assert upload(client, bundle.leaf_pem).status_code == 303
        service: MonitorService = app.state.certificates.state.monitor
        fake = FakeProbe()
        fake.answers["app.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.5", bundle.leaf_der)
        service.probe = fake
        service.run_once()
        response = client.get(
            "http://testserver/api/v1/certmanager/monitoring",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 200
    items = {item["host"]: item for item in response.json()}
    assert items["app.firma.example"]["status"] == "ok"
    assert items["app.firma.example"]["served_certificate_id"] == 1
    assert items["app.firma.example"]["expected_certificate_ids"] == [1]
    assert items["alt.firma.example"]["status"] == "unreachable"


def test_job_is_shown_on_info_page(monitor: MonitorService, logged_in) -> None:
    monitor.run_once()
    info = logged_in.get("http://testserver/info")
    assert "Überwachung der Adressen" in info.text


def test_client_fixture_unused_guard(client: TestClient) -> None:
    """Die Seite verlangt eine Anmeldung."""
    response = client.get("/monitoring", follow_redirects=False)
    assert response.status_code in {303, 307}


def test_team_comes_from_the_certificate(monitor: MonitorService, logged_in) -> None:
    """Seit 3.45.0: Adressen haben kein eigenes Sachgebiet; es kommt vom Zertifikat."""
    monitor.sync_targets()
    assert {v.target.host: v.team for v in monitor.views()} == {
        "192.0.2.10": "Betrieb",
        "alt.firma.example": "Betrieb",
        "app.firma.example": "Betrieb",
    }
    page = logged_in.get("/monitoring").text
    assert "Sachgebiet: Betrieb" in page
    with monitor._db.transaction() as conn:
        conn.execute("UPDATE certificates SET team = ''")
    assert {v.team for v in monitor.views()} == {""}
    assert "Sachgebiet: fehlt" in logged_in.get("/monitoring").text


def test_add_target_is_a_button_above_the_list(logged_in: PrefixedClient) -> None:
    """„Ziel eintragen“ klappt über der Liste auf."""
    service: MonitorService = logged_in.app.state.certificates.state.monitor
    service.probe = FakeProbe()
    empty = logged_in.get("/monitoring").text
    # Ohne Ziel ist das Formular von Anfang an offen.
    assert '<details class="create-fold" id="ziel-neu" open>' in empty
    assert '<summary class="button primary">Ziel eintragen</summary>' in empty
    assert empty.index('id="ziel-neu"') < empty.index("Noch keine Ziele.")
    token = csrf_from(empty)
    added = logged_in.post(
        "/monitoring/targets",
        data={"csrf_token": token, "host": "intern.firma.example", "port": "8443"},
        follow_redirects=False,
    )
    assert added.status_code == 303
    page = logged_in.get("/monitoring").text
    assert '<details class="create-fold" id="ziel-neu">' in page
    assert page.index('id="ziel-neu"') < page.index("<caption")
    bad = logged_in.post(
        "/monitoring/targets", data={"csrf_token": token, "host": "*.x.example", "port": "70000"}
    )
    assert bad.status_code == 400
    assert '<details class="create-fold" id="ziel-neu" open>' in bad.text


def test_detail_has_tabs_and_the_address_fold(monitor: MonitorService, logged_in) -> None:
    """Kopf und Reiter; „Adresse eintragen“ ist ein Knopf über der Liste."""
    page = logged_in.get("/certificates/1").text
    keys = ["angaben", "zertifikat", "ausgeliefert"]
    positions = [page.index(f'<a id="tab-{key}" href="#{key}"') for key in keys]
    assert positions == sorted(positions)
    for key in keys:
        assert f'<div class="tab-panel" id="{key}" data-tab-panel>' in page
    assert 'href="#angaben" data-tab-selected' in page
    assert page.count("data-tab-selected") == 1
    assert "/-/static/tabs.js" in page
    count = len([t for t in monitor.targets() if t.certificate_id == 1])
    assert f'Ausgeliefert an <span class="tab-count">{count}</span>' in page
    fold = '<details class="create-fold" id="adresse-neu"'
    assert (fold + " open>" in page) is (count == 0)
    assert page.index(fold) < page.index("Alle Ziele der Überwachung")
    if count:
        assert page.index(fold) < page.index("Überwachungsziele dieses Zertifikats")
