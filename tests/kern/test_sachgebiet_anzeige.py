"""Verwaltung → Benutzer zeigt Zugehörigkeit und Einschränkung unterscheidbar (seit 4.7.0).

Die Liste nennt „Mitglied: …“ und „sieht alle Sachgebiete“ gegen „eingeschränkt auf …“. Seit
Migration 134 steht der Schalter am Sachgebiet (``teamrestrictions.py``): Das Formular des
Benutzers hat keine Auswahl mehr, es nennt nur, was aus seinen Sachgebieten folgt.
"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.repository import ROLE_ADMIN, ROLE_USER, Repository
from infraportal.teamrestrictions import TeamRestrictions

from ..conftest import csrf_from
from .test_sachgebiet_standard import admin as admin
from .test_sachgebiet_standard import database as database
from .test_sachgebiet_standard import env as env
from .test_sachgebiet_standard import repository as repository
from .test_sachgebiet_standard import save_defaults

MEMBER_ONLY = '<span class="tag">sieht alle Sachgebiete</span>'
SEES_ALL = "Er ist nicht eingeschränkt und sieht in diesen Anwendungen die Einträge aller"


def entry(client: TestClient, name: str) -> str:
    """Der Eintrag eines Benutzers in der Liste: Kopfzeile und Formulare."""
    page = client.get("/admin/users").text
    for part in page.split('<details class="user-item"')[1:]:
        if re.search(rf"<strong>{name}</strong>", part):
            return part.split('<details class="user-item"')[0]
    raise AssertionError(f"{name} steht nicht in der Liste")


def flags(part: str) -> str:
    return part.split('<span class="user-flags">')[1].split("</summary>")[0]


def post(client: TestClient, name: str, **fields: str):
    token = csrf_from(client.get("/admin/users").text)
    data = {"csrf_token": token, "username": name, **fields}
    return client.post("/admin/users/teams", data=data, follow_redirects=False)


def test_list_tells_membership_from_restriction(
    admin: TestClient,
    repository: Repository,
    database: Database,
) -> None:
    repository.set_teams("bernd", ("Netz", "Lager"))
    repository.set_teams("chef", ("Team A",))
    TeamRestrictions(database).save({"Netz": True, "Lager": True})
    anna = flags(entry(admin, "anna"))
    assert '<span class="tag">Mitglied: Team A</span>' in anna
    assert MEMBER_ONLY in anna
    assert "eingeschränkt" not in anna
    bernd = flags(entry(admin, "bernd"))
    assert '<span class="tag warn">eingeschränkt auf Lager, Netz</span>' in bernd
    assert "Mitglied" not in bernd
    assert "sieht alle" not in bernd
    # Ohne Sachgebiet steht nichts dazu da.
    dora = flags(entry(admin, "dora"))
    assert "Mitglied" not in dora
    assert "sieht alle" not in dora
    assert "eingeschränkt" not in dora
    # Admins: die Zugehörigkeit, aber kein „sieht alle“ (das sagt die Rolle).
    chef = flags(entry(admin, "chef"))
    assert '<span class="tag">Mitglied: Team A</span>' in chef
    assert MEMBER_ONLY not in chef
    # Ein offenes Sachgebiet gewinnt: bernd ist wieder nur Mitglied.
    TeamRestrictions(database).save({"Lager": False})
    bernd = flags(entry(admin, "bernd"))
    assert '<span class="tag">Mitglied: Lager, Netz</span>' in bernd
    assert MEMBER_ONLY in bernd


def test_form_names_the_effect_and_has_no_choice(
    admin: TestClient,
    database: Database,
) -> None:
    TeamRestrictions(database).save({"Netz": True})
    anna = entry(admin, "anna")
    assert '<fieldset><legend class="muted small">Gehört zu diesen Sachgebieten</legend>' in anna
    assert "<strong>Sieht alle Sachgebiete.</strong> Mindestens eines seiner" in anna
    bernd = entry(admin, "bernd")
    assert "<strong>Eingeschränkt auf Netz.</strong> Alle Sachgebiete des Benutzers" in bernd
    dora = entry(admin, "dora")
    assert "<strong>Sieht alle Sachgebiete.</strong> Ohne Sachgebiet ist niemand" in dora
    chef = entry(admin, "chef")
    assert "Administratoren sehen immer alles." in chef
    # Die Auswahl am Benutzer und der frühere Haken sind weg; der Schalter hat eine eigene Seite.
    page = admin.get("/admin/users").text
    assert 'name="scope"' not in page
    assert 'name="restricted"' not in page
    # Was für jeden Benutzer gilt, steht einmal über der Liste, nicht je Eintrag.
    link = '<a href="/admin/teams">Verwaltung → Sachgebiete</a>'
    assert link not in anna
    assert page.count(link) == 1


def test_an_admin_is_never_restricted_by_his_teams(
    admin: TestClient,
    repository: Repository,
    database: Database,
) -> None:
    TeamRestrictions(database).save({"Netz": True})
    assert '<span class="tag warn">eingeschränkt auf Netz</span>' in flags(entry(admin, "bernd"))
    repository.set_role("bernd", ROLE_ADMIN)
    part = entry(admin, "bernd")
    assert '<span class="tag">Mitglied: Netz</span>' in flags(part)
    assert "eingeschränkt auf" not in flags(part)
    assert "Administratoren sehen immer alles." in part
    # Wird er wieder Benutzer, gilt der Schalter seines Sachgebiets wieder.
    repository.set_role("bernd", ROLE_USER)
    assert '<span class="tag warn">eingeschränkt auf Netz</span>' in flags(entry(admin, "bernd"))


def test_message_says_when_new_roles_show_every_team(
    admin: TestClient,
    repository: Repository,
    database: Database,
) -> None:
    save_defaults(admin, "Team A", certmanager="viewer")
    save_defaults(admin, "Netz", certmanager="user")
    TeamRestrictions(database).save({"Netz": True})
    # „Team A“ ist offen: Die Meldung sagt, dass er dort alle Sachgebiete sieht.
    answer = post(admin, "dora", **{"team-1": "Team A"})
    assert "msg=user_teams_set_roles_all" in answer.headers["location"]
    page = admin.get(answer.headers["location"]).text
    assert "Die Standard-Berechtigungen der neuen Sachgebiete sind bei ihm eingetragen." in page
    assert SEES_ALL in page
    # „Netz“ ist eingeschränkt: die Meldung ohne den Zusatz.
    answer = post(admin, "carla", **{"team-1": "Netz"})
    assert "msg=user_teams_set_roles&" in answer.headers["location"] + "&"
    page = admin.get(answer.headers["location"]).text
    assert "Die Standard-Berechtigungen der neuen Sachgebiete sind bei ihm eingetragen." in page
    assert SEES_ALL not in page
    row = next(r for r in repository.user_rows() if r.username == "carla")
    assert row.teams == ("Netz",)
    # Ohne neue Rollen bleibt es bei der einfachen Meldung.
    answer = post(admin, "dora", **{"team-1": "Team A"})
    assert "msg=user_teams_set&" in answer.headers["location"] + "&"
