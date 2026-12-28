"""Seit 2.5.1: Tests für Stellen, die die Abdeckungsmessung als ungeprüft zeigte.

Gemessen mit ``coverage run --branch`` über den ganzen Testlauf (2.5.0: 92 % der Zeilen). Die
Auswahl folgt dem Risiko, nicht der Zahl: echte Installer-Dateien (bisher nur mit einer
Umgebungsvariablen geprüft und deshalb in jedem Lauf übersprungen), die Auswertung echter
AD-Einträge, Schlüsseldatei und Passwörter, die Anmeldesperre und die Grenzen beim Einlesen.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from ldap3 import MOCK_SYNC, Connection, Server

from infraportal.adauth import AdLogin
from infraportal.adlogin_settings import AdLoginSettings
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.integrations.ldap.settings import AdSettings
from infraportal.secretstore import SecretBox, SecretError, create_key_file
from infraportal.security import (
    MAX_PASSWORD_LENGTH,
    LoginThrottle,
    PasswordPolicyError,
    hash_password,
    validate_password,
    verify_password,
)
from infraportal.software import installer, versions
from infraportal.software.repository import SoftwareRepository
from infraportal.software.scanner import Scanner

from ..conftest import base_env

WINDOWS = os.name == "nt"
NOW = datetime(2026, 11, 16, 6, tzinfo=UTC)


# --- Echte Installer-Dateien ------------------------------------------------------------------


@pytest.mark.skipif(not WINDOWS, reason="python.exe ist nur unter Windows eine PE-Datei")
def test_reads_version_and_publisher_of_a_real_exe(tmp_path: Path) -> None:
    exe = tmp_path / "setup.exe"
    shutil.copy(sys.executable, exe)
    info = installer.read(exe)
    assert info.kind == installer.KIND_EXE
    assert info.version is not None
    assert info.version[:2] == sys.version_info[:2]
    assert info.publisher == "Python Software Foundation"
    assert info.product_name


@pytest.mark.skipif(not WINDOWS, reason="python.exe ist nur unter Windows eine PE-Datei")
@pytest.mark.parametrize(
    ("marker", "kind"),
    [
        (b"Nullsoft Install System", installer.KIND_NSIS),
        (b"Inno Setup Setup Data", installer.KIND_INNO),
        (b"InstallShield", installer.KIND_INSTALLSHIELD),
    ],
)
def test_installer_kind_comes_from_the_marker(tmp_path: Path, marker: bytes, kind: str) -> None:
    exe = tmp_path / "setup.exe"
    exe.write_bytes(Path(sys.executable).read_bytes() + b"\0" * 64 + marker)
    assert installer.read(exe).kind == kind


def _cached_msi() -> Path | None:
    """Eine von Windows zwischengespeicherte MSI, die kleinste; ohne keine Prüfung."""
    folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Installer"
    with contextlib.suppress(OSError):
        files = sorted(folder.glob("*.msi"), key=lambda path: path.stat().st_size)
        return files[0] if files else None
    return None


@pytest.mark.skipif(_cached_msi() is None, reason="keine zwischengespeicherte MSI vorhanden")
def test_reads_a_real_msi(tmp_path: Path) -> None:
    msi = tmp_path / "setup.msi"
    shutil.copy(_cached_msi(), msi)
    info = installer.read(msi)
    assert info.kind == installer.KIND_MSI
    assert info.version is not None
    assert info.product_code == installer.normalize_guid(info.product_code) != ""


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("liesmich.txt", b"Text", "Nur .msi und .exe"),
        ("setup.exe", b"MZ kein echtes Programm", "Keine Windows-Programmdatei"),
        ("setup.msi", b"keine MSI", "MSI nicht lesbar"),
        ("leer.msi", b"", "MSI nicht lesbar"),
    ],
)
def test_unreadable_files_name_the_reason(
    tmp_path: Path, name: str, content: bytes, message: str
) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(installer.InstallerError, match=message):
        installer.read(path)


def test_scan_stops_at_the_size_limit_and_keeps_the_reason(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    folder = tmp_path / "gross"
    folder.mkdir()
    (folder / "setup.msi").write_bytes(b"\0" * (1024 * 1024 + 1))
    (folder / "kaputt.exe").write_bytes(b"kein Programm")
    product_id = SoftwareRepository(database).add_product("Groß", str(folder), now=NOW)
    product = Scanner(database, replace(settings.software, max_file_mb=1)).run_one(product_id)
    assert product is not None
    reasons = {f.file_name: f.error for f in product.files}
    assert reasons["setup.msi"] == "größer als 1 MB, nicht gelesen"
    assert reasons["kaputt.exe"].startswith("Keine Windows-Programmdatei")
    broken = next(f for f in product.files if f.file_name == "kaputt.exe")
    assert len(broken.sha256) == 64  # gelesen, aber kein Installer: Prüfsumme bleibt


def test_root_folder_adds_each_subfolder_once(tmp_path: Path) -> None:
    root = tmp_path / "software"
    for name in ("PuTTY", "Notepad++"):
        (root / name).mkdir(parents=True)
    (root / "liesmich.txt").write_text("keine Ordner", encoding="utf-8")
    settings = load_settings({**base_env(tmp_path), "SOFTWARE_ROOT": str(root)})
    database = Database(settings.database_path)
    database.migrate()
    scanner = Scanner(database, settings.software)
    assert scanner.run()
    assert scanner.run()  # ein zweiter Lauf legt nichts doppelt an
    names = [p.name for p in SoftwareRepository(database).list_products()]
    assert sorted(names) == ["Notepad++", "PuTTY"]


def test_versions_compare_numerically() -> None:
    assert versions.parse("8.9.10") > versions.parse("8.9.9.1")
    assert versions.text(versions.parse("0.85.0.0")) == "0.85"


# --- AD: Auswertung echter Einträge (ldap3 im Testmodus) -----------------------------------


def _sid_bytes(sid: str) -> bytes:
    parts = sid.split("-")
    subs = [int(part) for part in parts[3:]]
    raw = bytes([1, len(subs)]) + int(parts[2]).to_bytes(6, "big")
    return raw + b"".join(sub.to_bytes(4, "little") for sub in subs)


class MockDirectory:
    def __init__(self) -> None:
        self.conn = Connection(
            Server("dc.firma.test"), user="cn=svc", password="x", client_strategy=MOCK_SYNC
        )
        self.conn.bind()

    def add(self, sam: str, sid: str, control: int, **names: str) -> None:
        self.conn.strategy.add_entry(
            f"CN={sam},OU=Benutzer,DC=firma,DC=test",
            {
                "objectCategory": "person",
                "objectClass": "user",
                "objectSid": _sid_bytes(sid),
                "sAMAccountName": sam,
                "userAccountControl": control,
                **names,
            },
        )

    @contextlib.contextmanager
    def session(self, domain: str, global_catalog: bool = False):
        yield self.conn


def ad_login(directory: MockDirectory) -> AdLogin:
    return AdLogin(AdLoginSettings(), AdSettings(), directory=directory)  # type: ignore[arg-type]


def test_lookup_reads_sid_name_and_whether_the_account_is_enabled() -> None:
    directory = MockDirectory()
    directory.add("anna", "S-1-5-21-1-2-3-1104", 512, givenName="Anna", sn="Muster")
    directory.add("bernd", "S-1-5-21-1-2-3-1105", 514, displayName="Bernd B.")
    login = ad_login(directory)
    identity, enabled = login._ldap_lookup("firma.test", "(sAMAccountName=anna)")
    assert (identity.sid, identity.sam, identity.domain, identity.display_name, enabled) == (
        "S-1-5-21-1-2-3-1104",
        "anna",
        "firma.test",
        "Anna Muster",
        True,
    )
    # 514 = 512 + ACCOUNTDISABLE (0x2): Das Konto ist gesperrt.
    identity, enabled = login._ldap_lookup("firma.test", "(sAMAccountName=bernd)")
    assert (identity.display_name, enabled) == ("Bernd B.", False)


def test_lookup_rejects_ambiguous_or_unknown_names() -> None:
    directory = MockDirectory()
    directory.add("anna", "S-1-5-21-1-2-3-1104", 512)
    directory.add("anna2", "S-1-5-21-1-2-3-1106", 512)
    login = ad_login(directory)
    assert login._ldap_lookup("firma.test", "(sAMAccountName=anna*)") is None
    assert login._ldap_lookup("firma.test", "(sAMAccountName=fehlt)") is None


# --- Schlüsseldatei und Passwörter ----------------------------------------------------------


def test_secret_box_refuses_a_new_key_when_encrypted_values_exist(tmp_path: Path) -> None:
    box = SecretBox(tmp_path / "secret.key", allow_create=False)
    with pytest.raises(SecretError, match="ein neuer Schlüssel machte sie unlesbar"):
        box.encrypt("geheim")
    assert not (tmp_path / "secret.key").exists()


def test_secret_box_names_a_wrong_or_broken_key(tmp_path: Path) -> None:
    first = SecretBox(tmp_path / "a.key")
    stored = first.encrypt("geheim")
    assert first.decrypt(stored) == "geheim"
    other = tmp_path / "b.key"
    other.write_bytes(Fernet.generate_key())
    with pytest.raises(SecretError, match="passt nicht zur Schlüsseldatei"):
        SecretBox(other).decrypt(stored)
    with pytest.raises(SecretError, match="kein verschlüsselter Wert"):
        first.decrypt("klartext")
    broken = tmp_path / "kaputt.key"
    broken.write_bytes(b"kein Schluessel")
    with pytest.raises(SecretError, match="nicht lesbar"):
        SecretBox(broken).check()
    with pytest.raises(SecretError, match="Schlüsseldatei fehlt"):
        SecretBox(tmp_path / "fehlt.key").check()


def test_existing_key_file_is_never_replaced(tmp_path: Path) -> None:
    path = tmp_path / "secret.key"
    assert create_key_file(path)
    before = path.read_bytes()
    assert not create_key_file(path)
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]  # keine Reste der temporären Datei


def test_password_limits_and_broken_hashes() -> None:
    with pytest.raises(PasswordPolicyError, match="zu lang"):
        validate_password("x" * (MAX_PASSWORD_LENGTH + 1))
    stored = hash_password("ein-langes-testpasswort")
    assert verify_password("ein-langes-testpasswort", stored)
    assert not verify_password("x" * (MAX_PASSWORD_LENGTH + 1), stored)
    assert not verify_password("ein-langes-testpasswort", "bcrypt" + stored[6:])
    assert not verify_password("ein-langes-testpasswort", "scrypt$kaputt")
    assert not verify_password("ein-langes-testpasswort", stored[:-4] + "!!!!")


def test_login_throttle_counts_releases_and_forgets() -> None:
    now = [0.0]
    throttle = LoginThrottle(max_failures=2, window_seconds=60, clock=lambda: now[0])
    assert throttle.try_acquire("ip|anna")
    throttle.release("ip|anna")  # erfolgreiche Anmeldung zählt nicht
    throttle.record_failure("ip|anna")
    assert throttle.try_acquire("ip|anna")
    assert not throttle.try_acquire("ip|anna")
    assert throttle.is_blocked("ip|anna")
    assert not throttle.is_blocked("ip|bernd")
    now[0] = 61.0  # nach dem Fenster wieder frei
    assert not throttle.is_blocked("ip|anna")
    throttle.record_failure("ip|anna")
    throttle.reset("ip|anna")
    assert not throttle.is_blocked("ip|anna")
