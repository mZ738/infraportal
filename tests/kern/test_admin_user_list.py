"""Benutzerliste der Verwaltung: Suche, 20 je Seite, aufklappbare Einträge (1.22.0)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.repository import Repository

from ..conftest import csrf_from

PW = "ein-langes-test-passwort"
DASH = chr(0x2013)  # Gedankenstrich in "1-20 von 26"


def _seed(repository: Repository, count: int = 25) -> None:
    for n in range(1, count + 1):
        repository.create_user(f"nutzer{n:02d}", PW, "user")


def _items(html: str) -> int:
    return html.count('<details class="user-item"')


def test_twenty_per_page_with_pager(logged_in: TestClient, repository: Repository) -> None:
    _seed(repository)  # 25 + admin = 26
    first = logged_in.get("/admin/users").text
    assert _items(first) == 20
    assert f"1{DASH}20 von 26 Benutzern" in first
    assert 'href="/admin/users?page=2"' in first
    second = logged_in.get("/admin/users?page=2").text
    assert _items(second) == 6
    assert f"21{DASH}26 von 26 Benutzern" in second
    assert logged_in.get("/admin/users?page=99").status_code == 200  # auf letzte Seite begrenzt
    assert _items(logged_in.get("/admin/users?page=abc").text) == 20


def test_search_matches_all_words(logged_in: TestClient, repository: Repository) -> None:
    _seed(repository)
    page = logged_in.get("/admin/users?q=nutzer1").text  # nutzer10..19
    assert _items(page) == 10
    assert "(insgesamt 26)" in page
    single = logged_in.get("/admin/users?q=NUTZER07").text
    assert _items(single) == 1
    assert '<details class="user-item" open>' in single  # einziger Treffer ist aufgeklappt
    none = logged_in.get("/admin/users?q=gibtsnicht").text
    assert "Kein Benutzer passt" in none


def test_action_keeps_search_page_and_opens_user(
    logged_in: TestClient, repository: Repository
) -> None:
    _seed(repository)
    page = logged_in.get("/admin/users?page=2")
    done = logged_in.post(
        "/admin/users/must-change",
        data={
            "csrf_token": csrf_from(page.text),
            "username": "nutzer25",
            "required": "1",
            "list_q": "",
            "list_page": "2",
        },
        follow_redirects=False,
    )
    assert done.status_code == 303
    location = done.headers["location"]
    assert "page=2" in location
    assert "open=nutzer25" in location
    back = logged_in.get(location).text
    assert '<details class="user-item" open>' in back
    assert "muss Passwort ändern" in back


def test_search_text_is_escaped(logged_in: TestClient) -> None:
    page = logged_in.get("/admin/users?q=%3Cscript%3E").text
    assert "<script>" not in page.split("<main", 1)[1]
