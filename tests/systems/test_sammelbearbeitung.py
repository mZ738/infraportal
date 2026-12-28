"""Seit 3.46.0: Sammelbearbeitung in Server / Systeme (Stammdaten der Server, Stufe 3)."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from ..conftest import csrf_from, login
from .conftest import AUTH, REPORT, report
from .test_mandanten import OTHER, database_path, post_form


def ids_by_name(client: TestClient) -> dict[str, int]:
    with closing(sqlite3.connect(database_path(client))) as conn:
        return dict(conn.execute("SELECT name, id FROM systems").fetchall())


def post(client: TestClient, ids, **data: str):
    form: dict[str, object] = {"csrf_token": csrf_from(client.get("/systems/").text), **data}
    if ids:
        form["id"] = [str(number) for number in ids]
    return client.post("/systems/bulk", data=form, follow_redirects=False)


def test_systems_without_master_data_are_skipped(client: TestClient) -> None:
    login(client)
    assert post_form(client, "/systems/servers/new", name=OTHER).status_code == 303
    reported = report(name="app07", fqdn="app07.firma.example")
    assert client.post(REPORT, json=reported, headers=AUTH).status_code == 200
    page = client.get("/systems/").text
    assert 'id="bulk"' in page
    assert 'data-select="rows"' in page
    ids = ids_by_name(client)
    chosen = list(ids.values())
    preview = post(client, chosen, field="products", mode="add", value="Datenbank")
    assert preview.status_code == 200
    assert "ohne Stammdaten" in preview.text
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    done = post(
        client,
        chosen,
        field="products",
        mode="add",
        value="Datenbank",
        step="apply",
        signature=signature,
    )
    assert done.status_code == 303
    assert done.headers["location"] == "/systems/?msg=bulk_saved"
    with closing(sqlite3.connect(database_path(client))) as conn:
        assert conn.execute("SELECT name, products FROM servers").fetchall() == [
            (OTHER, "Datenbank")
        ]
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Server / Systeme: Sammeländerung'"
        ).fetchall()
    assert audit == [(f"Produkte hinzufügen: Datenbank (1): {OTHER}; 1 übersprungen",)]
