"""Ablage der Aufträge: Dateiname, CSV-Format, lokal und per SMB (mit Attrappe von smbclient)."""

from __future__ import annotations

import sys
import types
from datetime import datetime
from pathlib import Path

import pytest

from infraportal.adperm.config import load_ad_settings
from infraportal.adperm.sink import CsvSink, SinkError, csv_target, is_unc, render_csv
from infraportal.env import ConfigError
from infraportal.integrations.ldap.settings import AdSettings

ROW = {
    "UserName": "ebeispiel",
    "Mandant": "Mandant A",
    "Mandant-Nr": "11",
    "ADGroup": "Gruppe-SAP-Lesen",
    "Action": "ADD",
    "StartUser": "amuster",
}
UNC = "\\\\fileserver\\apps\\Auftraege\\ADD.csv"


def test_target_names() -> None:
    now = datetime(2026, 11, 8, 13, 5, 9)
    assert csv_target(UNC, now) == "\\\\fileserver\\apps\\Auftraege\\ADD_20261108_130509.csv"
    local = csv_target(str(Path("auftraege") / "REMOVE.csv"), now)
    assert local == str(Path("auftraege") / "REMOVE_20261108_130509.csv")
    assert is_unc(UNC)
    assert is_unc("//fileserver/apps/x.csv")
    assert not is_unc("C:/x.csv")


def test_render_has_the_agreed_format() -> None:
    first = render_csv([ROW], new_file=True)
    assert first.startswith(b"\xef\xbb\xbf")
    lines = first.split(b"\r\n")
    assert (
        lines[0] == b'\xef\xbb\xbf"UserName","Mandant","Mandant-Nr","ADGroup","Action","StartUser"'
    )
    assert lines[1] == b'"ebeispiel","Mandant A","11","Gruppe-SAP-Lesen","ADD","amuster"'
    assert render_csv([ROW], new_file=False) == lines[1] + b"\r\n"


def test_local_append_writes_header_once(tmp_path: Path) -> None:
    sink = CsvSink(AdSettings())
    target = str(tmp_path / "ADD_x.csv")
    sink.append(target, [ROW])
    sink.append(target, [ROW])
    data = (tmp_path / "ADD_x.csv").read_bytes()
    assert data.count(b"UserName") == 1
    assert data.count(b"ebeispiel") == 2
    assert data.count(b"\xef\xbb\xbf") == 1


def test_local_error_is_reported(tmp_path: Path) -> None:
    with pytest.raises(SinkError, match="ließ sich nicht schreiben"):
        CsvSink(AdSettings()).append(str(tmp_path / "fehlt" / "x.csv"), [ROW])


class FakeSmb:
    """Bildet die genutzten Funktionen von smbclient nach und hält die Aufrufe fest."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.sessions: list[dict] = []
        self.calls: list[dict] = []
        self.resets = 0
        self.fail: Exception | None = None
        self.fail_open: Exception | None = None
        module = types.ModuleType("smbclient")
        module.register_session = self.register_session
        module.open_file = self.open_file
        module.reset_connection_cache = self.reset
        module.path = types.SimpleNamespace(exists=self.exists)
        self.module = module

    def register_session(self, server, **kwargs):
        if self.fail:
            raise self.fail
        self.sessions.append({"server": server, **kwargs})

    def exists(self, path, **kwargs):
        self.calls.append({"call": "exists", **kwargs})
        return path in self.files

    def open_file(self, path, mode, share_access=None, **kwargs):
        assert mode == "ab"
        if self.fail_open:
            raise self.fail_open
        self.calls.append({"call": "open_file", **kwargs})
        files = self.files

        class Handle:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def write(self, data):
                files[path] = files.get(path, b"") + data

        return Handle()

    def reset(self, connection_cache=None, **_kw):
        self.resets += 1


@pytest.fixture
def smb(monkeypatch: pytest.MonkeyPatch) -> FakeSmb:
    fake = FakeSmb()
    monkeypatch.setitem(sys.modules, "smbclient", fake.module)
    return fake


def test_smb_uses_ad_user_and_signing(smb: FakeSmb) -> None:
    settings = AdSettings(bind_user="svc@firma.example", bind_password="nur-im-test")
    sink = CsvSink(settings)
    target = csv_target(UNC, datetime(2026, 11, 8, 13, 5, 9))
    sink.append(target, [ROW])
    sink.append(target, [ROW])
    session = smb.sessions[0]
    assert session["server"] == "fileserver"
    assert session["username"] == "svc@firma.example"
    assert session["password"] == "nur-im-test"
    assert session["require_signing"] is True
    data = smb.files[target]
    assert data.startswith(b"\xef\xbb\xbf")
    assert data.count(b"UserName") == 1
    assert data.count(b"ebeispiel") == 2
    assert smb.resets == 2  # jede Ablage räumt ihre Verbindung wieder ab


def test_smb_credentials_on_every_call(smb: FakeSmb) -> None:
    # Ein DFS-Pfad leitet auf einen anderen Dateiserver weiter; ohne Anmeldedaten bei jedem
    # Aufruf meldete sich smbclient dort mit dem Konto des Dienstes an (STATUS_ACCESS_DENIED).
    sink = CsvSink(AdSettings(bind_user=r"FIRMA\svc", bind_password="nur-im-test"))
    sink.append(UNC, [ROW])
    assert [c["call"] for c in smb.calls] == ["exists", "open_file"]
    for call in smb.calls:
        assert call["username"] == r"FIRMA\svc"
        assert call["password"] == "nur-im-test"
        assert call["require_signing"] is True


def test_smb_error_without_details(smb: FakeSmb) -> None:
    smb.fail = RuntimeError("Anmeldung für svc@firma.example mit Passwort nur-im-test abgelehnt")
    sink = CsvSink(AdSettings(bind_user="svc@firma.example", bind_password="nur-im-test"))
    with pytest.raises(SinkError) as caught:
        sink.append(UNC, [ROW])
    assert "nur-im-test" not in str(caught.value)
    assert "RuntimeError" in str(caught.value)
    assert smb.resets == 1


def test_smb_error_names_ntstatus(smb: FakeSmb) -> None:
    from smbprotocol.exceptions import SMBOSError
    from smbprotocol.header import NtStatus

    smb.fail_open = SMBOSError(NtStatus.STATUS_ACCESS_DENIED, UNC)
    sink = CsvSink(AdSettings(bind_user="svc@firma.example", bind_password="nur-im-test"))
    with pytest.raises(SinkError) as caught:
        sink.append(UNC, [ROW])
    assert "SMBOSError, STATUS_ACCESS_DENIED" in str(caught.value)
    assert "svc@firma.example" not in str(caught.value)


def test_smb_needs_ad_user(smb: FakeSmb) -> None:
    with pytest.raises(SinkError, match="AD_BIND_USER"):
        CsvSink(AdSettings()).append(UNC, [ROW])


def test_unc_needs_upn_not_dn() -> None:
    env = {
        "AD_BIND_USER": "CN=svc,OU=Dienste,DC=firma,DC=example",
        "AD_BIND_PASSWORD": "x",
        "AD_CSV_PATH_ADD": UNC,
    }
    with pytest.raises(ConfigError, match="UPN"):
        load_ad_settings(env)
    assert load_ad_settings({**env, "AD_BIND_USER": "svc@firma.example"}).csv_add_path == UNC
