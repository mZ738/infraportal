"""Seit 2.5.1: Produkt bearbeiten, von Hand einlesen, Zuordnung zurücksetzen (bisher ungeprüft)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.software.repository import SoftwareRepository
from infraportal.suggestions import SuggestionStore

from ..conftest import csrf_from, login
from .test_software import (  # noqa: F401 - Fixtures
    NOW,
    client,
    database,
    fake_installers,
    settings,
    share,
)


def test_edit_scan_and_reset_a_product(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    repository = SoftwareRepository(Database(settings.database_path))
    product_id = repository.add_product("PuTTY", str(share / "putty"), now=NOW)
    other = repository.add_product("Notepad++", str(share / "notepad++"), now=NOW)
    login(client)

    form = client.get(f"/software/products/{product_id}/edit")
    assert 'value="PuTTY"' in form.text
    token = csrf_from(form.text)
    clash = client.post(
        f"/software/products/{product_id}/edit",
        data={"name": "PuTTY", "folder": str(share / "notepad++"), "csrf_token": token},
    )
    assert clash.status_code == 400
    assert 'aria-invalid="true"' in clash.text
    empty = client.post(
        f"/software/products/{product_id}/edit",
        data={"name": "", "folder": str(share / "putty"), "team": "Betrieb", "csrf_token": token},
    )
    assert empty.status_code == 400
    saved = client.post(
        f"/software/products/{product_id}/edit",
        data={
            "name": "PuTTY 64",
            "folder": str(share / "putty"),
            "team": "Betrieb",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert saved.headers["location"] == f"/software/products/{product_id}?msg=saved"
    assert repository.get_product(product_id).name == "PuTTY 64"

    scanned = client.post(
        f"/software/products/{product_id}/scan",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert scanned.headers["location"] == f"/software/products/{product_id}?msg=scanned"
    assert [f.file_name for f in repository.get_product(product_id).files] == [
        "putty-0.83.msi",
        "putty-0.85.msi",
    ]

    rule = client.post(
        f"/software/products/{other}/rule",
        data={"key": "Notepad++", "name": "", "publisher": "", "csrf_token": token},
        follow_redirects=False,
    )
    assert rule.status_code == 303
    assert (
        repository.get_product(other).match_key,
        repository.get_product(other).rule_confirmed,
    ) == ("Notepad++", True)
    reset = client.post(
        f"/software/products/{other}/rule",
        data={"reset": "1", "csrf_token": token},
        follow_redirects=False,
    )
    assert reset.headers["location"] == f"/software/products/{other}?msg=rule_reset"
    assert repository.get_product(other).match_key == ""
    nothing = client.post(
        f"/software/products/{other}/rule", data={"key": "", "name": "", "csrf_token": token}
    )
    assert nothing.status_code == 400


def test_team_is_optional_shown_suggested_and_renamed_with_the_list(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    """Seit 3.45.0: Sachgebiet am Produkt; seit 3.46.0 frei (leer = Standard-Software)."""
    db = Database(settings.database_path)
    repository = SoftwareRepository(db)
    product_id = repository.add_product("PuTTY", str(share / "putty"), now=NOW, team="Betrieb")
    login(client)
    form = client.get(f"/software/products/{product_id}/edit").text
    assert 'id="field-team"' in form
    assert 'value="Betrieb"' in form
    assert '<option value="Betrieb">' in form  # verwendete Werte als Vorschlag
    token = csrf_from(form)
    assert "leer = Standard-Software" in form
    data = {"name": "PuTTY", "folder": str(share / "putty"), "team": " ", "csrf_token": token}
    standard = client.post(f"/software/products/{product_id}/edit", data=data)
    assert standard.status_code == 200
    assert "<dt>Sachgebiet</dt><dd>Standard-Software" in standard.text
    data["team"] = "Betrieb"
    client.post(f"/software/products/{product_id}/edit", data=data)
    assert (
        "<dt>Sachgebiet</dt><dd>Betrieb</dd>" in client.get(f"/software/products/{product_id}").text
    )

    store = SuggestionStore(db, settings.enabled_apps)
    assert store.rename("team", "Betrieb", "Plattform", apply_to_records=True) == 1
    assert repository.get_product(product_id).team == "Plattform"
