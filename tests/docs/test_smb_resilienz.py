"""Dokumentation über SMB: Sperre je Server und Frist.

``smbclient`` ist eine Attrappe; es gibt keine Verbindung ins Netz.
"""

from __future__ import annotations

import sys
import threading
import time
import types
from collections.abc import Iterator
from typing import Any

import pytest

from infraportal.docs.files import SmbFiles

from ..kern.test_smb_frist import FakeConnection


class _Stat:
    st_mode = 0o100644
    st_size = 3
    st_mtime = 0.0


class HangingSmb(types.ModuleType):
    """``register_session`` legt eine Verbindung in den Zwischenspeicher; ``slow`` antwortet
    erst, wenn das Tor offen ist, und ``stat`` auf ``hang`` wartet wie die Bibliothek."""

    def __init__(self) -> None:
        super().__init__("smbclient")
        self.gate = threading.Event()
        self.slow_entered = threading.Event()
        self.connections: dict[str, FakeConnection] = {}

    def register_session(self, server: str, **kwargs: Any) -> None:
        connection = FakeConnection()
        self.connections[server] = connection
        kwargs["connection_cache"][f"{server.lower()}:445"] = connection
        if server == "slow":
            self.slow_entered.set()
            self.gate.wait(10)

    def stat(self, path: str, **kwargs: Any) -> _Stat:
        if path.startswith("\\\\hang\\"):
            self.connections["hang"].wait_for_answer()
        return _Stat()

    def reset_connection_cache(self, **kwargs: Any) -> None:
        kwargs["connection_cache"].clear()


@pytest.fixture
def smb(monkeypatch: pytest.MonkeyPatch) -> Iterator[HangingSmb]:
    fake = HangingSmb()
    monkeypatch.setitem(sys.modules, "smbclient", fake)
    yield fake
    fake.gate.set()


def test_a_slow_login_does_not_block_other_servers(smb: HangingSmb) -> None:
    files = SmbFiles("DOM\\doku", "nur-ein-testpasswort-1")
    slow = threading.Thread(target=files.exists, args=("\\\\slow\\doku\\a.md",), daemon=True)
    slow.start()
    assert smb.slow_entered.wait(5)

    done = threading.Event()

    def other() -> None:
        assert files.exists("\\\\fast\\doku\\a.md")
        done.set()

    threading.Thread(target=other, daemon=True).start()
    # Bis 3.70.1 wartete der zweite Server, bis die Anmeldung am ersten fertig war.
    assert done.wait(3), "Anmeldung an einem langsamen Server hält andere Server auf"
    smb.gate.set()
    slow.join(5)


def test_a_hanging_server_ends_with_a_timeout(smb: HangingSmb) -> None:
    files = SmbFiles("DOM\\doku", "nur-ein-testpasswort-1")
    files._deadline = 0.3
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="Zeitüberschreitung"):
        files.info("\\\\hang\\doku\\a.md")
    assert time.monotonic() - started < 3
    assert smb.connections["hang"].logoff is False
    # Danach wird neu angemeldet, nicht die tote Verbindung weiter benutzt.
    assert files._registered == set()
