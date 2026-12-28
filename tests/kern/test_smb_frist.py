"""Frist für SMB-Vorgänge.

smbprotocol wartet nach dem Verbindungsaufbau ohne Grenze auf Antworten. ``smb_client.Deadline``
schließt die Verbindungen, wenn ein Block zu lange nicht vorankommt. Die Verbindung hier ist
eine Attrappe: ``disconnect`` weckt den wartenden Aufruf wie der Empfangs-Thread der Bibliothek.
"""

from __future__ import annotations

import threading
import time

import pytest

from infraportal.integrations.smb import client as smb_client
from infraportal.integrations.smb import errors as smb_errors


class FakeConnection:
    def __init__(self) -> None:
        self.closed = threading.Event()
        self.logoff: bool | None = None

    def disconnect(self, close: bool = True) -> None:
        self.logoff = close
        self.closed.set()

    def wait_for_answer(self, seconds: float = 5.0) -> None:
        """Wie ``Connection.receive`` ohne Frist: wartet, bis die Verbindung geschlossen wird."""
        if self.closed.wait(seconds):
            raise ConnectionAbortedError("SMB socket was closed")


def test_a_hanging_call_ends_with_a_timeout() -> None:
    connection = FakeConnection()
    cache = {"server:445": connection}
    started = time.monotonic()
    with pytest.raises(smb_errors.DeadlineExceeded) as error, smb_client.Deadline(0.2, cache):
        connection.wait_for_answer()
    assert time.monotonic() - started < 3
    assert cache == {}
    # Ohne Abmeldung: Die wartet in der Bibliothek selbst ohne Frist.
    assert connection.logoff is False
    assert smb_errors.reason(error.value) == "Zeitüberschreitung nach 0.2 s"


def test_progress_keeps_a_long_transfer_alive() -> None:
    connection = FakeConnection()
    cache = {"server:445": connection}
    with smb_client.Deadline(0.3, cache) as deadline:
        for _ in range(8):
            time.sleep(0.1)
            deadline.progress()
    assert not connection.closed.is_set()
    assert cache == {"server:445": connection}


def test_a_finished_block_stops_the_watch() -> None:
    connection = FakeConnection()
    cache = {"server:445": connection}
    with smb_client.Deadline(0.2, cache):
        pass
    time.sleep(0.4)
    assert not connection.closed.is_set()


def test_watched_reports_reads_and_writes() -> None:
    class Handle:
        def __init__(self) -> None:
            self.closed = False
            self.data = b""

        def read(self, size: int = -1) -> bytes:
            return b"x"

        def write(self, data: bytes) -> int:
            self.data += data
            return len(data)

        def tell(self) -> int:
            return len(self.data)

        def close(self) -> None:
            self.closed = True

    calls: list[str] = []

    class Recorder(smb_client.Deadline):
        def progress(self) -> None:
            calls.append("progress")

    handle = Handle()
    with smb_client.Watched(handle, Recorder(1, {})) as watched:
        assert watched.read(1) == b"x"
        assert watched.write(b"ab") == 2
        assert watched.tell() == 2
    assert calls == ["progress", "progress"]
    assert handle.closed


def test_deadline_seconds_grow_with_the_connection_timeout() -> None:
    assert smb_client.deadline_seconds(5) == 60
    assert smb_client.deadline_seconds(30) == 120
