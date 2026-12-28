"""Seit 3.57.0: Merge Requests als Ziel ``#git/mr/…``; Merge Requests und Stände zählen als
Rückverweis; SAP-Systeme und Schwachstellen als Ziele."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.db import utc_now
from infraportal.git.repository import GitRepository
from infraportal.git.web.app import create_app as create_git_app
from infraportal.repository import ROLE_USER
from infraportal.tasklinks import COMMIT_LABEL, mentions, parse_git

from ..tasks.helpers import add_task, as_user
from ..tasks.test_verweise import world  # noqa: F401 - Fixture
from .test_aufgaben import NAME, _repo


def _upload(client: TestClient, token: str, repos: GitRepository, name: str, comment: str) -> str:
    head = repos.by_name(NAME)
    assert head is not None
    files = [("files", (name, b"x\n", "application/octet-stream"))]
    data = {"csrf_token": token, "comment": comment, "folder": "", "expected": head.head}
    answer = client.post(f"/git/r/{NAME}/upload", data=data, files=files, follow_redirects=False)
    assert answer.status_code == 303
    after = repos.by_name(NAME)
    assert after is not None
    return after.head


def test_kurze_verweise_zaehlen_nur_in_git() -> None:
    assert [ref.token for ref in parse_git("Behebt #12 und #git/mr/3")] == [
        "#tasks/12",
        "#git/mr/3",
    ]


def test_merge_request_als_ziel_und_rueckverweis(world) -> None:  # noqa: F811
    client, w, ids = world
    token = as_user(client, "anna")
    _repo(client, token, "Start")
    repos = GitRepository(w.database)
    found = repos.by_name(NAME)
    assert found is not None
    task = add_task(w, "Skript prüfen")
    number = repos.create_mr(found.id, "feature", "Neu", f"Behebt #{task}", "anna", utc_now())
    mr = repos.mr(found.id, number)
    assert mr is not None
    repos.add_mr_comment(mr.id, "anna", f"läuft auf #systems/{ids['srv-app01']}", utc_now())
    mr_href = f"/git/r/{NAME}/merge_requests/{number}"

    # #12 allein in der Beschreibung zählt (Text der Anwendung Git).
    page = client.get(f"/tasks/{task}").text
    assert "Weitere Einträge, die hierauf verweisen" in page
    assert f'<a href="{mr_href}">{NAME} !1 Neu</a>' in page
    # Kommentare zählen auch.
    assert f'href="{mr_href}"' in client.get(f"/systems/systems/{ids['srv-app01']}").text

    # Eine Aufgabe verweist auf den Merge Request: Link mit Namen und Abschnitt auf seiner Seite.
    other = add_task(w, "Review", description=f"siehe #git/mr/{mr.id}")
    assert f'href="{mr_href}"' in client.get(f"/tasks/{other}").text
    mr_page = client.get(mr_href).text
    assert "Aufgaben, die hierauf verweisen" in mr_page
    assert f'href="/tasks/{other}"' in mr_page
    assert f'href="/tasks/new?ref=git/mr/{mr.id}"' in mr_page
    assert 'data-ref-targets data-url="/refs"' in mr_page
    assert "#git/mr/" in mr_page

    # Vorschläge beim Tippen.
    items = client.get("/refs", params={"target": "git/mr", "q": "neu"}).json()["items"]
    assert [item["token"] for item in items] == [f"#git/mr/{mr.id}"]

    # fritz darf Git nicht öffnen: kein Link, kein Rückverweis.
    as_user(client, "fritz")
    page = client.get(f"/tasks/{task}").text
    assert mr_href not in page


def test_staende_zaehlen_beim_speichern_und_beim_start(world) -> None:  # noqa: F811
    client, w, _ = world
    token = as_user(client, "anna")
    _repo(client, token, "Start")
    repos = GitRepository(w.database)
    task = add_task(w, "Platte tauschen")
    sha = _upload(client, token, repos, "b.ps1", f"Fix #tasks/{task}")
    _upload(client, token, repos, "c.ps1", f"nur #{task} allein")
    commit_href = f"/git/r/{NAME}/commit/{sha}"

    page = client.get(f"/tasks/{task}").text
    assert f"{COMMIT_LABEL}:" in page
    assert page.count(f"/git/r/{NAME}/commit/") == 1
    assert f'href="{commit_href}"' in page
    # Die erste Zeile zeigt den Namen statt des Verweises.
    assert f"{sha[:8]} Fix Platte tauschen</a>" in page
    assert f"Fix #tasks/{task}</a>" not in page

    # Repositories von vor 3.57.0: Beim Start wird der Verlauf einmal ganz gelesen.
    with w.database.transaction() as conn:
        conn.execute("DELETE FROM git_commit_refs")
        conn.execute("DELETE FROM git_commit_indexed")
    found = mentions(w.database, [("tasks", task)], lambda app: True)
    assert [item.label for item in found] == []
    create_git_app(w.settings, w.database).state.index_commits()
    found = mentions(w.database, [("tasks", task)], lambda app: True)
    assert [(item.label, item.href) for item in found] == [(COMMIT_LABEL, commit_href)]
    assert repos.unindexed_ids() == []


def test_sap_und_schwachstellen_als_ziele(world) -> None:  # noqa: F811
    client, w, ids = world
    for app in ("sap", "vulnerabilities"):
        w.users.set_app_role("anna", app, ROLE_USER)
    with w.database.transaction() as conn:
        sap = conn.execute(
            "INSERT INTO sap_systems (sid, description, team, created_at)"
            " VALUES ('ABC', 'Produktion', 'Betrieb', '2026-12-01T00:00:00Z')"
        ).lastrowid
        host = conn.execute(
            "INSERT INTO vuln_hosts (key, name, ip) VALUES ('h1', 'web01', '10.0.0.1')"
        ).lastrowid
        conn.execute(
            "INSERT INTO vuln_plugins (plugin_id, name, severity) VALUES (156032, 'Log4Shell', 4)"
        )
        conn.execute(
            "UPDATE licenses SET note = ? WHERE id = ?",
            (
                f"#sap/{sap}, #vulnerabilities/hosts/{host}, #vulnerabilities/plugins/156032",
                ids["license"],
            ),
        )
    as_user(client, "anna")
    form = client.get(f"/licenses/licenses/{ids['license']}").text
    mentioned = form[form.index('class="ref-mentions') :]
    mentioned = mentioned[: mentioned.index("</p>")]
    assert 'href="/sap/systems/ABC"' in mentioned
    assert f'href="/vulnerabilities/hosts/{host}"' in mentioned
    assert 'href="/vulnerabilities/plugins/156032"' in mentioned
    assert [name for name in (">ABC<", ">web01<", ">Log4Shell<") if name in mentioned] == [
        ">ABC<",
        ">web01<",
        ">Log4Shell<",
    ]
    for page in (
        "/sap/systems/ABC",
        f"/vulnerabilities/hosts/{host}",
        "/vulnerabilities/plugins/156032",
    ):
        text = client.get(page).text
        assert "Weitere Einträge, die hierauf verweisen" in text, page
        assert "Editor Pro</a>" in text, page

    tokens = {
        target: [
            item["token"]
            for item in client.get("/refs", params={"target": target, "q": q}).json()["items"]
        ]
        for target, q in (
            ("sap", "abc"),
            ("vulnerabilities/hosts", "web01"),
            ("vulnerabilities/plugins", "log4"),
        )
    }
    assert tokens == {
        "sap": [f"#sap/{sap}"],
        "vulnerabilities/hosts": [f"#vulnerabilities/hosts/{host}"],
        "vulnerabilities/plugins": ["#vulnerabilities/plugins/156032"],
    }
