"""AD-Gruppen-Wächter: „deaktiviert“ und „lange nicht angemeldet“ bei beobachteten Gruppen."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from infraportal.adwatch.accounts import SYNC_DAYS, account_state
from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.integrations.ldap.directory import AdUser
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository

from ..conftest import login
from .test_ad_waechter import ADMINS, ANNA, BERND, CARL, OTHER, FakeDirectory, make_sync
from .test_ad_waechter import checked as run_check
from .test_ad_waechter import client as client
from .test_ad_waechter import settings as settings

TODAY = date(2026, 3, 31)


@pytest.fixture
def fake() -> FakeDirectory:
    today = utc_now().date()
    return FakeDirectory(
        {
            ("firma.test", "gruppe-admins"): [
                replace(ANNA, disabled=False, last_logon=today - timedelta(days=3)),
                replace(BERND, disabled=True, last_logon=today - timedelta(days=300)),
                CARL,
            ],
            ("firma.test", "gruppe-backup"): [],
        }
    )


def test_idle_only_after_the_limit_and_the_replication_delay() -> None:
    limit = TODAY - timedelta(days=90 + SYNC_DAYS)
    assert account_state(AdUser("a", "", last_logon=limit), 90, TODAY).idle is False
    past = AdUser("a", "", last_logon=limit - timedelta(days=1))
    assert account_state(past, 90, TODAY).idle is True


def test_what_the_ad_does_not_say_is_unknown_never_active() -> None:
    nothing = account_state(AdUser("a", ""), 90, TODAY)
    assert (nothing.disabled, nothing.idle) == (None, None)
    assert nothing.matches("unbekannt")
    assert not nothing.matches("deaktiviert")
    assert not nothing.matches("inaktiv")
    half = account_state(AdUser("a", "", disabled=False), 90, TODAY)
    assert half.matches("unbekannt")


def members(page: str) -> str:
    return page.split('class="aw-members"')[1].split("</ul>")[0]


def test_page_marks_and_filters_members(client: TestClient) -> None:
    run_check(client)
    page = client.get("/adwatch/gruppen/1").text
    anna, bernd, carl = members(page).split("</li>")[:3]
    assert "pill" not in anna
    assert "unbekannt" not in anna
    assert ">deaktiviert<" in bernd
    assert ">über 90 Tage nicht angemeldet<" in bernd
    assert "Kontostand unbekannt" in carl
    assert "Anmeldung unbekannt" in carl
    assert "bis zu 14 Tage verspätet" in page
    for choice, sam in (("deaktiviert", "bernd"), ("inaktiv", "bernd"), ("unbekannt", "carl")):
        filtered = client.get(f"/adwatch/gruppen/1?konto={choice}").text
        assert members(filtered).count("<li>") == 1
        assert f">{sam}<" in members(filtered)
        assert "Mitglieder (3)" in filtered
    assert members(client.get("/adwatch/gruppen/1?konto=quatsch").text).count("<li>") == 3


def test_viewers_see_no_member_and_no_state(client: TestClient, settings: Settings) -> None:
    run_check(client)
    users = Repository(Database(settings.database_path))
    users.create_user("nutzt", OTHER, ROLE_USER, apps=["adwatch"])
    users.create_user("liest", OTHER, ROLE_VIEWER, apps=["adwatch"])
    client.cookies.clear()
    assert login(client, "nutzt", OTHER).status_code == 303
    assert ">deaktiviert<" in client.get("/adwatch/gruppen/1").text
    client.cookies.clear()
    assert login(client, "liest", OTHER).status_code == 303
    answer = client.get("/adwatch/gruppen/1?konto=deaktiviert")
    assert answer.status_code == 403
    assert "bernd" not in answer.text


def test_state_is_the_latest_and_never_a_change(settings: Settings, fake: FakeDirectory) -> None:
    sync, repository, database = make_sync(settings, fake)
    sync.run()
    group = next(g for g in repository.groups() if g.name.lower() == ADMINS[1].lower())
    before = repository.changes(utc_now() - timedelta(days=1), group.id)
    fake.members_of["firma.test", "gruppe-admins"] = [replace(ANNA, disabled=True), CARL, BERND]
    sync.run()
    anna = next(u for u in repository.members(group.id) if u.sam == "anna")
    assert (anna.disabled, anna.last_logon) == (True, None)
    assert repository.changes(utc_now() - timedelta(days=1), group.id) == before
    # Nicht erreichbar: der letzte Stand bleibt.
    fake.fail.add("gruppe-admins")
    sync.run()
    assert next(u for u in repository.members(group.id) if u.sam == "anna").disabled is True
    # Wer die Gruppe verlässt, nimmt seinen Stand mit.
    fake.fail.clear()
    fake.members_of["firma.test", "gruppe-admins"] = [BERND]
    sync.run()
    with database.connect() as conn:
        rows = conn.execute("SELECT sam FROM adwatch_accounts").fetchall()
    assert [row["sam"] for row in rows] == ["bernd"]
