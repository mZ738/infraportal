from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from infraportal.config import load_settings
from infraportal.env import ConfigError, apply_env_file, read_env_file
from infraportal.runtime_settings import DEFINITIONS, GUI_ONLY_KEYS, START_KEYS

from ..conftest import base_env


def test_settings_from_env(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    assert [(app.id, app.title, app.path) for app in settings.apps] == [
        ("certmanager", "Zertifikatsinventar", "/certmanager"),
        ("firewall", "Firewall-Management", "/firewall"),
        ("adperm", "AD-Berechtigungen", "/adperm"),
        ("systems", "Server / Systeme", "/systems"),
        ("software", "Software", "/software"),
        ("monitoring", "Monitoring", "/monitoring"),
        ("vulnerabilities", "Schwachstellen", "/vulnerabilities"),
        ("sap", "SAP", "/sap"),
        ("tickets", "Tickets", "/tickets"),
        ("adcompare", "AD-Vergleich", "/adcompare"),
        ("ticketboard", "Ticket-Übersicht", "/ticketboard"),
        ("adwatch", "AD-Gruppen-Wächter", "/adwatch"),
        ("reports", "Berichte", "/reports"),
        ("automic", "Automic", "/automic"),
        ("licenses", "Lizenzen und Zugänge", "/licenses"),
        ("tasks", "Aufgaben", "/tasks"),
        ("docs", "Dokumentation", "/docs"),
        ("git", "Git", "/git"),
        ("sappackages", "SAP Package Bereitstellung", "/sappackages"),
    ]
    assert settings.title == "Infrastruktur-Portal"
    assert "korrekt" not in repr(settings)


def test_base_url_gets_app_path_for_notifications(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), "BASE_URL": "https://portal.example.test/"})
    assert settings.base_url == "https://portal.example.test"
    assert settings.certificates.base_url == "https://portal.example.test/certmanager"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"PORTAL_TITLE": "x" * 65}, "PORTAL_TITLE muss 1 bis 64"),
        ({"BOOTSTRAP_ADMIN_PASSWORD": ""}, "gemeinsam gesetzt"),
        ({"BASE_URL": "portal.example.test"}, "absolute http"),
        ({"BASE_URL": "https://portal.example.test/pfad"}, "keinen Pfad"),
        ({"SESSION_TTL_HOURS": "0"}, "SESSION_TTL_HOURS muss zwischen"),
        ({"COOKIE_SECURE": "vielleicht"}, "COOKIE_SECURE muss true oder false"),
        ({"DISPLAY_TIMEZONE": "Mars/Olympus"}, "Unbekannte Zeitzone"),
    ],
)
def test_invalid_settings(tmp_path: Path, overrides: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings({**base_env(tmp_path), **overrides})


def test_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / "portal.env"
    env_file.write_text(
        "\ufeff# Kommentar\nPORTAL_TITLE='Mein Portal'\nCOOKIE_SECURE=false\n", encoding="utf-8"
    )
    environ = {"COOKIE_SECURE": "true"}
    apply_env_file(env_file, environ)
    assert environ == {"PORTAL_TITLE": "Mein Portal", "COOKIE_SECURE": "true"}


def test_env_file_error_hides_values(tmp_path: Path) -> None:
    env_file = tmp_path / "portal.env"
    env_file.write_text("SMTP_PASSWORD geheim-wert\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="Zeile 1") as excinfo:
        apply_env_file(env_file, {})
    assert "geheim" not in str(excinfo.value)


def test_env_example_is_valid() -> None:
    example = Path(__file__).parent.parent.parent / "deploy" / "docker" / "portal.env.example"
    env = read_env_file(example)
    settings = load_settings(env)
    assert [app.path for app in settings.apps] == [
        "/certmanager",
        "/firewall",
        "/adperm",
        "/systems",
        "/software",
        "/monitoring",
        "/vulnerabilities",
        "/sap",
        "/tickets",
        "/adcompare",
        "/ticketboard",
        "/adwatch",
        "/reports",
        "/automic",
        "/licenses",
        "/tasks",
        "/docs",
        "/git",
        "/sappackages",
    ]


TEMPLATE_NAME = "zertifikat-ablauf-ticket.txt"
_READ_KEY = re.compile(
    r"(?:env_str|env_int|env_bool|_parse_list|_reference_name|load_project|load_parent_id)\(\s*(?:env|source),\s*\"([A-Z0-9_]+)\""
    r"|environ\.get\(\s*\"([A-Z0-9_]+)\""
)
# PORTAL_ENV_FILE nennt die Datei selbst; HOST und PORT gehören zum Startbefehl. Alles, was es
# im Portal gibt (seit 1.19.0 fast alles), steht nicht in der Vorlage.
_NOT_IN_TEMPLATE = (
    # ENABLED_APPS liest das Portal seit 1.40.0 nur noch zur einmaligen Übernahme. PROGRAMFILES
    # ist die Windows-Variable, unter der das Portal seit 3.55.0 Tesseract sucht; keine Einstellung.
    # TESSDATA_PREFIX ist die Variable von Tesseract für den Ordner der Sprachdaten: Das
    # Docker-Image setzt sie, das Portal liest sie nur für die Bibliothek der Texterkennung.
    # SYSTEMROOT ist die Windows-Variable, unter der der Wächter der Monitoring-Dienste seit
    # 4.13.0 schtasks.exe findet; keine Einstellung.
    {"PORTAL_ENV_FILE", "HOST", "PORT", "ENABLED_APPS", "PROGRAMFILES", "TESSDATA_PREFIX"}
    | {"SYSTEMROOT"}
    | {definition.key for definition in DEFINITIONS}
    | GUI_ONLY_KEYS
)


@pytest.mark.parametrize("platform", ["docker", "windows-iis"])
def test_env_example_lists_every_setting(platform: str) -> None:
    """Die Vorlage ist vollständig: jede gelesene Einstellung steht drin, aktiv oder als # KEY=."""
    root = Path(__file__).parent.parent.parent
    used: set[str] = set()
    for source in (root / "src" / "infraportal").rglob("*.py"):
        for match in _READ_KEY.finditer(source.read_text(encoding="utf-8")):
            used.add(match.group(1) or match.group(2))
    assert {"AZDO_PAT", "SMTP_HOST", "AZDO_FIELD_DUE_DATE"} <= used
    example = (root / "deploy" / platform / "portal.env.example").read_text(encoding="utf-8")
    listed = set(re.findall(r"^(?:# )?([A-Z][A-Z0-9_]*)=", example, flags=re.MULTILINE))
    assert used - _NOT_IN_TEMPLATE - listed == set()
    # Nichts Überholtes: Jeder Schlüssel der Vorlage wird auch gelesen, und es sind Start-Werte.
    assert listed - used == set()
    assert listed <= START_KEYS
    # Jede Einstellung ist beschrieben: Vor jedem Block von Schlüsseln steht ein Kommentar.
    lines = example.splitlines()
    for number, line in enumerate(lines):
        if re.match(r"^(?:# )?[A-Z][A-Z0-9_]*=", line):
            before = lines[number - 1]
            assert before.startswith("#") or re.match(r"^[A-Z][A-Z0-9_]*=", before), line


_ACTIVE = {
    "docker": set(),
    # Seit 3.0.0 setzt der Installer die Lage des Monitoring-Bündels.
    "windows-iis": {
        "DATABASE_PATH",
        "LOG_FILE",
        "SECRET_KEY_FILE",
        "MONITORING_CONFIG_DIR",
        "MONITORING_PROMETHEUS_URL",
        "MONITORING_ALERTMANAGER_URL",
        "MONITORING_SCRAPE_URL",
        "MONITORING_BLACKBOX_URL",
        "MONITORING_GRAFANA_URL",
    },
}


@pytest.mark.parametrize("platform", ["docker", "windows-iis"])
def test_env_example_activates_only_the_minimum(platform: str) -> None:
    root = Path(__file__).parent.parent.parent
    example = (root / "deploy" / platform / "portal.env.example").read_text(encoding="utf-8")
    assert set(re.findall(r"^([A-Z][A-Z0-9_]*)=", example, flags=re.MULTILINE)) == _ACTIVE[platform]


def test_start_values_and_portal_settings_do_not_overlap() -> None:
    """Seit 1.19.0: Was im Portal steht, gibt es nicht als Start-Wert, und umgekehrt."""
    assert not START_KEYS & {definition.key for definition in DEFINITIONS}


@pytest.mark.parametrize("platform", ["docker", "windows-iis"])
def test_env_example_has_no_webui_marks(platform: str) -> None:
    root = Path(__file__).parent.parent.parent
    example = (root / "deploy" / platform / "portal.env.example").read_text(encoding="utf-8")
    assert "[WebUI]" not in example


def test_installer_can_switch_cookie_secure_off() -> None:
    """Ohne HTTPS-Bindung schreibt der Installer COOKIE_SECURE=false in die neue Datei."""
    root = Path(__file__).parent.parent.parent
    example = (root / "deploy" / "windows-iis" / "portal.env.example").read_text(encoding="utf-8")
    installer = (root / "deploy" / "windows-iis" / "install.ps1").read_text(encoding="utf-8-sig")
    assert "\n# COOKIE_SECURE=true\n" in example.replace("\r\n", "\n")
    assert '.Replace("# COOKIE_SECURE=true", "COOKIE_SECURE=false")' in installer


def test_windows_env_example_is_valid(tmp_path: Path) -> None:
    example = Path(__file__).parent.parent.parent / "deploy" / "windows-iis" / "portal.env.example"
    # Unter Linux (CI) wären die Backslashes der Windows-Vorlage Teil des Dateinamens.
    raw = example.read_text(encoding="utf-8")
    if os.sep != "\\":
        raw = raw.replace("\\", "/")
    content = raw.replace("__DATA_ROOT__", str(tmp_path))
    env_file = tmp_path / "portal.env"
    env_file.write_text(content, encoding="utf-8")
    settings = load_settings(read_env_file(env_file))
    assert [app.path for app in settings.apps] == [
        "/certmanager",
        "/firewall",
        "/adperm",
        "/systems",
        "/software",
        "/monitoring",
        "/vulnerabilities",
        "/sap",
        "/tickets",
        "/adcompare",
        "/ticketboard",
        "/adwatch",
        "/reports",
        "/automic",
        "/licenses",
        "/tasks",
        "/docs",
        "/git",
        "/sappackages",
    ]
