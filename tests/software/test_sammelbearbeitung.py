"""Seit 3.46.0: Sammelbearbeitung der Produktliste in Software (Sachgebiet, Stufe 4)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.software.repository import SoftwareRepository

from ..conftest import csrf_from, login
from .test_software import (  # noqa: F401 - Fixtures
    NOW,
    client,
    database,
    fake_installers,
    settings,
    share,
)


def post(web: TestClient, chosen, **data: str):
    form: dict[str, object] = {"csrf_token": csrf_from(web.get("/software/").text), **data}
    if chosen:
        form["id"] = [str(number) for number in chosen]
    return web.post("/software/bulk", data=form, follow_redirects=False)


def test_team_for_chosen_products(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    repository = SoftwareRepository(Database(settings.database_path))
    putty = repository.add_product("PuTTY", str(share / "putty"), now=NOW, team="Betrieb")
    other = repository.add_product("Notepad++", str(share / "notepad++"), now=NOW, team="Betrieb")
    login(client)
    page = client.get("/software/").text
    assert 'id="bulk"' in page
    assert 'data-select="rows"' in page
    assert "Statt der Haken alle 2 Einträge" in page
    assert "Treffer des Filters" not in page
    everything = post(client, [], field="team", value="Netz", all="1")
    assert "2 Einträge ausgewählt (alle Einträge)" in everything.text

    preview = post(client, [putty], field="team", value="Netz")
    assert preview.status_code == 200
    assert "<strong>1</strong> ändert sich" in preview.text
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    done = post(client, [putty], field="team", value="Netz", step="apply", signature=signature)
    assert done.headers["location"] == "/software/?msg=bulk_saved"
    changed, kept = repository.get_product(putty), repository.get_product(other)
    assert changed is not None
    assert kept is not None
    assert (changed.team, kept.team) == ("Netz", "Betrieb")
