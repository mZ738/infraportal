"""„Jetzt prüfen“ startet die Prüfung im Hintergrund.

Bis 3.71.0 wartete die Anfrage auf den ganzen Lauf; bei vielen Gruppen dauerte das Minuten, ein
Proxy brach ab, und die Prüfung lief ohne Rückmeldung weiter.
"""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from infraportal.integrations.ldap.directory import AdGroup

from ..conftest import background_done
from .test_ad_waechter import FakeDirectory, as_admin, client, fake, settings  # noqa: F401


def test_start_returns_at_once_and_a_second_start_is_busy(
    client: TestClient,  # noqa: F811
    fake: FakeDirectory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = as_admin(client)
    release = threading.Event()
    real = FakeDirectory.find_group

    def held(self: FakeDirectory, name: str, domain: str) -> AdGroup | None:
        release.wait(10)
        return real(self, name, domain)

    monkeypatch.setattr(FakeDirectory, "find_group", held)
    try:
        started_at = time.monotonic()
        first = client.post("/adwatch/pruefen", data={"csrf_token": token}, follow_redirects=False)
        assert time.monotonic() - started_at < 5
        assert first.headers["location"] == "/adwatch/?msg=started"
        running = client.get(first.headers["location"]).text
        assert "Die Prüfung läuft im Hintergrund." in running
        assert "Gerade läuft eine Prüfung." in running
        assert '<button type="submit" class="button" disabled>Jetzt prüfen</button>' in running
        assert "Noch keine Prüfung." in running
        second = client.post("/adwatch/pruefen", data={"csrf_token": token}, follow_redirects=False)
        assert second.headers["location"] == "/adwatch/?msg=busy"
        assert "Eine Prüfung läuft bereits." in client.get(second.headers["location"]).text
    finally:
        release.set()
    background_done(client, "adwatch")
    page = client.get("/adwatch/").text
    assert "Gerade läuft eine Prüfung." not in page
    assert "Letzte Prüfung:" in page
    assert "2 Gruppen geprüft" in page
