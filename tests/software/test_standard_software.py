"""Seit 3.46.0: Software ohne Sachgebiet ist Standard-Software.

Eingeschränkte Benutzer sehen sie und installieren sie auf ihren eigenen Servern; ändern dürfen
sie nur Benutzer ohne Einschränkung (teamscope.SHARED_WHEN_EMPTY).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository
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

PASSWORD = "Ein-anderes-Passwort-2026!"
STAMP = "2026-12-07T00:00:00Z"


def products(settings: Settings, share: Path) -> dict[str, int]:  # noqa: F811
    repository = SoftwareRepository(Database(settings.database_path))
    return {
        name: repository.add_product(name, str(share / name), now=NOW, team=team)
        for name, team in (("Eigenes", "Team A"), ("Fremdes", "Netz"), ("Standard", ""))
    }


def as_restricted(web: TestClient, settings: Settings) -> str:  # noqa: F811
    users = Repository(Database(settings.database_path))
    users.create_user("nutzer", PASSWORD, ROLE_USER, must_change_password=False)
    users.set_teams("nutzer", ("Team A",), restricted=True)
    assert login(web, "nutzer", PASSWORD).status_code == 303
    return csrf_from(web.get("/software/").text)


def test_restricted_user_sees_standard_software_but_cannot_change_it(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    ids = products(settings, share)
    token = as_restricted(client, settings)
    listing = client.get("/software/").text
    assert "Eigenes" in listing
    assert "Standard" in listing
    assert "Fremdes" not in listing
    detail = client.get(f"/software/products/{ids['Standard']}").text
    assert "Standard-Software" in detail
    assert "/edit" not in detail
    assert "/delete" not in detail
    assert "Bearbeiten" in client.get(f"/software/products/{ids['Eigenes']}").text
    edit = {"name": "X", "folder": "", "team": "Team A", "csrf_token": token}
    assert client.post(f"/software/products/{ids['Standard']}/edit", data=edit).status_code == 403
    gone = client.post(f"/software/products/{ids['Standard']}/delete", data={"csrf_token": token})
    assert gone.status_code == 403
    scan = client.post(
        f"/software/products/{ids['Standard']}/scan",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert scan.status_code == 303  # Einlesen geht, es gleicht nur mit dem Ordner ab
    own = client.post(
        f"/software/products/{ids['Eigenes']}/edit",
        data={"name": "Eigenes", "folder": "", "team": "", "csrf_token": token},
    )
    assert own.status_code == 400  # Eingeschränkte machen kein Produkt zur Standard-Software
    assert "Bitte das Sachgebiet angeben." in own.text
    bulk = client.post(
        "/software/bulk",
        data={
            "csrf_token": token,
            "id": [str(ids["Standard"])],
            "field": "team",
            "value": "Team A",
        },
    )
    assert "Standard-Software, ändern nur Benutzer ohne Einschränkung" in bulk.text


def test_installation_only_on_own_servers(settings: Settings, share: Path) -> None:  # noqa: F811
    db = Database(settings.database_path)
    db.migrate()
    ids = products(settings, share)
    with db.transaction() as conn:
        for name, team in (("eigen01", "Team A"), ("fremd01", "Netz")):
            system = conn.execute(
                "INSERT INTO systems (name, fqdn, first_report_at, last_report_at)"
                " VALUES (?, ?, ?, ?)",
                (name, f"{name}.example.org", STAMP, STAMP),
            ).lastrowid
            conn.execute(
                "INSERT INTO servers (name, team, system_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (f"{name}.example.org", team, system, STAMP, STAMP),
            )
        systems = dict(conn.execute("SELECT name, id FROM systems").fetchall())

    def job(product: str, system: str) -> None:
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO software_jobs (product_id, product_name, file_name, system_id,"
                " system_name, actor, account, state, started_at)"
                " VALUES (?, ?, 'setup.msi', ?, ?, 'nutzer', 'konto', 'queued', ?)",
                (ids[product], product, systems[system], system, STAMP),
            )

    with teamscope.restricted(("Team A",)):
        with db.connect() as conn:
            visible = {row[0] for row in conn.execute("SELECT name FROM systems")}
        assert visible == {"eigen01"}
        job("Standard", "eigen01")
        job("Eigenes", "eigen01")
        with pytest.raises(teamscope.TeamDenied):
            job("Standard", "fremd01")
        with pytest.raises(teamscope.TeamDenied), db.transaction() as conn:
            conn.execute("UPDATE software_products SET team = 'Team A' WHERE name = 'Standard'")
