"""Hostschlüssel über SSH: Ein Server mit mehreren Schlüsseln zeigt immer den gemerkten."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import asyncssh
import pytest

from infraportal.db import Database
from infraportal.integrations.ssh import client as ssh_client
from infraportal.systems.config import InventorySettings
from infraportal.systems.inventory import InventoryService

HOST = "127.0.0.1"
KEY = ssh_client.generate_key()
ED25519 = asyncssh.generate_private_key("ssh-ed25519")
ECDSA = asyncssh.generate_private_key("ecdsa-sha2-nistp384")
RSA = asyncssh.generate_private_key("ssh-rsa", key_size=2048)
MLDSA = asyncssh.generate_private_key("ssh-mldsa44-ed25519")
KINDS = {"ed25519": ED25519, "ecdsa": ECDSA, "rsa": RSA, "mldsa": MLDSA}


class _Server(asyncssh.SSHServer):
    def begin_auth(self, username: str) -> bool:
        return False


async def _answer(process: asyncssh.SSHServerProcess) -> None:
    await process.stdin.read()
    process.stdout.write("fertig\n")
    process.exit(0)


@contextmanager
def ssh_server(*keys: asyncssh.SSHKey) -> Iterator[int]:
    """SSH-Server mit diesen Hostschlüsseln auf einem freien Port."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def start() -> asyncssh.SSHAcceptor:
        return await asyncssh.create_server(
            _Server, HOST, 0, server_host_keys=list(keys), process_factory=_answer
        )

    async def stop(server: asyncssh.SSHAcceptor) -> None:
        server.close()
        await server.wait_closed()

    server = asyncio.run_coroutine_threadsafe(start(), loop).result(20)
    try:
        yield server.get_port()
    finally:
        asyncio.run_coroutine_threadsafe(stop(server), loop).result(20)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(20)
        loop.close()


@pytest.fixture
def service(tmp_path: Path) -> InventoryService:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return InventoryService(database, InventorySettings(enabled=True, ssh_key=KEY))


def line(key: asyncssh.SSHKey) -> str:
    return key.export_public_key().decode("ascii").strip()


def run(service: InventoryService, port: int) -> str:
    return ssh_client.ssh_run(
        HOST,
        username="inventar",
        stored_key=KEY,
        port=port,
        timeout=20,
        host_keys=service,
        script="true\n",
        end_marker="fertig",
    )


@pytest.mark.parametrize("kind", KINDS)
def test_a_server_with_several_keys_shows_the_stored_one(
    service: InventoryService, kind: str
) -> None:
    with ssh_server(*KINDS.values()) as port:
        assert service.check_host_key(HOST, port, line(KINDS[kind])) == ""
        assert run(service, port) == "fertig\n"
        assert service.known_host_key(HOST, port) == line(KINDS[kind])


def test_first_contact_stores_the_key_and_the_next_run_trusts_it(
    service: InventoryService,
) -> None:
    with ssh_server(*KINDS.values()) as port:
        assert service.known_host_key(HOST, port) == ""
        run(service, port)
        stored = service.known_host_key(HOST, port)
        assert stored in {line(key) for key in KINDS.values()}
        run(service, port)
        assert service.known_host_key(HOST, port) == stored


@pytest.mark.parametrize(
    "shown", [ECDSA, asyncssh.generate_private_key("ssh-ed25519")], ids=["andere Art", "gleiche"]
)
def test_another_key_is_still_refused(service: InventoryService, shown: asyncssh.SSHKey) -> None:
    with ssh_server(shown) as port:
        assert service.check_host_key(HOST, port, line(ED25519)) == ""
        with pytest.raises(ssh_client.SshQueryError, match="anderen Hostschlüssel") as caught:
            run(service, port)
    assert caught.value.reason == "hostkey"


def test_an_unreadable_stored_key_leaves_the_order_to_the_library() -> None:
    assert ssh_client.host_key_order("") == "default"
    assert ssh_client.host_key_order("ssh-ed25519 AAAA eins") == "default"
    assert ssh_client.host_key_order(line(ED25519)) == "^ssh-ed25519"
