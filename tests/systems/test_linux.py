"""Seit 2.16.0: Linux-Server (Debian, Red-Hat-Familie) über SSH, extern und durch das Portal."""

from __future__ import annotations

import http.server
import importlib.util
import ssl
import threading
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.integrations import remote
from infraportal.integrations.ssh import client as ssh_client
from infraportal.systems import inventory as inv
from infraportal.systems import linux
from infraportal.systems.checks import CheckService, stopped_services, support_end
from infraportal.systems.config import CheckSettings, InventorySettings, load_inventory_settings
from infraportal.systems.models import Service
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, csrf_from, login
from .test_inventarisierung import add_system

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "skripte" / "linux-abfrage.py"
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
KEY = ssh_client.generate_key()
SSH = InventorySettings(enabled=True, ssh_user="inventar", ssh_key=KEY)


def lines(*rows: tuple[str, ...]) -> str:
    return "\n".join("\t".join(row) for row in rows) + "\n"


DEBIAN = lines(
    ("version", "1"),
    ("os", "id", "debian"),
    ("os", "name", "Debian GNU/Linux 12 (bookworm)"),
    ("os", "version_id", "12"),
    ("os", "codename", "bookworm"),
    ("os", "kernel", "6.1.0-28-amd64"),
    ("host", "fqdn", "web01.firma.example"),
    ("host", "short", "web01"),
    ("host", "now", "1795176000"),
    ("os", "uptime", "86400.25"),
    ("os", "reboot", "yes"),
    ("hw", "cpu", " Intel(R) Xeon(R)"),
    ("hw", "logical", "4"),
    ("hw", "cores", "2"),
    ("hw", "memory_kb", "4015992"),
    ("addr", "eth0", "192.0.2.10/24"),
    ("addr", "eth0", "fe80::1/64"),
    ("disk", "/", "ext4", "84331524096", "44419452928", "/dev/sda1"),
    ("disk", "/boot/efi", "vfat", "129718272", "120395776", "/dev/sda15"),
    ("pkgdate", "openssl:amd64", "2026-11-01"),
    ("pkgdate", "bash", "2026-10-02"),
    ("pkg", "openssl:amd64", "3.0.17-1~deb12u3", "Debian OpenSSL Team", ""),
    ("pkg", "bash", "5.2.15-2+b8", "Matthias Klose", ""),
    ("os", "last_change", "1794970807"),
    ("unitfile", "ssh.service", "enabled"),
    ("unitfile", "cron.service", "enabled"),
    ("unitfile", "backup.service", "enabled"),
    ("unitfile", "apt-daily.service", "static"),
    ("unit", "ssh.service", "loaded", "active", "running", "OpenBSD Secure Shell server"),
    ("unit", "cron.service", "loaded", "inactive", "dead", "Regular background program"),
    ("unit", "backup.service", "loaded", "failed", "failed", "Nightly backup"),
    ("unit", "gone.service", "not-found", "inactive", "dead", "gone.service"),
    ("end",),
)
RHEL = lines(
    ("version", "1"),
    ("os", "id", "rhel"),
    ("os", "name", "Red Hat Enterprise Linux 9.4 (Plow)"),
    ("os", "version_id", "9.4"),
    ("os", "kernel", "5.14.0-427.el9.x86_64"),
    ("host", "fqdn", "db01"),
    ("host", "short", "db01"),
    ("host", "now", "1795176000"),
    ("os", "reboot", "no"),
    ("pkg", "openssl", "1:3.0.7-27.el9", "Red Hat, Inc.", "1794970807"),
    ("missing", "Dienste"),
    ("end",),
)


def load_script():
    spec = importlib.util.spec_from_file_location("linux_abfrage", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- Eine Quelle --------------------------------------------------------------------------


def _block(text: str) -> list[str]:
    start = text.index("# --- Auswertung: Anfang")
    end = text.index("# --- Auswertung: Ende ---")
    rows = text[start:end].splitlines()[1:]
    return [row for row in rows if "# noqa: E402" not in row]


def test_portal_and_script_share_collector_and_parser() -> None:
    collector = (ROOT / "deploy" / "skripte" / "linux-abfrage.sh").read_bytes()
    assert collector.replace(b"\r\n", b"\n") == linux.COLLECTOR
    module = (ROOT / "src" / "infraportal" / "systems" / "linux.py").read_text(encoding="utf-8")
    assert _block(SCRIPT.read_text(encoding="utf-8")) == _block(module)


def test_collector_reads_without_root_and_names_every_part() -> None:
    text = linux.COLLECTOR.decode("utf-8")
    assert "sudo" not in text
    for part in ("dpkg-query", "rpm -qa", "needs-restarting", "systemctl list-units", "df -P"):
        assert part in text, part
    assert text.splitlines()[-1] == "emit end"


# --- Auswertung -----------------------------------------------------------------------------


def test_debian_output_becomes_a_valid_report() -> None:
    data = linux.parse_output(DEBIAN, "web01")
    parsed = parse_report(data)
    assert parsed.name == "web01.firma.example"
    assert (parsed.os_family, parsed.os_name, parsed.os_version) == (
        "linux",
        "Debian GNU/Linux 12 (bookworm)",
        "12",
    )
    assert parsed.os_build == "6.1.0-28-amd64"
    assert parsed.reboot_pending is True
    assert parsed.last_boot == datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
    assert [a.ip for a in parsed.addresses] == ["192.0.2.10"]
    assert [d.name for d in parsed.disks] == ["/", "/boot/efi"]
    assert parsed.hardware.memory_bytes == 4015992 * 1024
    openssl = next(s for s in parsed.software if s.name == "openssl:amd64")
    assert openssl.installed == "2026-11-01"
    states = {s.name: (s.status, s.start_type) for s in parsed.services}
    assert states["ssh"] == ("Running", "Automatic")
    assert states["cron"] == ("Inactive", "Automatic")
    assert states["backup"] == ("Failed", "Automatic")
    assert states["apt-daily"] == ("Inactive", "Manual")
    assert "gone" not in states
    # Linux: nur "failed" zählt, ein eingeschalteter, inaktiver Dienst nicht.
    assert [s.name for s in stopped_services(list(parsed.services), ())] == ["backup"]


def test_rhel_output_with_epoch_and_missing_parts() -> None:
    data = linux.parse_output(RHEL, "db01.firma.example")
    assert data["name"] == "db01.firma.example"
    assert data["fqdn"] == ""
    assert data["software"][0]["installed"] == "2026-11-18"
    assert data["missing"] == ["Dienste"]
    assert data["os"]["reboot_pending"] is False
    assert parse_report(data).software[0].version == "1:3.0.7-27.el9"


@pytest.mark.parametrize(
    "text", ["", lines(("version", "2"), ("end",)), lines(("version", "1"), ("os", "id", "x"))]
)
def test_broken_output_is_rejected(text: str) -> None:
    with pytest.raises(ValueError, match=r"Sammelteil|unvollständig"):
        linux.parse_output(text, "x")


@pytest.mark.parametrize(
    ("name", "version", "product", "ends"),
    [
        ("Debian GNU/Linux 11 (bullseye)", "11", "Debian 11 (bullseye)", date(2026, 8, 31)),
        ("Debian GNU/Linux 12 (bookworm)", "12", "Debian 12 (bookworm)", date(2028, 6, 30)),
        ("Debian GNU/Linux 13 (trixie)", "13", "Debian 13 (trixie)", date(2030, 6, 30)),
        (
            "Red Hat Enterprise Linux 8.10 (Ootpa)",
            "8.10",
            "Red Hat Enterprise Linux 8",
            date(2029, 5, 31),
        ),
        (
            "Red Hat Enterprise Linux 9.4 (Plow)",
            "9.4",
            "Red Hat Enterprise Linux 9",
            date(2032, 5, 31),
        ),
        ("Rocky Linux 9.9 (Blue Onyx)", "9.9", "Rocky Linux 9", date(2032, 5, 31)),
        ("AlmaLinux 10.0 (Purple Lion)", "10.0", "AlmaLinux 10", date(2035, 5, 31)),
    ],
)
def test_linux_support_end(name: str, version: str, product: str, ends: date) -> None:
    found = support_end(name, "", "", version)
    assert found is not None
    assert (found.product, found.ends) == (product, ends)


def test_unknown_linux_has_no_support_end() -> None:
    assert support_end("Ubuntu 24.04.1 LTS", "", "", "24.04") is None
    assert support_end("Debian GNU/Linux 10 (buster)", "", "", "10") is None


def test_failed_windows_status_is_not_invented() -> None:
    windows = Service("dienst", "Dienst", "Stopped", "Manual", "LocalSystem", "D:\\x.exe")
    assert stopped_services([windows], ()) == ()


# --- Externes Skript ------------------------------------------------------------------------


def test_script_builds_ssh_command() -> None:
    module = load_script()
    args = module.argparse.Namespace(
        ssh="ssh",
        user="inventar",
        identity="key",
        port=None,
        connect_timeout=15,
        accept_new_hostkeys=False,
        sudo=False,
    )
    command = module.ssh_command("web01.firma.example:2222", args)
    assert command[-2:] == ["inventar@web01.firma.example", "sh -s"]
    assert command[command.index("-p") : command.index("-p") + 2] == ["-p", "2222"]
    assert "StrictHostKeyChecking=yes" in command
    assert "BatchMode=yes" in command
    other = module.ssh_command("root@db01", args)
    assert other[-2] == "root@db01"


def test_script_sends_with_bearer_token_and_reports_only_the_status() -> None:
    module = load_script()
    seen: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen["auth"] = self.headers["Authorization"]
            seen["body"] = self.rfile.read(int(self.headers["Content-Length"])).decode()
            self.send_response(401 if "abgelehnt" in seen["body"] else 200)
            self.end_headers()
            self.wfile.write(b"geheime Antwort")

        def log_message(self, *args: object) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/v1/systems/report"
        context = ssl.create_default_context()
        assert module.send({"name": "web01"}, url, "t" * 40, context) == ""
        assert seen["auth"] == "Bearer " + "t" * 40
        assert module.send({"name": "abgelehnt"}, url, "t" * 40, context) == "HTTP 401"
    finally:
        server.shutdown()
        server.server_close()


def test_script_refuses_plain_http_for_the_token(tmp_path: Path) -> None:
    module = load_script()
    servers = tmp_path / "server.txt"
    servers.write_text("localhost\n", encoding="utf-8")
    token = tmp_path / "token.txt"
    token.write_text("t" * 40, encoding="utf-8")
    with pytest.raises(SystemExit):
        module.main(
            [
                "--server-file",
                str(servers),
                "--portal-url",
                "http://portal",
                "--token-file",
                str(token),
            ]
        )


# --- Schlüssel ------------------------------------------------------------------------------


def test_key_is_one_line_and_gives_the_public_part() -> None:
    assert "\n" not in KEY
    assert len(KEY) < 500
    public, fingerprint = ssh_client.public_key(KEY)
    assert public.startswith("ssh-ed25519 ")
    assert public.endswith(" infraportal")
    assert fingerprint.startswith("SHA256:")


def test_unreadable_key_is_a_setting_problem() -> None:
    with pytest.raises(ssh_client.SshQueryError) as caught:
        linux.ssh_query(
            "web01",
            username="x",
            stored_key="kein-schluessel!",
            port=22,
            timeout=5,
            check_host_key=lambda *_: "",
        )
    assert caught.value.reason == "no_account"


def test_ssh_settings_are_read_and_checked() -> None:
    loaded = load_inventory_settings({"INVENTORY_SSH_KEY": KEY, "INVENTORY_SSH_PORT": "2222"})
    assert (loaded.ssh_user, loaded.ssh_port, loaded.has_ssh) == ("inventar", 2222, True)
    assert KEY not in repr(loaded)
    with pytest.raises(ConfigError, match="INVENTORY_SSH_USER"):
        load_inventory_settings({"INVENTORY_SSH_USER": "root; rm"})


# --- Abfrage durch das Portal ----------------------------------------------------------------


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


def ssh_service(database: Database, settings: InventorySettings = SSH, **kwargs):
    calls: list[str] = []

    def fake(host, settings, check_host_key):
        calls.append(host)
        problem = check_host_key(
            host, settings.ssh_port, kwargs.get("host_key", "ssh-ed25519 AAAA eins")
        )
        if problem:
            return remote.Outcome(reason=remote.REASON_HOSTKEY, error=problem)
        return remote.Outcome(payload=linux.parse_output(DEBIAN, host))

    service = inv.InventoryService(
        database,
        settings,
        query=lambda *_: pytest.fail("WinRM statt SSH"),
        ssh=fake,
        probe=kwargs.get("probe", lambda host, port: False),
        resolve=lambda host, port: ["10.0.0.5"],
    )
    return service, calls


def test_without_winrm_account_a_new_server_goes_over_ssh(database: Database) -> None:
    system_id = add_system(database)
    service, calls = ssh_service(database)
    state = service.check_one(system_id, now=NOW)
    assert state.result == inv.RESULT_OK
    assert calls == ["web01.firma.example"]
    system = SystemRepository(database).get_system(system_id)
    assert system.os_family == "linux"
    assert service.methods()[system_id] == inv.METHOD_SSH
    # Danach entscheidet die gemeldete Familie, auch wenn WinRM eingerichtet wird.
    both = InventorySettings(
        enabled=True, username="u", password="p", ssh_user="inventar", ssh_key=KEY
    )
    assert inv.InventoryService(database, both).method(system_id, "x") == inv.METHOD_SSH


def test_with_both_ways_the_open_port_decides(database: Database) -> None:
    system_id = add_system(database)
    both = InventorySettings(
        enabled=True, username="u", password="p", ssh_user="inventar", ssh_key=KEY
    )
    only_ssh = inv.InventoryService(database, both, probe=lambda host, port: port == 22)
    assert only_ssh.method(system_id, "x") == inv.METHOD_SSH
    winrm_open = inv.InventoryService(database, both, probe=lambda host, port: True)
    assert winrm_open.method(system_id, "x") == inv.METHOD_WINRM


def test_ssh_without_key_is_a_setting_problem(database: Database) -> None:
    system_id = add_system(database)
    with database.transaction() as conn:
        conn.execute(
            "UPDATE systems SET os_family = 'linux', report_count = 1 WHERE id = ?", (system_id,)
        )
    service, calls = ssh_service(
        database, InventorySettings(enabled=True, username="u", password="p")
    )
    state = service.check_one(system_id, now=NOW)
    assert state.reason == remote.REASON_NO_ACCOUNT
    assert "SSH-Schlüssel" in state.error
    assert calls == []


def test_host_key_is_kept_and_a_new_one_needs_an_admin(database: Database) -> None:
    system_id = add_system(database)
    service, _ = ssh_service(database)
    assert service.check_one(system_id, now=NOW).result == inv.RESULT_OK
    first = service.host_key("web01.firma.example")
    assert first is not None
    assert not first.pending_fingerprint
    changed, _ = ssh_service(database, host_key="ssh-ed25519 AAAA zwei")
    state = changed.check_one(system_id, now=NOW)
    assert state.reason == remote.REASON_HOSTKEY
    assert "anderen Hostschlüssel" in state.error
    assert changed.host_key("web01.firma.example").pending_fingerprint
    assert changed.accept_host_key("web01.firma.example")
    assert changed.check_one(system_id, now=NOW).result == inv.RESULT_OK
    assert not changed.accept_host_key("web01.firma.example")


def test_failed_linux_service_is_a_finding(database: Database) -> None:
    system_id = add_system(database)
    service, _ = ssh_service(database)
    service.check_one(system_id, now=NOW)
    repository = SystemRepository(database)
    system = repository.get_system(system_id)
    found = CheckService(repository, CheckSettings()).assess_one(system, NOW)
    assert [s.name for s in found.stopped_services] == ["backup"]
    assert found.support.product == "Debian 12 (bookworm)"


# --- Verwaltung -----------------------------------------------------------------------------


def test_admin_creates_the_key_and_sees_only_the_public_part(tmp_path: Path) -> None:
    host = PortalHost(base_env(tmp_path), start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        # Seit 3.36.0 unter „Anbindungen“ (bis 3.35 auf der Seite der Anwendung).
        page = client.get("/admin/settings", params={"app": "anbindungen"})
        assert "Noch kein Schlüssel." in page.text
        token = csrf_from(page.text)
        done = client.post(
            "/admin/settings/ssh-key", data={"csrf_token": token}, follow_redirects=False
        )
        assert done.status_code == 303
        assert done.headers["location"] == "/admin/settings?app=anbindungen&msg=ssh_key_created"
        page = client.get("/admin/settings", params={"app": "anbindungen"}).text
        assert "ssh-ed25519 AAAA" in page
        assert "OPENSSH PRIVATE KEY" not in page
        assert "Fingerabdruck SHA256:" in page
        assert (
            client.post("/admin/settings/ssh-key", data={"csrf_token": "falsch"}).status_code == 403
        )
