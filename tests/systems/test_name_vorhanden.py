"""Server anlegen: Hinweis auf einen vorhandenen Namen (3.70.0).

Die Übersicht des Firewall-Managements blendet Server ohne Regeln aus. Wer einen solchen Server
noch einmal anlegen will, erfährt schon beim Tippen, dass es ihn gibt, und beim Speichern steht
ein Link zum vorhandenen Eintrag an der Meldung.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.web import create_app

from ..conftest import base_env, login
from .test_server_formular import FQDN, post_form


def test_name_check_findet_vorhandenen_server(client: TestClient) -> None:
    login(client)
    assert post_form(client, "/systems/servers/new").status_code == 303
    form = client.get("/systems/servers/new").text
    assert 'data-name-check="/systems/servers/new/name-check"' in form
    assert "/-/static/name-check.js" in form

    found = client.get("/systems/servers/new/name-check", params={"name": "WEB01.firma.example"})
    assert found.json() == {"name": FQDN, "url": "/systems/systems/1"}
    assert client.get("/systems/servers/new/name-check", params={"name": "web02"}).json() == {
        "name": "",
        "url": "",
    }
    # Der Hinweis beschreibt das Feld; mit Fehler steht die Meldung im selben Attribut.
    assert 'name-check" aria-describedby="name-exists">' in form
    again = post_form(client, "/systems/servers/new").text
    assert 'aria-invalid="true" aria-describedby="name-exists field-name-error">' in again
    field = again[again.index('<input type="text" id="field-name"') :].split(">", 1)[0]
    assert field.count("aria-describedby=") == 1
    # Das Formular zum Bearbeiten fragt nicht: Der eigene Name ist immer vorhanden.
    assert "data-name-check" not in client.get("/systems/servers/1/edit").text


def test_speichern_verlinkt_den_vorhandenen_eintrag(client: TestClient) -> None:
    login(client)
    post_form(client, "/systems/servers/new")
    twice = post_form(client, "/systems/servers/new", ip_address="192.0.2.20")
    assert twice.status_code == 400
    assert "existiert bereits" in twice.text
    assert 'Vorhandenen Eintrag öffnen: <a href="/systems/systems/1">web01.firma.example</a>' in (
        twice.text
    )


def test_kurzname_mit_suchsuffix(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), "DNS_SEARCH_SUFFIXES": "firma.example"})
    with TestClient(
        create_app(settings, start_scheduler=False), base_url="https://portal.example.test"
    ) as client:
        login(client)
        post_form(client, "/systems/servers/new")
        found = client.get("/systems/servers/new/name-check", params={"name": "web01"}).json()
        assert found["name"] == FQDN


def test_nur_wer_schreiben_darf(client: TestClient) -> None:
    assert client.get("/systems/servers/new/name-check", follow_redirects=False).status_code in (
        303,
        401,
    )
