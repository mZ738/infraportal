"""Software-Scanner über SMB: abgerissene Sitzung, Anmeldepause, Frist.

``smbclient`` ist eine Attrappe; es gibt keine Verbindung ins Netz.
"""

from __future__ import annotations

import io
import sys
import time
import types
from collections.abc import Iterator
from typing import Any

import pytest

from infraportal.software.config import SoftwareSettings
from infraportal.software.scanner import LOGIN_PAUSE_SECONDS, SmbSource, SourceError

from ..kern.test_smb_frist import FakeConnection

FOLDER = "\\\\fileserver\\software\\putty"
SETTINGS = SoftwareSettings(username="DOM\\leser", password="nur-ein-testpasswort-1")


class ConnectionClosedError(Exception):
    """Wie ``SMBConnectionClosed``: kein ``OSError``."""


class FakeSmb(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("smbclient")
        self.registers = 0
        self.resets = 0
        self.refuse = False
        self.broken = False
        self.hang = False
        self.connection = FakeConnection()

    def register_session(self, server: str, **kwargs: Any) -> None:
        self.registers += 1
        if self.refuse:
            raise PermissionError("Anmeldung abgelehnt")
        self.connection = FakeConnection()
        kwargs["connection_cache"][f"{server.lower()}:445"] = self.connection

    def scandir(self, path: str, **kwargs: Any) -> Iterator[Any]:
        if self.broken:
            self.broken = False
            raise ConnectionClosedError("SMB socket was closed")
        return iter([])

    def open_file(self, path: str, **kwargs: Any) -> Any:
        connection = self.connection
        hang = self.hang

        class Handle(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                if hang:
                    connection.wait_for_answer()
                return super().read(size)

        return Handle(b"inhalt")

    def reset_connection_cache(self, **kwargs: Any) -> None:
        self.resets += 1
        kwargs["connection_cache"].clear()


@pytest.fixture
def smb(monkeypatch: pytest.MonkeyPatch) -> FakeSmb:
    fake = FakeSmb()
    monkeypatch.setitem(sys.modules, "smbclient", fake)
    return fake


def test_a_broken_session_is_dropped_and_renewed(smb: FakeSmb) -> None:
    source = SmbSource(SETTINGS)
    smb.broken = True
    with pytest.raises(SourceError, match="ConnectionClosedError"):
        source.entries(FOLDER)
    assert smb.resets == 1
    # Bis 3.70.1 blieb die Sitzung registriert; jeder weitere Ordner scheiterte im selben Lauf.
    assert source.entries(FOLDER) == []
    assert smb.registers == 2


def test_a_missing_folder_keeps_the_session(smb: FakeSmb) -> None:
    source = SmbSource(SETTINGS)
    source.entries(FOLDER)

    def missing(path: str, **kwargs: Any) -> Iterator[Any]:
        raise OSError(2, "STATUS_OBJECT_NAME_NOT_FOUND")

    smb.scandir = missing  # type: ignore[method-assign]
    with pytest.raises(SourceError):
        source.entries(FOLDER)
    assert smb.resets == 0
    assert smb.registers == 1


def test_a_failed_login_pauses_further_logins(
    smb: FakeSmb, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    source = SmbSource(SETTINGS)
    smb.refuse = True
    with pytest.raises(SourceError, match="fehlgeschlagen"):
        source.entries(FOLDER)
    # Zweites Produkt im selben Lauf: keine zweite Fehlanmeldung.
    with pytest.raises(SourceError, match="neuer Versuch in"):
        source.entries(FOLDER + "2")
    assert smb.registers == 1
    smb.refuse = False
    now[0] += LOGIN_PAUSE_SECONDS + 1
    assert source.entries(FOLDER) == []
    assert smb.registers == 2


def test_a_hanging_read_ends_with_a_source_error(smb: FakeSmb) -> None:
    source = SmbSource(SETTINGS)
    source._deadline = 0.3
    smb.hang = True
    started = time.monotonic()
    with pytest.raises(SourceError, match="Zeitüberschreitung"):  # noqa: SIM117
        with source.open(FOLDER, "putty.msi") as handle:
            handle.read(1024)
    assert time.monotonic() - started < 3
    assert smb.connection.logoff is False
