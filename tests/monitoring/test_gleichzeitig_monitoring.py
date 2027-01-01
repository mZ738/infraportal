"""Gleichzeitiges Bearbeiten in der Anwendung Monitoring."""

from __future__ import annotations

from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.monitoring.alertmanager import AlertmanagerClient, BundleError
from infraportal.monitoring.plans import PlanRepository
from infraportal.monitoring.probes import ProbeRepository
from infraportal.monitoring.receivers import KIND_WEBHOOK
from infraportal.monitoring.runbooks import RunbookRepository
from infraportal.repository import ROLE_USER, Repository

from ..conftest import csrf_from, login
from ..formulare import conflicting_saves, page_form
from .test_erreichbarkeit import _system
from .test_erreichbarkeit import portal as portal
from .test_push_pruefungen import AUTH, api_client, payload  # noqa: F401
from .test_sachgebiet_stummschaltungen import OTHER
from .test_sachgebiet_stummschaltungen import _system as _team_system

SERVER = "web01.example.test"


def test_plan_form_refuses_and_takes_over(portal) -> None:
    client, _settings, database, _system_id = portal
    assert login(client).status_code == 303
    form = page_form(client.get("/monitoring/silences").text, "duration")
    form |= {"server": SERVER, "weekdays": "0", "comment": "Updates"}
    add = client.post("/monitoring/silences/plans", data=form, follow_redirects=False)
    assert add.status_code == 303
    plans = PlanRepository(database)
    number = plans.list()[0].id
    page = conflicting_saves(
        client,
        f"/monitoring/silences?plan={number}",
        ("weekdays", "2"),
        ("duration", "3:00"),
        post=f"/monitoring/silences/plans/{number}",
    )
    assert '<a href="#plan-weekdays">Wochentage</a>: <span class="stored-value">Mi</span>' in page
    assert [(p.weekdays, p.minutes) for p in plans.list()] == [((2,), 120)]
    again = page_form(page, "duration")
    assert (again["weekdays"], again["duration"]) == ("2", "3:00")
    saved = client.post(f"/monitoring/silences/plans/{number}", data=again, follow_redirects=False)
    assert saved.status_code == 303
    assert [(p.weekdays, p.minutes) for p in plans.list()] == [((2,), 180)]


def test_refused_plan_leaves_the_silences_alone(portal, monkeypatch: pytest.MonkeyPatch) -> None:
    client, settings, database, _system_id = portal
    assert login(client).status_code == 303
    form = page_form(client.get("/monitoring/silences").text, "duration")
    form |= {"server": SERVER, "weekdays": "0", "comment": "Updates"}
    client.post("/monitoring/silences/plans", data=form)
    plan = PlanRepository(database).list()[0]
    day, start, _skipped = plan.upcoming(settings.display_timezone)[0]
    PlanRepository(database).record(plan.id, day, "s1", start, plan.target.choice)
    opened = page_form(client.get(f"/monitoring/silences?plan={plan.id}").text, "duration")
    with database.transaction() as conn:
        conn.execute("UPDATE maintenance_plans SET comment = 'anders' WHERE id = ?", (plan.id,))
    lifted: list[str] = []

    def expire(_self: AlertmanagerClient, silence_id: str) -> None:
        lifted.append(silence_id)
        raise BundleError("aus")

    monkeypatch.setattr(AlertmanagerClient, "expire_silence", expire)
    url = f"/monitoring/silences/plans/{plan.id}"
    assert client.post(url, data={**opened, "duration": "3:00"}).status_code == 409
    assert lifted == []


def test_receiver_form_refuses_and_takes_over(portal) -> None:
    client, _settings, _database, _system_id = portal
    assert login(client).status_code == 303
    form = page_form(client.get("/monitoring/receivers/new").text, "min_severity")
    assert "form_seen" not in form
    form |= {"name": "Betrieb", "kind": KIND_WEBHOOK, "url": "https://hook.example.test/a-b-c"}
    created = client.post("/monitoring/receivers/new", data=form, follow_redirects=False)
    assert created.status_code == 303
    url = created.headers["location"].partition("?")[0]
    opened = page_form(client.get(url).text, "min_severity")
    page = conflicting_saves(client, url, ("min_severity", "critical"), ("name", "Betrieb 2"))
    assert "hook.example.test" not in page
    assert "Bitte noch einmal eingeben" not in page
    again = page_form(page, "min_severity")
    assert (again["name"], again["min_severity"]) == ("Betrieb 2", "critical")
    assert page_form(client.get(url).text, "min_severity")["name"] == "Betrieb"
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    stored = page_form(client.get(url).text, "min_severity")
    assert (stored["name"], stored["min_severity"]) == ("Betrieb 2", "critical")

    # Ein eingegebenes Token steht nie wieder in der Seite; sie sagt, dass es fehlt.
    lost = client.post(url, data={**opened, "token": "wort-zum-testen"})
    assert lost.status_code == 409
    assert "wort-zum-testen" not in lost.text
    assert "Bitte noch einmal eingeben" in lost.text


class _Rows(HTMLParser):
    """Die Formulare „Runbook der Alarmart“, je Alarmart mit allen Feldern."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.forms: list[dict[str, str]] = []
        self.feed(html)
        self.by_name = {f["alertname"]: f for f in self.forms if "form_seen" in f}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.forms.append({})
        elif tag == "input" and self.forms and given.get("name"):
            self.forms[-1][given["name"]] = given.get("value", "")


def test_runbook_default_refuses_and_keeps_both(portal) -> None:
    client, _settings, database, _system_id = portal
    assert login(client).status_code == 303
    rows = _Rows(client.get("/monitoring/runbooks").text).by_name
    name, other = list(rows)[:2]
    url = "/monitoring/runbooks/default"
    runbooks = RunbookRepository(database)

    def send(form: dict[str, str], target: str):
        return client.post(url, data={**form, "target": target}, follow_redirects=False)

    assert send(rows[name], "#docs/1").status_code == 303
    # Eine andere Alarmart ist ein anderes Formular.
    assert send(rows[other], "#docs/5").status_code == 303
    bad = send(rows[name], "http://x.example.test")
    assert bad.status_code == 400
    kept = _Rows(bad.text).by_name[name]
    assert kept["form_seen"] == rows[name]["form_seen"], "nach einem Fehler bleibt der alte Stand"
    refused = send(kept, "#docs/2")
    assert refused.status_code == 409
    assert "Nicht gespeichert: inzwischen geändert" in refused.text
    assert f'<a href="#rb-{name}">' in refused.text
    assert '<span class="stored-value">#docs/1</span>' in refused.text
    assert runbooks.defaults()[name][0] == "#docs/1"
    again = _Rows(refused.text).by_name[name]
    assert again["target"] == "#docs/2"
    assert send(again, again["target"]).status_code == 303
    assert runbooks.defaults()[name][0] == "#docs/2"


def test_push_team_refuses_and_keeps_the_first(api_client) -> None:  # noqa: F811
    client, _settings = api_client
    sent = client.post("/api/v1/monitoring/checks", json=payload(), headers=AUTH)
    assert sent.status_code == 200
    assert login(client).status_code == 303
    page = conflicting_saves(
        client,
        "/monitoring/push/1",
        ("team", "Team A"),
        ("team", "Team B"),
        post="/monitoring/push/1/team",
    )
    assert '<span class="stored-value">Team A</span>' in page
    assert page_form(client.get("/monitoring/push/1").text, "team")["team"] == "Team A"
    again = page_form(page, "team")
    assert again["team"] == "Team B"
    saved = client.post("/monitoring/push/1/team", data=again, follow_redirects=False)
    assert saved.status_code == 303
    assert page_form(client.get("/monitoring/push/1").text, "team")["team"] == "Team B"


def _parent(client: TestClient, system_id: int, form: dict[str, str]) -> str:
    done = client.post(f"/monitoring/checks/{system_id}/parent", data=form, follow_redirects=False)
    assert done.status_code == 303
    return done.headers["location"]


def test_dependency_is_not_overwritten(portal) -> None:
    client, _settings, database, system_id = portal
    one = _system(database, "host01.example.test", "10.0.0.2")
    two = _system(database, "host02.example.test", "10.0.0.3")
    assert login(client).status_code == 303
    url = f"/systems/systems/{system_id}"
    opened = page_form(client.get(url).text, "parent")
    assert opened["csrf_token"] == csrf_from(client.get(url).text)
    assert "msg=parent_saved" in _parent(client, system_id, {**opened, "parent": str(one)})
    answer = _parent(client, system_id, {**opened, "parent": str(two)})
    assert "msg=parent_changed" in answer
    assert ProbeRepository(Database(database.path)).parents() == {system_id: one}
    page = client.get(answer).text
    assert "Nicht gespeichert: Die Abhängigkeit wurde inzwischen geändert" in page
    again = page_form(page, "parent")
    assert again["parent"] == str(one)
    assert "msg=parent_saved" in _parent(client, system_id, {**again, "parent": str(two)})
    assert ProbeRepository(database).parents() == {system_id: two}


def test_a_hidden_parent_server_is_kept(portal) -> None:
    client, _settings, database, _system_id = portal
    own = _team_system(database, "app01.example.test", "Team A")
    hidden = _team_system(database, "host01.example.test", "Netz")
    seen = _team_system(database, "host02.example.test", "Team A")
    ProbeRepository(database).set_parent(own, hidden)
    repository = Repository(database)
    repository.create_user("erika", OTHER, ROLE_USER, apps=["monitoring", "systems"])
    repository.set_teams("erika", ("Team A",), restricted=True)
    assert login(client, "erika", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{own}").text
    assert "(Server, den du nicht sehen darfst)" in page
    form = page_form(page, "parent")
    assert "msg=parent_saved" in _parent(client, own, form)
    assert ProbeRepository(Database(database.path)).parents() == {own: hidden}
    assert "msg=parent_saved" in _parent(client, own, {**form, "parent": str(seen)})
    assert ProbeRepository(Database(database.path)).parents() == {own: seen}
