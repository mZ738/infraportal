"""Funde weiterer Prüfungen (2.8.1): Fuzzing, Scans, Wiederherstellung.

Geprüft wurde mit ZAP, Trivy und Samba-AD. Hier stehen die Tests zu dem, was sich am Code ändern
ließ.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.env import ConfigError

from ..conftest import base_env

ROOT = Path(__file__).parent.parent.parent
HUGE = "9" * 30


@pytest.mark.parametrize(
    "path",
    [
        f"/systems/systems/{HUGE}",
        f"/systems/systems/{HUGE}/edit",
        f"/systems/servers/{HUGE}/edit",
        f"/software/products/{HUGE}",
        f"/software/jobs/{HUGE}",
        f"/firewall/servers/{HUGE}",
        f"/firewall/servers/{HUGE}/rules/{HUGE}/delete",
        f"/certmanager/certificates/{HUGE}",
    ],
)
def test_a_number_sqlite_cannot_hold_is_not_found(logged_in: TestClient, path: str) -> None:
    """Bis 2.8.0: ``OverflowError`` und HTTP 500 in Server / Systeme und Software."""
    assert logged_in.get(path).status_code == 404


def test_healthz_answers_head(client: TestClient) -> None:
    """Überwachung fragt oft mit HEAD; bis 2.8.0 kam 405."""
    response = client.head("/healthz")
    assert response.status_code == 200
    assert response.content == b""


def test_nothing_from_the_portal_is_embedded_elsewhere(client: TestClient) -> None:
    for path in ("/login", "/-/static/style.css", "/healthz"):
        headers = client.get(path).headers
        assert headers["Cross-Origin-Resource-Policy"] == "same-origin", path
        assert headers["Cross-Origin-Embedder-Policy"] == "require-corp", path


@pytest.mark.parametrize("name", ["'\"", "Europe/Nirgendwo", "../../etc/passwd", "a\x00b", ""])
def test_unknown_timezone_is_a_config_error(tmp_path: Path, name: str) -> None:
    """Unter Windows warf ein Name mit Anführungszeichen ``OSError``: HTTP 500 beim Speichern."""
    env = {**base_env(tmp_path), "DISPLAY_TIMEZONE": name}
    if name == "":
        assert load_settings(env).display_timezone.key == "Europe/Berlin"
        return
    with pytest.raises(ConfigError, match="Zeitzone"):
        load_settings(env)


def test_timezone_os_error_is_a_config_error(tmp_path: Path, monkeypatch) -> None:
    """Derselbe Fall, unabhängig vom Betriebssystem des Testlaufs."""
    from infraportal import config

    def broken(name: str):
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(config, "ZoneInfo", broken)
    with pytest.raises(ConfigError, match="Zeitzone"):
        load_settings({**base_env(tmp_path), "DISPLAY_TIMEZONE": "Europe/Berlin"})


def test_the_running_image_has_no_pip() -> None:
    """Trivy meldete die in pip eingebetteten Bibliotheken; gebraucht wird pip dort nie."""
    text = (ROOT / "deploy/docker/Dockerfile").read_text(encoding="utf-8")
    final = text[text.rindex("\nFROM ") :]
    assert "/usr/local/bin/python -m pip uninstall -y" in final
    assert "/opt/venv/bin/python -m pip uninstall -y pip" in text
    assert "apt-get -y upgrade" in final
    # Erst die Korrekturen von Debian, dann die eigene SQLite: apt verträgt das erzwungene
    # Entfernen von libsqlite3-0 danach nicht mehr.
    assert final.index("apt-get -y upgrade") < final.index("dpkg --purge")


def test_iis_does_not_announce_arr() -> None:
    text = (ROOT / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    assert '-Name "arrResponseHeader" -Value $false' in text


def test_installer_disables_old_tls_only_on_request() -> None:
    """Seit 2.9.0: Die Einstellung gilt für den ganzen Server, deshalb nur mit Schalter."""
    text = (ROOT / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    assert "[switch] $DisableLegacyTls" in text
    block = text[text.index("if ($DisableLegacyTls) {") :]
    block = block[: block.index("# --- 6b.")]
    assert '"TLS 1.0", "TLS 1.1"' in block
    assert "-Name Enabled -Value 0 -PropertyType DWord" in block
    # Nur die Serverseite: ausgehende Verbindungen anderer Programme bleiben.
    assert '"Server"' in block
    assert '"Client"' not in block
    # Außerhalb des Blocks fasst der Installer Schannel nicht an.
    assert text.count("SCHANNEL") == text[text.index("# --- 6. TLS") :].count("SCHANNEL")
    example = (ROOT / "deploy/windows-iis/install.config.example.psd1").read_text("utf-8-sig")
    assert "# DisableLegacyTls = $true" in example
