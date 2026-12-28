"""Seit 3.57.0: Grund einer Quittierung nachträglich ändern, ``#``-Verweise darin.

Der Alertmanager ändert eine Stummschaltung an Ort und Stelle, wenn sie mit derselben Kennung,
denselben Matchern und demselben Beginn zurückkommt; deshalb geht sie unverändert zurück, nur
mit neuem Kommentar.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from infraportal.monitoring.alertmanager import (
    ActiveAcks,
    AlertmanagerClient,
    BundleError,
    Silence,
)
from infraportal.repository import ROLE_USER, ROLE_VIEWER

from .test_monitoring import (  # noqa: F401 - Fixtures
    _alerts_with_one_acknowledged,
    _user,
    bundle_portal,
)


def _silence(comment: str, state: str = "active") -> Silence:
    now = datetime.now(UTC)
    return Silence(
        "s1",
        (("alertname", "LaufwerkVoll", False), ("server", "srv01.example.test", False)),
        now,
        now + timedelta(hours=2),
        "schreibt",
        comment,
        state,
    )


def test_label_names_alert_and_server() -> None:
    assert _silence("x").label == "LaufwerkVoll · srv01.example.test"
    other = Silence("s2", (("job", "x", True),), None, None, "", "", "active")
    assert other.label == "job=~x"


def test_update_keeps_the_silence_and_changes_only_the_comment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, object]] = []
    stored = {
        "id": "s1",
        "matchers": [{"name": "server", "value": "srv01", "isRegex": False, "isEqual": True}],
        "startsAt": "2026-12-10T10:00:00.123456789Z",
        "endsAt": "2026-12-11T10:00:00.123456789Z",
        "createdBy": "schreibt",
        "comment": "alt",
        "status": {"state": "active"},
    }

    def fake(self, method: str, path: str, body: object | None = None) -> object:
        calls.append((method, path, body))
        return stored if method == "GET" else {"silenceID": "s1"}

    monkeypatch.setattr(AlertmanagerClient, "_call", fake)
    client = AlertmanagerClient("http://127.0.0.1:9")
    assert client.update_comment("s1", "Hängt an #tasks/12") == "s1"
    assert calls[0][:2] == ("GET", "/api/v2/silence/s1")
    method, path, body = calls[1]
    assert (method, path) == ("POST", "/api/v2/silences")
    assert body == {
        "id": "s1",
        "matchers": stored["matchers"],
        "startsAt": stored["startsAt"],
        "endsAt": stored["endsAt"],
        "createdBy": "schreibt",
        "comment": "Hängt an #tasks/12",
    }
    stored["status"] = {"state": "expired"}
    with pytest.raises(BundleError):
        client.update_comment("s1", "neu")
    with pytest.raises(BundleError):
        client.update_comment("../x", "neu")


def test_active_acks_keep_only_active_ones_with_a_reference_and_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[int] = []

    def silences(self) -> list[Silence]:
        asked.append(1)
        return [
            _silence("Siehe #tasks/3"),
            _silence("ohne Verweis"),
            _silence("Siehe #tasks/4", state="expired"),
        ]

    monkeypatch.setattr(AlertmanagerClient, "silences", silences)
    acks = ActiveAcks(AlertmanagerClient("http://127.0.0.1:9"))
    assert acks() == [("Siehe #tasks/3", "LaufwerkVoll · srv01.example.test")]
    assert acks() == acks()
    assert len(asked) == 1

    def broken(self) -> list[Silence]:
        raise BundleError("weg")

    monkeypatch.setattr(AlertmanagerClient, "silences", broken)
    assert ActiveAcks(AlertmanagerClient("http://127.0.0.1:9"))() == []


def test_writers_change_the_reason_from_the_acknowledged_page(
    bundle_portal,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, settings = bundle_portal
    _alerts_with_one_acknowledged(monkeypatch)
    changed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        AlertmanagerClient,
        "update_comment",
        lambda self, sid, comment: changed.append((sid, comment)) or sid,
    )
    token = _user(client, settings, "schreibt", ROLE_USER)
    page = client.get("/monitoring/acknowledged").text
    assert "Grund ändern" in page
    assert 'action="/monitoring/silences/s1/comment"' in page
    answer = client.post(
        "/monitoring/silences/s1/comment",
        data={"csrf_token": token, "comment": "  Hängt an   #tasks/12 ", "back": "acknowledged"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/monitoring/acknowledged?msg=comment_changed"
    assert changed == [("s1", "Hängt an #tasks/12")]
    empty = client.post(
        "/monitoring/silences/s1/comment",
        data={"csrf_token": token, "comment": " ", "back": "silences"},
        follow_redirects=False,
    )
    assert empty.headers["location"] == "/monitoring/silences?msg=comment_bad"
    too_long = client.post(
        "/monitoring/silences/s1/comment",
        data={"csrf_token": token, "comment": "x" * 301, "back": "acknowledged"},
        follow_redirects=False,
    )
    assert too_long.headers["location"] == "/monitoring/acknowledged?msg=comment_bad"
    assert len(changed) == 1


def test_failure_returns_with_a_message(bundle_portal, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, settings = bundle_portal
    _alerts_with_one_acknowledged(monkeypatch)

    def fails(self, sid: str, comment: str) -> str:
        raise BundleError("weg")

    monkeypatch.setattr(AlertmanagerClient, "update_comment", fails)
    token = _user(client, settings, "schreibt", ROLE_USER)
    answer = client.post(
        "/monitoring/silences/s1/comment",
        data={"csrf_token": token, "comment": "neu", "back": "x"},
        follow_redirects=False,
    )
    assert answer.headers["location"] == "/monitoring/silences?msg=comment_failed"


def test_read_only_users_see_no_edit(bundle_portal, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, settings = bundle_portal
    _alerts_with_one_acknowledged(monkeypatch)
    reader = _user(client, settings, "liest", ROLE_VIEWER)
    assert "Grund ändern" not in client.get("/monitoring/acknowledged").text
    denied = client.post(
        "/monitoring/silences/s1/comment",
        data={"csrf_token": reader, "comment": "neu"},
        follow_redirects=False,
    )
    assert denied.status_code == 403
