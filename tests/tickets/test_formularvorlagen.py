"""Formularvorlagen: füllen „Ticket anlegen“, ohne schon Eingetragenes zu überschreiben."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.suggestions import SuggestionStore
from infraportal.tickets.form import FormError
from infraportal.tickets.formtemplates import (
    FIELDS,
    FormTemplate,
    TemplateInput,
    TemplateRepository,
    fill,
    grouped,
    read_template,
)

from ..conftest import csrf_from, hold_pat, login
from .test_tickets import (  # noqa: F401 - Fixtures
    CHAIN_ALPHA,
    FORM_ALPHA,
    OTHER,
    FakeAzure,
    as_admin,
    as_user,
    azure,
    client,
    settings,
)

TODAY = date(2026, 12, 29)
EMPTY = {"title": "", "description": "", "due": ""}
TEMPLATE = FormTemplate(
    name="Neuer Server",
    title="Server bereitstellen",
    description="Zweck:\nBetriebssystem:",
    tenants=("Mandant A",),
    due_days=14,
    id=1,
)


def filled(values: dict[str, str], picked: list[str], *, due_enabled: bool = True):
    return fill(
        TEMPLATE,
        values,
        picked,
        tenant_names=["mandant a", "Mandant B"],
        due_enabled=due_enabled,
        today=TODAY,
    )


def store(settings: Settings) -> TemplateRepository:  # noqa: F811
    return TemplateRepository(Database(settings.database_path))


def member(client: TestClient, settings: Settings, *, restricted: bool) -> str:  # noqa: F811
    repository = Repository(Database(settings.database_path))
    repository.create_user("person", OTHER, ROLE_USER, apps=["tickets"])
    repository.set_teams("person", ("Betrieb",), restricted=restricted)
    client.cookies.clear()
    assert login(client, "person", OTHER).status_code == 303
    hold_pat(client)
    return csrf_from(client.get("/account").text)


# --- Füllen und Prüfen ------------------------------------------------------------------------


def test_an_empty_form_gets_everything() -> None:
    result = filled(EMPTY, [])
    assert result.values == {
        "title": "Server bereitstellen",
        "description": "Zweck:\nBetriebssystem:",
        "due": "12.01.2027",
    }
    assert result.picked == ["mandant a"]
    assert result.message == "Vorlage „Neuer Server“ übernommen."


def test_typed_text_stays_and_is_named() -> None:
    typed = {"title": "Mein Titel", "description": " ", "due": "01.02.2027"}
    result = filled(typed, ["Mandant B"])
    assert result.values["title"] == "Mein Titel"
    assert result.values["due"] == "01.02.2027"
    assert result.values["description"].startswith("Zweck:")
    assert result.picked == ["Mandant B"]
    assert result.message.endswith("unverändert: Titel, Mandant, Fälligkeit.")
    # Zweimal übernehmen meldet nichts als unverändert, was ohnehin gleich ist.
    again = filled(filled(EMPTY, []).values, ["mandant a"])
    assert again.message == "Vorlage „Neuer Server“ übernommen."
    # Ein unlesbares Datum bleibt ebenso stehen; ohne Feld für die Fälligkeit bleibt es leer.
    assert filled({**EMPTY, "due": "bald"}, []).values["due"] == "bald"
    assert filled(EMPTY, [], due_enabled=False).values["due"] == ""


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"name": "  "}, "name"),
        ({"name": "x" * 101}, "name"),
        ({"title": "x" * 256}, "title"),
        ({"title": ""}, "title"),
        ({"description": "x" * 20001}, "description"),
        ({"due_days": "-1"}, "due_days"),
        ({"due_days": "3651"}, "due_days"),
        ({"due_days": "²"}, "due_days"),
        ({"team": "x" * 201}, "team"),
    ],
)
def test_the_form_names_the_wrong_field(changes: dict[str, str], field: str) -> None:
    values = {**dict.fromkeys(FIELDS, ""), "name": "Vorlage", "title": "Titel", **changes}
    with pytest.raises(FormError) as caught:
        read_template(values, [], ["Mandant A"])
    assert caught.value.field == field


def test_an_unknown_tenant_is_refused() -> None:
    values = {**dict.fromkeys(FIELDS, ""), "name": "Vorlage"}
    assert read_template(values, ["mandant a"], ["Mandant A"]).tenants == ("Mandant A",)
    with pytest.raises(FormError):
        read_template(values, ["Fremd"], ["Mandant A"])


def test_own_teams_come_first_in_the_selection() -> None:
    found = [FormTemplate(name=team or "alle", team=team) for team in ("", "Betrieb", "Netz")]
    assert [team for team, _ in grouped(found, ["netz"])] == ["Netz", "", "Betrieb"]


# --- Seiten -----------------------------------------------------------------------------------


def test_create_change_and_delete(client: TestClient, settings: Settings) -> None:  # noqa: F811
    token = as_user(client, settings, "erika", ROLE_USER)
    data = {
        "csrf_token": token,
        "name": "Neuer Server",
        "title": "Server <b>",
        "description": "Zweck:",
        "tenants": ["Mandant A", "Mandant B"],
        "due_days": "14",
    }
    assert "Noch keine Formularvorlage." in client.get("/tickets/templates").text
    answer = client.post("/tickets/templates", data=data, follow_redirects=False)
    assert answer.headers["location"] == "/tickets/templates?msg=template_saved"
    (template,) = store(settings).all()
    assert (template.team, template.tenants, template.due_days) == (
        "",
        ("Mandant A", "Mandant B"),
        14,
    )
    page = client.get("/tickets/templates").text
    assert "Server &lt;b&gt;" in page
    assert "nach 14 Tagen" in page
    # Derselbe Name noch einmal: Fehler am Feld, die Eingabe bleibt stehen.
    again = client.post("/tickets/templates", data={**data, "name": "neuer server"})
    assert again.status_code == 400
    assert "Für alle gibt es schon eine Vorlage" in again.text
    assert 'value="neuer server"' in again.text
    # In einem Team ist der Name frei.
    client.post("/tickets/templates", data={**data, "team": "Betrieb"})
    assert len(store(settings).all()) == 2

    home = f"/tickets/templates/{template.id}"
    assert 'value="Mandant A" checked' in client.get(home).text
    client.post(home, data={**data, "title": "Anders", "due_days": ""})
    changed = store(settings).get(template.id)
    assert changed is not None
    assert (changed.title, changed.due_days) == ("Anders", None)
    # Löschen nur mit Haken.
    assert client.post(home + "/delete", data={"csrf_token": token}).status_code == 400
    client.post(home + "/delete", data={"csrf_token": token, "confirm": "1"})
    assert store(settings).get(template.id) is None
    assert client.get(home).status_code == 404
    with Database(settings.database_path).connect() as conn:
        entries = [
            tuple(row)
            for row in conn.execute(
                "SELECT actor, action, target FROM audit_log WHERE action LIKE 'Formularvorlage%'"
                " ORDER BY id"
            )
        ]
    assert entries == [
        ("erika", "Formularvorlage anlegen", "Neuer Server (für alle)"),
        ("erika", "Formularvorlage anlegen", "Neuer Server (Betrieb)"),
        ("erika", "Formularvorlage ändern", "Neuer Server (für alle)"),
        ("erika", "Formularvorlage löschen", "Neuer Server (für alle)"),
    ]


def test_read_only_sees_the_list_but_changes_nothing(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    number = store(settings).save(None, TemplateInput("Vorlage", title="T"), actor="admin")
    token = as_user(client, settings, "liest", ROLE_VIEWER, pat=False)
    page = client.get("/tickets/templates").text
    assert "Vorlage" in page
    assert "Formularvorlage anlegen" not in page
    assert f'href="/tickets/templates/{number}"' not in page
    assert client.get(f"/tickets/templates/{number}").status_code == 403
    data = {"csrf_token": token, "name": "X", "title": "Y", "confirm": "1"}
    for path in ("", f"/{number}", f"/{number}/delete"):
        assert client.post("/tickets/templates" + path, data=data).status_code == 403
    assert client.post("/tickets/create/template", data=data).status_code == 403
    assert [found.name for found in store(settings).all()] == ["Vorlage"]


def test_a_restricted_user_keeps_to_the_own_teams(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    templates = store(settings)
    shared, own, foreign = (
        templates.save(None, TemplateInput(name, team, title=name), actor="admin")
        for name, team in (("Allgemein", ""), ("Eigene", "Betrieb"), ("Fremde", "Netz"))
    )
    token = member(client, settings, restricted=True)
    page = client.get("/tickets/templates").text
    assert "Allgemein" in page
    assert "Eigene" in page
    assert "Fremde" not in page
    assert f'href="/tickets/templates/{shared}"' not in page
    form = client.get("/tickets/", params=FORM_ALPHA).text
    assert ">Allgemein</option>" in form
    assert ">Fremde</option>" not in form

    data = {"csrf_token": token, "name": "Neu", "title": "Neu", "confirm": "1"}
    home = "/tickets/templates"
    assert client.get(f"{home}/{shared}").status_code == 403
    assert client.post(f"{home}/{shared}", data={**data, "team": "Betrieb"}).status_code == 403
    assert client.post(f"{home}/{shared}/delete", data=data).status_code == 403
    assert client.get(f"{home}/{foreign}").status_code == 404
    assert client.post(f"{home}/{foreign}/delete", data=data).status_code == 404
    # Weder für alle noch für ein fremdes Team.
    for team in ("", "Netz"):
        assert client.post(home, data={**data, "team": team}).status_code == 400
        assert client.post(f"{home}/{own}", data={**data, "team": team}).status_code == 400
    # Eine fremde Vorlage füllt auch über eine selbst gebaute Anfrage nichts.
    use = {"csrf_token": token, **CHAIN_ALPHA, "template": str(foreign)}
    assert "Bitte zuerst eine Vorlage wählen." in client.post(
        "/tickets/create/template", data=use
    ).text  # fmt: skip
    assert client.post(home, data={**data, "team": "Betrieb"}, follow_redirects=False).is_redirect
    assert client.post(f"{home}/{own}/delete", data=data, follow_redirects=False).is_redirect
    assert {found.name for found in templates.all()} == {"Allgemein", "Fremde", "Neu"}


def test_the_form_takes_a_template_and_keeps_what_was_typed(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: FakeAzure,  # noqa: F811
) -> None:
    token = as_admin(client)
    assert 'name="template"' not in client.get("/tickets/", params=FORM_ALPHA).text
    number = store(settings).save(
        None,
        TemplateInput("Neuer Server", "", "Aus der Vorlage", "Zweck:", ("Mandant B",), 3),
        actor="admin",
    )
    assert ">Neuer Server</option>" in client.get("/tickets/", params=FORM_ALPHA).text
    data = {
        "csrf_token": token,
        **CHAIN_ALPHA,
        "template": str(number),
        "title": "Von Hand",
        "description": "",
        "assigned_to": "FIRMA\\erika",
        "due": "",
    }
    # Ohne JavaScript lädt die Seite neu, mit Bildfeld im Formular.
    page = client.post("/tickets/create/template", data=data, files={"images": ("", b"")}).text
    due = utc_now().astimezone(settings.display_timezone).date() + timedelta(days=3)
    assert 'value="Von Hand"' in page
    assert ">Zweck:</textarea>" in page
    assert f'value="{due:%d.%m.%Y}"' in page
    assert 'value="Mandant B" checked' in page
    assert 'value="Mandant A" checked' not in page
    assert f'<option value="{number}" selected>' in page
    assert "unverändert: Titel." in page
    assert "Bilder bitte neu" not in page
    assert azure.drafts == []
    picture = {"images": ("bild.png", b"x", "image/png")}
    assert (
        "Bilder bitte neu" in client.post("/tickets/create/template", data=data, files=picture).text
    )
    # Mit JavaScript kommen nur die Werte.
    answer = client.post(
        "/tickets/create/template", data=data, headers={"X-Portal-Fetch": "1"}
    ).json()
    assert answer["title"] == "Von Hand"
    assert answer["tenants"] == ["Mandant B"]
    assert client.post(
        "/tickets/create/template", data={**data, "csrf_token": "falsch"}
    ).status_code == 403  # fmt: skip


def test_renaming_moves_team_and_tenant_along(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    templates = store(settings)
    for team in ("Betrieb", "Netz"):
        templates.save(None, TemplateInput("Gleich", team, tenants=("Mandant A",)), actor="admin")
    lists = SuggestionStore(Database(settings.database_path), settings.enabled_apps)
    lists.rename("tenants", "Mandant A", "Mandant Z", apply_to_records=True)
    # Zwei Teams zusammenlegen geht auch mit gleichnamigen Vorlagen.
    lists.rename("team", "Netz", "Betrieb", apply_to_records=True)
    assert [(t.team, t.tenants) for t in templates.all()] == [("Betrieb", ("Mandant Z",))] * 2
