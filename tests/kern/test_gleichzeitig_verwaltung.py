"""Gleichzeitiges Bearbeiten in der Verwaltung: Einstellungen, Rollen, Benutzer, Neuigkeiten."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.host import PortalHost
from infraportal.repository import ROLE_USER, Repository

from ..conftest import base_env, login, make_client
from ..formulare import conflicting_saves, page_form

OTHER = "Ein-anderes-Passwort-2026!"
SECURITY = "/admin/settings?app=sicherheit"
TTL, IDLE = "SESSION_TTL_HOURS", "SESSION_IDLE_MINUTES"


@pytest.fixture
def host(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(
        PortalHost(base_env(tmp_path), start_scheduler=False),
        base_url="https://portal.example.test",
    ) as client:
        assert login(client).status_code == 303
        yield client


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[tuple[TestClient, Repository]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        repository = Repository(Database(settings.database_path))
        repository.create_user("erika", OTHER, ROLE_USER, apps=["firewall", "tasks"])
        assert login(client).status_code == 303
        yield client, repository


def send(client: TestClient, url: str, data: dict[str, str]) -> int:
    return client.post(url, data=data, follow_redirects=False).status_code


def test_two_admins_change_different_settings(host: TestClient) -> None:
    first = page_form(host.get(SECURITY).text, TTL)
    second = dict(first)
    assert send(host, "/admin/settings", {**first, TTL: "9"}) == 303
    assert send(host, "/admin/settings", {**second, IDLE: "45"}) == 303
    stored = page_form(host.get(SECURITY).text, TTL)
    assert (stored[TTL], stored[IDLE]) == ("9", "45")


def test_two_admins_change_the_same_setting(host: TestClient) -> None:
    first = page_form(host.get(SECURITY).text, TTL)
    assert send(host, "/admin/settings", {**first, TTL: "9", IDLE: "45"}) == 303
    refused = host.post(
        "/admin/settings",
        data={**first, TTL: "10", "AUTH_LOCAL_LOGIN": "all"},
        follow_redirects=False,
    )
    assert refused.status_code == 409
    again = page_form(refused.text, TTL)
    # Eigene Eingaben bleiben, auch in einer Auswahl; das fremde Feld steht auf dem neuen Stand.
    assert (again[TTL], again[IDLE], again["AUTH_LOCAL_LOGIN"]) == ("10", "45", "all")
    assert page_form(host.get(SECURITY).text, TTL)[TTL] == "9"
    assert send(host, "/admin/settings", again) == 303
    assert page_form(host.get(SECURITY).text, TTL)[TTL] == "10"


def test_an_invalid_input_keeps_the_protection(host: TestClient) -> None:
    first = page_form(host.get(SECURITY).text, TTL)
    assert send(host, "/admin/settings", {**first, TTL: "9"}) == 303
    invalid = host.post("/admin/settings", data={**first, IDLE: "viele"}, follow_redirects=False)
    assert invalid.status_code == 400
    again = page_form(invalid.text, TTL)
    assert again["form_seen"] == first["form_seen"]
    assert send(host, "/admin/settings", {**again, IDLE: "45"}) == 303
    stored = page_form(host.get(SECURITY).text, TTL)
    assert (stored[TTL], stored[IDLE]) == ("9", "45")


def test_ticket_template_is_not_replaced(host: TestClient) -> None:
    url, target = "/admin/settings?app=firewall", "/admin/settings/ticket-template"
    first = page_form(host.get(url).text, "template")
    second = dict(first)
    theirs, mine = first["template"] + "\n<p>A</p>", first["template"] + "\n<p>B</p>"
    assert send(host, target, {**first, "template": theirs}) == 303
    refused = host.post(target, data={**second, "template": mine}, follow_redirects=False)
    assert refused.status_code == 409
    assert "&lt;p&gt;A&lt;/p&gt;" in refused.text
    assert "<p>A</p>" in page_form(host.get(url).text, "template")["template"]
    assert send(host, target, page_form(refused.text, "template")) == 303
    assert "<p>B</p>" in page_form(host.get(url).text, "template")["template"]


def test_an_old_page_does_not_give_a_role_back(portal) -> None:
    client, repository = portal
    first = page_form(client.get("/admin/permissions").text, "user:1")
    role = {name: value for name, value in first.items() if name.startswith("role:1:")}
    assert role["role:1:firewall"] == "user"
    assert send(client, "/admin/permissions", {**first, "role:1:firewall": "none"}) == 303
    assert send(client, "/admin/permissions", {**first, "role:1:tasks": "viewer"}) == 303
    row = next(row for row in repository.user_rows() if row.username == "erika")
    assert (row.role_for("firewall"), row.role_for("tasks")) == ("none", "viewer")


def test_the_same_role_changed_twice_is_refused(portal) -> None:
    client, repository = portal
    first = page_form(client.get("/admin/permissions").text, "user:1")
    assert send(client, "/admin/permissions", {**first, "role:1:firewall": "none"}) == 303
    refused = client.post(
        "/admin/permissions", data={**first, "role:1:firewall": "viewer"}, follow_redirects=False
    )
    assert refused.status_code == 409
    again = page_form(refused.text, "user:1")
    assert again["role:1:firewall"] == "viewer"
    row = next(row for row in repository.user_rows() if row.username == "erika")
    assert row.role_for("firewall") == "none"
    assert send(client, "/admin/permissions", again) == 303
    row = next(row for row in repository.user_rows() if row.username == "erika")
    assert row.role_for("firewall") == "viewer"


def test_all_shown_users_still_get_the_role(portal) -> None:
    client, repository = portal
    first = page_form(client.get("/admin/permissions").text, "user:1")
    assert send(client, "/admin/permissions", {**first, "role:1:firewall": "none"}) == 303
    again = page_form(client.get("/admin/permissions").text, "user:1")
    assert send(client, "/admin/permissions", {**again, "all:firewall": "user"}) == 303
    row = next(row for row in repository.user_rows() if row.username == "erika")
    assert row.role_for("firewall") == "user"


def test_team_defaults_keep_what_the_other_changed(portal) -> None:
    client, repository = portal
    repository.set_teams("erika", ("Betrieb",))
    url = "/admin/team/standard"
    first = page_form(client.get(url).text, "team:0")
    assert send(client, url, {**first, "role:0:firewall": "user"}) == 303
    assert send(client, url, {**first, "role:0:tasks": "viewer"}) == 303
    stored = page_form(client.get(url).text, "team:0")
    assert (stored["role:0:firewall"], stored["role:0:tasks"]) == ("user", "viewer")
    refused = client.post(url, data={**first, "role:0:firewall": "viewer"}, follow_redirects=False)
    assert refused.status_code == 409
    again = page_form(refused.text, "team:0")
    assert (again["role:0:firewall"], again["role:0:tasks"]) == ("viewer", "viewer")


def test_an_old_page_does_not_give_a_team_back(portal) -> None:
    client, repository = portal
    repository.set_teams("erika", ("Betrieb", "Netz"))
    page = client.get("/admin/users?open=erika&q=erika").text
    first = page_form(page, "team-1")
    target = "/admin/users/teams"
    assert send(client, target, {k: v for k, v in first.items() if v != "Netz"}) == 303
    refused = client.post(target, data={**first, "lead-1": first["team-1"]}, follow_redirects=False)
    assert refused.status_code == 400
    assert "inzwischen geändert" in refused.text
    row = next(row for row in repository.user_rows() if row.username == "erika")
    assert (tuple(row.member_teams), tuple(row.lead_teams)) == (("Betrieb",), ())


def test_news_keep_the_text_of_the_other(portal) -> None:
    client, _ = portal
    new = page_form(client.get("/admin/news/new").text, "title")
    data = {**new, "title": "Wartung", "body": "Samstag", "action": "publish"}
    assert send(client, "/admin/news/new", data) == 303
    url = "/admin/news/1/edit"
    page = conflicting_saves(client, url, ("body", "Sonntag"), ("title", "Wartung am Wochenende"))
    again = page_form(page, "title")
    assert (again["title"], again["body"]) == ("Wartung am Wochenende", "Sonntag")
    assert send(client, url, again) == 303
    stored = page_form(client.get(url).text, "title")
    assert (stored["title"], stored["body"]) == ("Wartung am Wochenende", "Sonntag")
