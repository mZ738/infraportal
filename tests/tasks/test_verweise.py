"""Seit 3.47.0: Aufgaben, Stufe 3 - ``#``-Verweise, Vorschläge und die Rückrichtung.

„Verweise per #“: Link mit dem Namen des Eintrags; wer die Ziel-Anwendung
nicht öffnen darf, wessen Sachgebiet den Eintrag verbirgt oder wenn es ihn nicht mehr gibt, sieht
nur den Text, ohne Namen und ohne Link.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.repository import ROLE_USER, ROLE_VIEWER
from infraportal.tasklinks import TARGETS, Ref, RefNames, parse, ref_from

from ..conftest import base_env, make_client, only_apps
from ..kern.test_suche import insert
from .helpers import OTHER, World, add_task, as_user, build_world, task_form

NOW = "2026-12-01T08:00:00Z"
ALL = ("tasks", "systems", "firewall", "certmanager", "licenses", "software", "git")


def fill(world: World) -> dict[str, int]:
    """Einträge der anderen Anwendungen: Betrieb (srv-app01 …) und Netz (srv-net01 …)."""
    ids: dict[str, int] = {}
    with world.database.transaction() as conn:
        for name, team in (("srv-app01", "Betrieb"), ("srv-net01", "Netz")):
            system = insert(
                conn,
                "systems",
                name=name,
                fqdn=f"{name}.firma.example",
                first_report_at=NOW,
                last_report_at=NOW,
            )
            server = insert(
                conn,
                "servers",
                name=name,
                team=team,
                system_id=system,
                created_at=NOW,
                updated_at=NOW,
            )
            ids[name] = system
            ids[f"fw-{name}"] = server
            insert(
                conn,
                "server_addresses",
                server_id=server,
                position=0,
                ip_address=f"10.0.10.{server}",
            )
        ids["rule"] = insert(
            conn,
            "firewall_rules",
            server_id=ids["fw-srv-app01"],
            server_role="source",
            peer="10.0.20.7",
            protocol="tcp",
            ports="443",
            port_first=443,
            created_at=NOW,
            updated_at=NOW,
        )
        ids["cert"] = insert(
            conn,
            "certificates",
            fingerprint_sha256="ab" * 32,
            common_name="portal.firma.example",
            subject="CN=portal.firma.example",
            issuer="CN=Beispiel CA",
            serial_number="0A1B",
            not_before=NOW,
            not_after="2027-03-01T00:00:00Z",
            pem="-",
            subject_alt_names_json="[]",
            key_usage_json="[]",
            extended_key_usage_json="[]",
            team="Betrieb",
            created_at=NOW,
            updated_at=NOW,
        )
        ids["license"] = insert(
            conn,
            "licenses",
            product="Editor Pro",
            vendor="Beispiel GmbH",
            team="Betrieb",
            tenants="Mandant A",
            license_number="LIZ-4711",
            ends_on="2027-06-30",
            created_at=NOW,
            updated_at=NOW,
        )
        ids["license-netz"] = insert(
            conn, "licenses", product="Netzplaner", team="Netz", created_at=NOW, updated_at=NOW
        )
        ids["pool"] = insert(
            conn,
            "license_pools",
            name="Pool Editor",
            team="Betrieb",
            created_at=NOW,
            updated_at=NOW,
        )
        ids["credential"] = insert(
            conn,
            "credentials",
            name="svc-backup",
            service="Sicherung",
            owner="Team Betrieb",
            team="Betrieb",
            created_at=NOW,
            updated_at=NOW,
        )
        ids["product"] = insert(
            conn, "software_products", name="Packer", folder="x", team="Betrieb", created_at=NOW
        )
        # Seit 3.56.0: ein Git-Repository (nur die Zeile; die Seite braucht auch den Ordner).
        ids["git"] = insert(conn, "git_repos", name="skripte", team="Betrieb", created_at=NOW)
    return ids


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World, dict[str, int]]]:
    """anna: Benutzer in allen Anwendungen; bert: Nur-Lesen, nur Aufgaben, Betrieb; carla:
    Benutzer in allen Anwendungen, eingeschränkt auf Netz; fritz: Nur-Lesen in Aufgaben und
    Benutzer in Server / Systeme, Betrieb."""
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        w = build_world(settings)
        for name in ("anna", "carla"):
            for app in ALL:
                w.users.set_app_role(name, app, ROLE_USER)
        fritz = w.users.create_user("fritz", OTHER, ROLE_VIEWER, apps=["tasks"])
        w.users.record_login(fritz)
        w.users.set_app_role("fritz", "systems", ROLE_USER)
        w.users.set_teams("fritz", ("Betrieb",), restricted=True)
        w.ids["fritz"] = fritz.id
        yield client, w, fill(w)


# --- Lesen und Darstellen -----------------------------------------------------------------------


def test_tokens_are_found_and_normalised() -> None:
    text = (
        "Bitte #systems/12 und #systems/systems/12 prüfen, dazu (#firewall/rules/3), "
        "#certmanager/certificates/7. und #tasks/5\n#licenses/credentials/9"
    )
    assert parse(text) == [
        Ref("systems", 12),
        Ref("firewall/rules", 3),
        Ref("certmanager/certificates", 7),
        Ref("tasks", 5),
        Ref("licenses/credentials", 9),
    ]
    assert parse("a", "#tasks/1", "#tasks/1 #tasks/2") == [Ref("tasks", 1), Ref("tasks", 2)]
    # Kein Verweis: mitten im Wort, in einer Adresse, unbekannte Art, ohne oder mit zu langer
    # Nummer, mit weiterem Pfad.
    for text in (
        "abc#systems/12",
        "https://portal.example.test/seite#systems/12",
        "#unbekannt/12",
        "#systems/",
        "#systems/12345678901",
        "#systems/12/edit",
        "#systems/12a",
        "##systems/12",
        "&#systems/12",
        "#Systems/12",
    ):
        assert parse(text) == [], text
    assert ref_from("systems/12") == Ref("systems", 12)
    assert ref_from("#firewall/servers/3") == Ref("firewall/servers", 3)
    for wrong in ("", "systems", "systems/x", "systems/1 #tasks/2", "<b>", "../admin"):
        assert ref_from(wrong) is None, wrong
    assert {target.prefix for target in TARGETS} >= {
        "systems",
        "certmanager/certificates",
        "licenses/licenses",
        "licenses/credentials",
        "firewall/servers",
        "firewall/rules",
        "tasks",
    }


def test_rendering_escapes_first_and_links_only_what_is_resolved(world) -> None:
    _, w, ids = world
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE systems SET name = ? WHERE id = ?", ('x"><img src=x>', ids["srv-net01"])
        )
    names = RefNames(w.database, lambda app: app == "systems")
    text = (
        f"<script>alert(1)</script> #systems/{ids['srv-app01']} & "
        f"#systems/{ids['srv-net01']} #systems/999 #firewall/servers/1 "
        '<a href="javascript:x">#tasks/1</a>'
    )
    html = str(names.html(text))
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert (
        f'<a class="task-ref" href="/systems/systems/{ids["srv-app01"]}"'
        f' title="Server #systems/{ids["srv-app01"]}">srv-app01</a>' in html
    )
    # Der Name aus der Datenbank ist maskiert, auch im Link.
    assert "<img" not in html
    assert "x&#34;&gt;&lt;img src=x&gt;</a>" in html
    # Unbekannt, andere Anwendung, eingebettetes HTML: nur Text.
    assert "#systems/999" in html
    assert "#firewall/servers/1" in html
    assert "/firewall/" not in html
    assert "&lt;a href=&#34;javascript:x&#34;&gt;#tasks/1&lt;/a&gt;" in html
    assert html.count("<a ") == 2
    assert names.plain(f"Zu #systems/{ids['srv-app01']} und #systems/999") == (
        "Zu srv-app01 und #systems/999"
    )


def test_every_target_resolves_to_its_page(world) -> None:
    _, w, ids = world
    own = add_task(w, "Andere Aufgabe")
    with w.database.transaction() as conn:
        # Seit 3.52.0: ein Dokument der Anwendung Dokumentation.
        doc = conn.execute(
            "INSERT INTO docs (team, path, title, created_at, updated_at) VALUES ('Betrieb',"
            " 'Betrieb/Wiederanlauf.md', 'Wiederanlauf', '2026-12-09T00:00:00Z',"
            " '2026-12-09T00:00:00Z')"
        ).lastrowid
        # Seit 3.57.0: Merge Request, SAP-System, Host und Schwachstelle.
        mr = conn.execute(
            "INSERT INTO git_merge_requests (repo_id, number, source, title, author, created_at,"
            " updated_at) VALUES (?, 2, 'feature', 'Neu', 'anna', '2026-12-10T00:00:00Z',"
            " '2026-12-10T00:00:00Z')",
            (ids["git"],),
        ).lastrowid
        sap = conn.execute(
            "INSERT INTO sap_systems (sid, team, created_at) VALUES ('ABC', 'Betrieb',"
            " '2026-12-10T00:00:00Z')"
        ).lastrowid
        host = conn.execute(
            "INSERT INTO vuln_hosts (key, name, dns_name, ip) VALUES ('h1', '', 'web01.firma',"
            " '10.0.0.1')"
        ).lastrowid
        conn.execute(
            "INSERT INTO vuln_plugins (plugin_id, name, severity) VALUES (156032, 'Log4Shell', 4)"
        )
        file = conn.execute(
            "INSERT INTO git_files (repo_id, path, blob) VALUES (?, 'ablage/backup.ps1', 'ab')",
            (ids["git"],),
        ).lastrowid
    names = RefNames(w.database, lambda app: True)
    wanted = {
        Ref("docs", int(doc or 0)): ("Wiederanlauf", f"/docs/{doc}"),
        Ref("systems", ids["srv-app01"]): ("srv-app01", f"/systems/systems/{ids['srv-app01']}"),
        Ref("certmanager/certificates", ids["cert"]): (
            "portal.firma.example",
            f"/certmanager/certificates/{ids['cert']}",
        ),
        Ref("licenses/licenses", ids["license"]): (
            "Editor Pro",
            f"/licenses/licenses/{ids['license']}",
        ),
        Ref("licenses/pools", ids["pool"]): ("Pool Editor", f"/licenses/pools/{ids['pool']}"),
        Ref("licenses/credentials", ids["credential"]): (
            "svc-backup",
            f"/licenses/credentials/{ids['credential']}",
        ),
        Ref("firewall/servers", ids["fw-srv-app01"]): (
            "srv-app01",
            f"/firewall/servers/{ids['fw-srv-app01']}",
        ),
        Ref("firewall/rules", ids["rule"]): (
            "srv-app01 ↔ 10.0.20.7 (tcp 443)",
            f"/firewall/servers/{ids['fw-srv-app01']}#rules",
        ),
        Ref("software/products", ids["product"]): (
            "Packer",
            f"/software/products/{ids['product']}",
        ),
        Ref("tasks", own): ("Andere Aufgabe", f"/tasks/{own}"),
        Ref("git", ids["git"]): ("skripte", "/git/r/skripte/"),
        Ref("git/files", int(file or 0)): ("skripte/ablage/backup.ps1", f"/git/files/{file}"),
        Ref("git/mr", int(mr or 0)): ("skripte !2 Neu", "/git/r/skripte/merge_requests/2"),
        Ref("sap", int(sap or 0)): ("ABC", "/sap/systems/ABC"),
        Ref("vulnerabilities/hosts", int(host or 0)): (
            "web01.firma",
            f"/vulnerabilities/hosts/{host}",
        ),
        Ref("vulnerabilities/plugins", 156032): ("Log4Shell", "/vulnerabilities/plugins/156032"),
    }
    found = names.lookup(wanted)
    assert {ref: (item.name, item.href) for ref, item in found.items()} == wanted
    # Die Ziele in Monitoring, AD-Gruppen-Wächter, AD-Berechtigungen und SAP Package
    # Bereitstellung prüft tests/kern/test_suche_verweise_inseln.py.
    elsewhere = {"monitoring/push", "adwatch/gruppen", "adperm/groups", "sappackages"}
    assert {ref.prefix for ref in wanted} | elsewhere == {t.prefix for t in TARGETS}


def test_a_referenced_task_shows_names_in_its_title_by_the_same_rules(world) -> None:
    """Der Titel einer verwiesenen Aufgabe kann selbst verweisen: Namen nur nach den Regeln des
    Lesers, eine Ebene tief, und zwei Aufgaben, die aufeinander zeigen, laufen nicht im Kreis."""
    _, w, ids = world
    first = add_task(w, f"Patchen von #systems/{ids['srv-app01']} planen")
    second = add_task(w, f"Folgt auf #tasks/{first}")
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET title = ? WHERE id = ?",
            (f"Patchen von #systems/{ids['srv-app01']} nach #tasks/{second}", first),
        )
    everything = RefNames(w.database, lambda app: True)
    html = str(everything.html(f"Siehe #tasks/{first}"))
    assert f">Patchen von srv-app01 nach #tasks/{second}</a>" in html
    assert everything.plain(f"#tasks/{second}") == f"Folgt auf #tasks/{first}"
    only_tasks = RefNames(w.database, lambda app: app == "tasks")
    html = str(only_tasks.html(f"Siehe #tasks/{first}"))
    assert "srv-app01" not in html
    assert f">Patchen von #systems/{ids['srv-app01']} nach #tasks/{second}</a>" in html


def test_task_page_shows_names_only_to_those_who_may_see_the_entry(world) -> None:
    client, w, ids = world
    text = (
        f"Server #systems/{ids['srv-app01']}, Lizenz #licenses/licenses/{ids['license']}, "
        f"weg #systems/4711, fremd #systems/{ids['srv-net01']}"
    )
    task = add_task(
        w, f"Zertifikat #certmanager/certificates/{ids['cert']} tauschen", description=text
    )
    w.tasks.add_comment(
        task,
        author_id=w.ids["anna"],
        author_name="anna",
        text=f"Regel #firewall/rules/{ids['rule']} <b>prüfen</b>",
        now=utc_now(),
    )
    # anna darf alles öffnen und ist nicht eingeschränkt.
    as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    assert f'href="/systems/systems/{ids["srv-app01"]}"' in page
    assert ">srv-app01</a>" in page
    assert ">Editor Pro</a>" in page
    assert ">portal.firma.example</a>" in page
    assert ">srv-net01</a>" in page
    assert "#systems/4711" in page
    assert "srv-app01 ↔ 10.0.20.7 (tcp 443)</a>" in page
    assert "&lt;b&gt;prüfen&lt;/b&gt;" in page
    assert "<title>Zertifikat portal.firma.example tauschen" in page
    # Karten und Listen: der Name als Text, kein Link im Link.
    board = client.get("/tasks/board?team=Betrieb").text
    assert f'<a href="/tasks/{task}">Zertifikat portal.firma.example tauschen</a>' in board

    # bert darf nur Aufgaben öffnen: überall nur der Text, kein Name, kein Link.
    as_user(client, "bert")
    page = client.get(f"/tasks/{task}").text
    for hidden in ("srv-app01", "Editor Pro", "portal.firma.example", "10.0.20.7", "task-ref"):
        assert hidden not in page, hidden
    assert f"#systems/{ids['srv-app01']}" in page
    assert f"#certmanager/certificates/{ids['cert']} tauschen" in page
    board = client.get("/tasks/board?team=Betrieb").text
    assert "portal.firma.example" not in board

    # fritz darf Server / Systeme öffnen, sein Sachgebiet ist Betrieb: srv-net01 bleibt Text.
    as_user(client, "fritz")
    page = client.get(f"/tasks/{task}").text
    assert ">srv-app01</a>" in page
    assert "srv-net01" not in page
    assert f"#systems/{ids['srv-net01']}" in page
    assert "Editor Pro" not in page

    # Eintrag gelöscht: wieder nur der Text.
    with w.database.transaction() as conn:
        conn.execute("DELETE FROM licenses WHERE id = ?", (ids["license"],))
    as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    assert "Editor Pro" not in page
    assert f"#licenses/licenses/{ids['license']}" in page


def test_a_disabled_app_hides_the_names(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), **only_apps("tasks", "firewall")})
    with make_client(settings) as client:
        w = build_world(settings)
        ids = fill(w)
        task = add_task(
            w, f"Zu #systems/{ids['srv-app01']} und #firewall/servers/{ids['fw-srv-app01']}"
        )
        as_user(client, "admin")
        page = client.get(f"/tasks/{task}").text
        assert f"#systems/{ids['srv-app01']}" in page
        assert f'href="/firewall/servers/{ids["fw-srv-app01"]}"' in page
        form = client.get("/tasks/new").text
        assert 'data-prefix="firewall/servers"' in form
        assert 'data-prefix="systems"' not in form
        assert client.get("/refs", params={"target": "systems"}).status_code == 404


# --- Vorschläge ---------------------------------------------------------------------------------


def test_form_offers_only_permitted_apps_and_loads_the_script(world) -> None:
    client, w, _ = world
    as_user(client, "anna")
    form = client.get("/tasks/new").text
    for prefix in ("systems", "certmanager/certificates", "licenses/licenses", "tasks"):
        assert f'data-prefix="{prefix}"' in form, prefix
    assert 'data-ref-targets data-url="/refs"' in form
    assert form.count(" data-refs") == 2
    assert '<script src="/-/static/refs.js?v=' in form
    assert "<script>" not in form
    # Kein Skript in der Seite; die Datei wird ausgeliefert.
    assert client.get("/-/static/refs.js").status_code == 200
    # bert: Nur-Lesen, nur Aufgaben. An seiner Aufgabe darf er kommentieren, mit Vorschlägen
    # nur für Aufgaben.
    own = add_task(w, "Für bert", assignee_id=w.ids["bert"])
    as_user(client, "bert")
    page = client.get(f"/tasks/{own}").text
    assert 'data-prefix="tasks"' in page
    assert 'data-prefix="systems"' not in page
    assert "refs.js" in page
    # An einer fremden Aufgabe gibt es kein Kommentarfeld und kein Skript.
    foreign = add_task(w, "Nicht für bert")
    assert "refs.js" not in client.get(f"/tasks/{foreign}").text


def test_suggestions_follow_rights_and_team(world) -> None:
    client, w, ids = world
    assert client.get("/refs?target=systems", follow_redirects=False).status_code in (
        303,
        307,
    )
    as_user(client, "anna")
    answer = client.get("/refs", params={"target": "systems", "q": "srv"})
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("application/json")
    assert answer.json() == {
        "items": [
            {
                "token": f"#systems/{ids['srv-app01']}",
                "title": "srv-app01",
                "detail": "srv-app01.firma.example",
            },
            {
                "token": f"#systems/{ids['srv-net01']}",
                "title": "srv-net01",
                "detail": "srv-net01.firma.example",
            },
        ],
        "more": False,
    }
    # Ohne Eingabe die ersten Einträge; je Art nur die eigene (Lizenz, nicht Zugang oder Pool).
    tokens = [
        item["token"] for item in client.get("/refs?target=licenses/licenses").json()["items"]
    ]
    assert tokens == [
        f"#licenses/licenses/{ids['license']}",
        f"#licenses/licenses/{ids['license-netz']}",
    ]
    rule = client.get("/refs", params={"target": "firewall/rules", "q": "10.0.20.7"}).json()
    assert [item["token"] for item in rule["items"]] == [f"#firewall/rules/{ids['rule']}"]
    own = add_task(w, "Zertifikat erneuern")
    tasks = client.get("/refs", params={"target": "tasks", "q": "zertifikat"}).json()
    assert tasks["items"][0]["token"] == f"#tasks/{own}"
    # Unbekannte Art und Platzhalter der Suche.
    assert client.get("/refs", params={"target": "nirgends"}).status_code == 404
    assert client.get("/refs").status_code == 404
    assert client.get("/refs", params={"target": "systems", "q": "%"}).json()["items"] == []

    # carla: eingeschränkt auf Netz.
    as_user(client, "carla")
    found = client.get("/refs", params={"target": "systems", "q": "srv"}).json()["items"]
    assert [item["title"] for item in found] == ["srv-net01"]
    found = client.get("/refs", params={"target": "licenses/licenses"}).json()["items"]
    assert [item["title"] for item in found] == ["Netzplaner"]
    assert client.get("/refs", params={"target": "tasks"}).json()["items"] == []

    # bert: Nur-Lesen in Aufgaben, keine andere Anwendung.
    as_user(client, "bert")
    assert client.get("/refs", params={"target": "systems", "q": "srv"}).status_code == 404
    answer = client.get("/refs", params={"target": "tasks", "q": "zertifikat"})
    assert [item["token"] for item in answer.json()["items"]] == [f"#tasks/{own}"]

    # fritz: Server / Systeme ja, aber nur Betrieb.
    as_user(client, "fritz")
    found = client.get("/refs", params={"target": "systems", "q": "srv"}).json()["items"]
    assert [item["title"] for item in found] == ["srv-app01"]
    assert client.get("/refs", params={"target": "licenses/licenses"}).status_code == 404


def test_search_and_suggestions_show_task_titles_with_names_by_the_readers_rights(world) -> None:
    """Treffer und Vorschläge der Art „Aufgabe“: Verweise im Titel als Namen, nur für den, der
    den Eintrag sehen darf; sonst bleibt der gespeicherte Text."""
    client, w, ids = world
    app, net = ids["srv-app01"], ids["srv-net01"]
    add_task(w, f"Patchen #systems/{app}")
    add_task(w, f"Umzug nach #systems/{net}")

    def titles(query: str) -> list[str]:
        found = client.get("/refs", params={"target": "tasks", "q": query}).json()
        return [item["title"] for item in found["items"]]

    def search(query: str) -> str:
        answer = client.get("/search", params={"q": query})
        assert answer.status_code == 200
        return answer.text

    as_user(client, "anna")
    assert titles("Patchen") == ["Patchen srv-app01"]
    assert titles("Umzug") == ["Umzug nach srv-net01"]
    page = search("Patchen")
    assert ">Patchen srv-app01<" in page
    assert f"#systems/{app}" not in page
    # bert darf Server / Systeme nicht öffnen: kein Name.
    as_user(client, "bert")
    assert titles("Patchen") == [f"Patchen #systems/{app}"]
    page = search("Patchen")
    assert f">Patchen #systems/{app}<" in page
    assert "srv-app01" not in page
    # fritz darf Server / Systeme, aber nur Betrieb: den fremden Server sieht er nicht.
    as_user(client, "fritz")
    assert titles("Patchen") == ["Patchen srv-app01"]
    assert titles("Umzug") == [f"Umzug nach #systems/{net}"]
    page = search("Umzug")
    assert f">Umzug nach #systems/{net}<" in page
    assert "srv-net01" not in page


# --- Rückrichtung -------------------------------------------------------------------------------


def links(world: World) -> list[tuple[int, str, int]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT task_id, kind, target_id FROM task_links ORDER BY task_id, kind, target_id"
        ).fetchall()


def test_links_follow_title_description_and_comments(world) -> None:
    client, w, _ = world
    token = as_user(client, "anna")
    answer = client.post(
        "/tasks/new",
        data=task_form(token, title="Prüfen #systems/1", description="#systems/1 und #tasks/9"),
        follow_redirects=False,
    )
    task = int(answer.headers["location"].split("/")[-1].split("?")[0])
    assert links(w) == [(task, "systems", 1), (task, "tasks", 9)]
    client.post(
        f"/tasks/{task}/comments", data={"csrf_token": token, "text": "#firewall/rules/3 auch"}
    )
    assert links(w) == [(task, "firewall/rules", 3), (task, "systems", 1), (task, "tasks", 9)]
    client.post(
        f"/tasks/{task}/edit", data=task_form(token, title="Prüfen", description="#systems/2")
    )
    assert links(w) == [(task, "firewall/rules", 3), (task, "systems", 2)]
    comment = w.tasks.comments(task)[0].id
    client.post(f"/tasks/{task}/comments/{comment}/delete", data={"csrf_token": token})
    assert links(w) == [(task, "systems", 2)]
    client.post(f"/tasks/{task}/delete", data={"csrf_token": token})
    assert links(w) == []


def test_entry_pages_list_visible_tasks_and_offer_a_new_one(world) -> None:
    client, w, ids = world
    system = ids["srv-app01"]
    shown = add_task(w, "Platte tauschen", description=f"an #systems/{system}")
    add_task(w, "Im Netz geplant", team="Netz", description=f"#systems/{system}")
    add_task(w, "Ohne Bezug")
    add_task(w, "Regel prüfen", description=f"#firewall/rules/{ids['rule']}")
    named = add_task(
        w,
        f"Zertifikat #certmanager/certificates/{ids['cert']} tauschen",
        description=f"#systems/{system}",
    )
    pages = {
        f"/systems/systems/{system}": f"systems/{system}",
        f"/certmanager/certificates/{ids['cert']}": f"certmanager/certificates/{ids['cert']}",
        f"/licenses/licenses/{ids['license']}": f"licenses/licenses/{ids['license']}",
        f"/licenses/credentials/{ids['credential']}": f"licenses/credentials/{ids['credential']}",
        f"/licenses/pools/{ids['pool']}": f"licenses/pools/{ids['pool']}",
        f"/firewall/servers/{ids['fw-srv-app01']}": f"firewall/servers/{ids['fw-srv-app01']}",
        f"/software/products/{ids['product']}": f"software/products/{ids['product']}",
    }
    as_user(client, "anna")
    for path, ref in pages.items():
        page = client.get(path)
        assert page.status_code == 200, path
        assert "Aufgaben, die hierauf verweisen" in page.text, path
        assert f'href="/tasks/new?ref={ref}"' in page.text, path
    page = client.get(f"/systems/systems/{system}").text
    assert f'<a href="/tasks/{shown}">Platte tauschen</a>' in page
    assert "Im Netz geplant" in page
    assert "Ohne Bezug" not in page
    # Verweise im Titel als Namen, nach den Rechten des Lesers.
    assert f'<a href="/tasks/{named}">Zertifikat portal.firma.example tauschen</a>' in page
    # Seit 4.2.0 mit der Nummer der Aufgabe dahinter.
    assert f'<span aria-hidden="true">#{named}</span> · ' in page
    # Die Seite des Firewall-Servers zeigt auch Aufgaben zu seinen Regeln.
    assert "Regel prüfen" in client.get(f"/firewall/servers/{ids['fw-srv-app01']}").text
    assert "Keine Aufgabe verweist" in client.get(f"/licenses/pools/{ids['pool']}").text

    # fritz: Nur-Lesen in Aufgaben, Betrieb: sieht die Aufgabe aus Betrieb, keinen Knopf.
    as_user(client, "fritz")
    page = client.get(f"/systems/systems/{system}").text
    assert "Platte tauschen" in page
    assert "Im Netz geplant" not in page
    assert "/tasks/new?ref=" not in page
    # Das Zertifikatsinventar darf fritz nicht öffnen: kein Name, nur der Verweis als Text.
    assert "portal.firma.example" not in page
    assert f"Zertifikat #certmanager/certificates/{ids['cert']} tauschen</a>" in page

    # Ohne Zugriff auf Aufgaben gibt es den Abschnitt nicht.
    w.users.set_app_role("fritz", "tasks", "none")
    as_user(client, "fritz")
    page = client.get(f"/systems/systems/{system}").text
    assert "Aufgaben, die hierauf verweisen" not in page
    assert "Platte tauschen" not in page


def test_without_the_tasks_app_entry_pages_stay_as_they_were(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), **only_apps("systems", "firewall")})
    with make_client(settings) as client:
        w = build_world(settings)
        ids = fill(w)
        as_user(client, "admin")
        page = client.get(f"/systems/systems/{ids['srv-app01']}")
        assert page.status_code == 200
        assert "Aufgaben, die hierauf verweisen" not in page.text


def test_new_task_form_takes_the_reference_as_description(world) -> None:
    client, _, ids = world
    token = as_user(client, "anna")
    form = client.get(f"/tasks/new?ref=systems/{ids['srv-app01']}").text
    assert f">#systems/{ids['srv-app01']}</textarea>" in form
    # Nur ein gültiger Verweis kommt an; nichts anderes aus der Adresse.
    for wrong in ("<script>alert(1)</script>", "nirgends/1", "systems/1 und mehr", "systems/x"):
        page = client.get("/tasks/new", params={"ref": wrong})
        assert page.status_code == 200
        assert 'maxlength="4000" data-refs></textarea>' in page.text, wrong
    answer = client.post(
        "/tasks/new",
        data=task_form(token, description=f"#systems/{ids['srv-app01']}"),
        follow_redirects=False,
    )
    task = int(answer.headers["location"].split("/")[-1].split("?")[0])
    assert f'<a href="/tasks/{task}">' in client.get(f"/systems/systems/{ids['srv-app01']}").text
    # Nur-Lesen legt nichts an.
    as_user(client, "bert")
    assert client.get("/tasks/new?ref=systems/1").status_code == 403
