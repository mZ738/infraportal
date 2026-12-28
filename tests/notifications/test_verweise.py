"""Seit 3.64.0: ``#``-Verweise in Nachrichten als Name mit Link (notifications/refs.py)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.notifications import digest as digest_module
from infraportal.notifications.refs import resolver
from infraportal.notifications.store import UserReceiver
from infraportal.notifications.weekly import Digest, Line, Section
from infraportal.repository import ROLE_ADMIN, ROLE_USER, Repository

from ..conftest import TEST_PASSWORD, base_env

BASE = "https://portal.example.test"
STAMP = "2026-12-15T08:00:00Z"


@pytest.fixture
def world(tmp_path: Path) -> tuple[Settings, Database, dict[str, int]]:
    settings = load_settings({**base_env(tmp_path), "BASE_URL": BASE})
    database = Database(settings.database_path)
    database.migrate()
    repository = Repository(database)
    ids = {
        "chef": repository.create_user("chef", TEST_PASSWORD, ROLE_ADMIN).id,
        "anna": repository.create_user("anna", TEST_PASSWORD, ROLE_USER).id,
        "bert": repository.create_user("bert", TEST_PASSWORD, ROLE_USER).id,
        "ohne": repository.create_user("ohne", TEST_PASSWORD, ROLE_USER).id,
    }
    with database.transaction() as conn:
        conn.execute("DELETE FROM user_app_roles")
        for name in ("anna", "bert"):
            conn.execute(
                "INSERT INTO user_app_roles (user_id, app, role) VALUES (?, 'licenses', 'viewer')",
                (ids[name],),
            )
        # bert ist auf das Sachgebiet Netz eingeschränkt; der Pool gehört dem Betrieb.
        conn.execute("INSERT INTO user_teams (user_id, team) VALUES (?, 'Netz')", (ids["bert"],))
        conn.execute("INSERT INTO team_restrictions (team, set_at) VALUES ('Netz', ?)", (STAMP,))
        conn.execute(
            "INSERT INTO license_pools (id, name, team, created_at, updated_at)"
            " VALUES (7, 'Office-Lizenzen', 'Betrieb', ?, ?)",
            (STAMP, STAMP),
        )
    return settings, database, ids


def receiver(user_id: int, kind: str = "webhook") -> UserReceiver:
    return UserReceiver(
        id=1,
        name="Mein Ziel",
        kind=kind,
        address="anna@firma.example" if kind == "email" else "",
        has_secret=kind != "email",
        has_token=False,
        min_severity="warning",
        watchdog=False,
        enabled=True,
        updated_at=datetime(2026, 12, 15, tzinfo=UTC),
        user_id=user_id,
    )


def message() -> Digest:
    return Digest(
        title="Quittiert: Lizenz läuft ab, siehe #licenses/pools/7",
        intro="anna hat den Alarm quittiert. Grund: wird mit #licenses/pools/7 verlängert.",
        sections=(Section("lizenzen", "Alarm", (Line("Pool #licenses/pools/7 läuft ab"),)),),
        base_url=BASE,
        kind="portal.alert.acked",
        period="day",
    )


def test_the_owner_reads_the_name_with_a_link(world) -> None:  # type: ignore[no-untyped-def]
    settings, _database, ids = world
    rich = resolver(settings)(receiver(ids["anna"]), message())
    link = f"{BASE}/licenses/pools/7"
    assert rich.title == "Quittiert: Lizenz läuft ab, siehe Office-Lizenzen"
    assert rich.sections[0].lines[0].text == "Pool Office-Lizenzen läuft ab"
    assert f'wird mit <a href="{link}">Office-Lizenzen</a> verlängert.' in rich.html()
    assert "#licenses" not in rich.html()
    assert f"- Lizenzpool: Office-Lizenzen <{link}>" in rich.text()
    card = json.dumps(rich.teams(), ensure_ascii=False)
    assert f"[Office-Lizenzen]({link})" in card
    assert [(r.token, r.label, r.name, r.link) for r in rich.refs] == [
        ("#licenses/pools/7", "Lizenzpool", "Office-Lizenzen", link)
    ]


@pytest.mark.parametrize("name", ["ohne", "bert"])
def test_what_the_owner_may_not_see_stays_as_written(world, name: str) -> None:  # type: ignore[no-untyped-def]
    """Ohne Zugriff auf die Anwendung und mit fremdem Sachgebiet: kein Name, kein Link."""
    settings, _database, ids = world
    plain = resolver(settings)(receiver(ids[name]), message())
    assert plain == message()
    assert "Office-Lizenzen" not in plain.html() + plain.text()


def test_an_admin_reads_everything_and_a_shared_target_nothing(world) -> None:  # type: ignore[no-untyped-def]
    settings, _database, ids = world
    assert resolver(settings)(receiver(ids["chef"]), message()).refs
    shared = receiver(0)
    assert resolver(settings)(shared, message()) == message()


def test_unknown_numbers_and_plain_text_change_nothing(world) -> None:  # type: ignore[no-untyped-def]
    settings, _database, ids = world
    resolve = resolver(settings)
    missing = Digest("Titel #licenses/pools/99", "Text", (), base_url=BASE)
    assert resolve(receiver(ids["anna"]), missing) == missing
    simple = Digest("Titel", "Text ohne Verweis", (), base_url=BASE)
    assert resolve(receiver(ids["anna"]), simple) is simple


def test_a_webhook_keeps_the_text_and_gets_the_links(  # type: ignore[no-untyped-def]
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _database, ids = world
    sent: list[dict[str, object]] = []
    monkeypatch.setattr(digest_module, "post_json", lambda url, body, token="": sent.append(body))
    send = digest_module.send_digest(settings)
    send(
        receiver(ids["anna"]),
        lambda _receiver: ("https://hook.example/x", ""),
        message(),
        "k",
        "anna",
    )
    body = sent[0]
    assert body["title"] == message().title
    assert "#licenses/pools/7" in str(body["text"])
    assert body["links"] == [
        {
            "text": "Lizenzpool: Office-Lizenzen",
            "link": f"{BASE}/licenses/pools/7",
            "ref": "#licenses/pools/7",
        }
    ]
    # Ohne Recht: dieselbe Nachricht ohne das Feld.
    sent.clear()
    send(
        receiver(ids["ohne"]),
        lambda _receiver: ("https://hook.example/x", ""),
        message(),
        "k",
        "ohne",
    )
    assert "links" not in sent[0]
