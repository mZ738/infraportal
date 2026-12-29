"""Suche und ``#``-Verweise für Monitoring, AD-Gruppen-Wächter, AD-Berechtigungen und SAP Package
Bereitstellung, dazu die Neuigkeiten in der Suche.

Je Art: Treffer, Recht an der Anwendung, Einschränkung nach Sachgebiet, der Verweis führt zur
Seite, und die Seite zeigt „Aufgaben, die hierauf verweisen“. Automic hat kein Objekt mit eigener
Nummer und ist deshalb nicht dabei (docs/automic.md).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.repository import ROLE_USER, ROLE_VIEWER
from infraportal.tasklinks import TARGETS, Ref, RefNames

from ..conftest import base_env, make_client
from ..tasks.helpers import OTHER, World, add_task, as_user, build_world
from .test_suche import insert

NOW = "2026-12-01T08:00:00Z"
APPS = ("monitoring", "adwatch", "adperm", "sappackages")
PREFIXES = ("monitoring/push", "adwatch/gruppen", "adperm/groups", "sappackages")


def fill(world: World) -> dict[str, int]:
    """Je Art ein Eintrag für Betrieb und einer für Netz; alle tragen „Quartal“ im Namen."""
    ids: dict[str, int] = {}
    ids["task"] = add_task(world, "Transport begleiten", team="Betrieb")
    with world.database.transaction() as conn:
        for team in ("Betrieb", "Netz"):
            key = team.lower()
            ids[f"push-{key}"] = insert(
                conn,
                "push_checks",
                name=f"sicherung-quartal-{key}",
                collector="skript-host",
                status="ok",
                team=team,
                reported_at=NOW,
                status_since=NOW,
                created_at=NOW,
            )
            ids[f"watch-{key}"] = insert(
                conn,
                "adwatch_groups",
                domain="firma.example",
                name=f"Gruppe-Quartal-{team}",
                team=team,
            )
        tenant = insert(conn, "ad_tenants", name="Mandant A", domain="firma.example")
        ids["tenant"] = tenant
        for team in ("Betrieb", "Netz"):
            key = team.lower()
            application = insert(
                conn, "ad_applications", tenant_id=tenant, name=f"Fachanwendung {team}", team=team
            )
            ids[f"application-{key}"] = application
            ids[f"group-{key}"] = insert(
                conn, "ad_groups", application_id=application, name=f"Gruppe-Antrag-Quartal-{team}"
            )
        for position, (key, name) in enumerate(
            (("hr", "SAP HR Support Packages"), ("fi", "SAP FI Support Packages")), start=2
        ):
            conn.execute("INSERT INTO sap_package_lists VALUES (?, ?, ?)", (key, name, position))
        # Ein Punkt hängt nur über seine Aufgabe an einem Sachgebiet (Fremdschlüssel task_id).
        ids["item-frei"] = insert(
            conn,
            "sap_package_items",
            checklist="hr",
            title="Quartal: Kernel tauschen",
            system="P01",
            tenants="Mandant A",
            status="offen",
            created_at=NOW,
            updated_at=NOW,
        )
        ids["item-betrieb"] = insert(
            conn,
            "sap_package_items",
            checklist="fi",
            title="Quartal: Transport einspielen",
            status="erledigt",
            task_id=ids["task"],
            created_at=NOW,
            updated_at=NOW,
        )
        for topic, title, published in (
            ("portal", "Quartal: Wartung am Wochenende", NOW),
            ("monitoring", "Quartal: neue Meldungen im Monitoring", NOW),
            ("adwatch", "Quartal: Wächter prüft häufiger", NOW),
            ("portal", "Quartal: noch nicht fertig", None),
        ):
            ids[title] = insert(
                conn,
                "news_posts",
                topic=topic,
                title=title,
                body="Text mit dem Wort Jahresplanung.",
                published_at=published,
                created_at=NOW,
                created_by="admin",
                updated_at=NOW,
                updated_by="admin",
            )
    return ids


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World, dict[str, int]]]:
    """anna: Benutzer in Aufgaben und den vier Anwendungen, nicht eingeschränkt; carla: ebenso,
    eingeschränkt auf Netz; bert: Nur-Lesen in Aufgaben, eingeschränkt auf Betrieb; gerd:
    Nur-Lesen, nur Monitoring."""
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        w = build_world(settings)
        for name in ("anna", "carla"):
            for app in APPS:
                w.users.set_app_role(name, app, ROLE_USER)
        gerd = w.users.create_user("gerd", OTHER, ROLE_VIEWER, apps=["monitoring"])
        w.users.record_login(gerd)
        yield client, w, fill(w)


def hits(client: TestClient, q: str = "quartal") -> str:
    return client.get("/search", params={"q": q}).text


def pages(ids: dict[str, int], team: str) -> dict[str, str]:
    """Verweis → Adresse, wie sie im HTML steht, für die Einträge eines Sachgebiets."""
    key = team.lower()
    order = (
        f"/adperm/?tenant={ids['tenant']}&amp;application={ids[f'application-{key}']}"
        f"&amp;group={ids[f'group-{key}']}"
    )
    return {
        f"monitoring/push/{ids[f'push-{key}']}": f"/monitoring/push/{ids[f'push-{key}']}",
        f"adwatch/gruppen/{ids[f'watch-{key}']}": f"/adwatch/gruppen/{ids[f'watch-{key}']}",
        f"adperm/groups/{ids[f'group-{key}']}": order,
    }


def test_every_new_kind_is_found_with_its_page(world) -> None:
    client, _, ids = world
    as_user(client, "anna")
    page = hits(client)
    for team in ("Betrieb", "Netz"):
        for href in pages(ids, team).values():
            assert f'href="{href}"' in page, href
    # Ein Punkt führt in seine Checkliste, die auch „Nur-Lesen“ sieht; ohne System mit „-“.
    assert f'href="/sappackages/?list=hr&amp;system=P01#punkt-{ids["item-frei"]}"' in page
    assert f'href="/sappackages/?list=fi&amp;system=-#punkt-{ids["item-betrieb"]}"' in page
    for kind in ("Gemeldete Prüfung", "Beobachtete Gruppe", "AD-Gruppe", "Punkt", "Beitrag"):
        assert f'<h3 class="search-kind">{kind}</h3>' in page, kind
    assert "skript-host · Betrieb" in page
    assert "firma.example · Netz" in page
    assert "Mandant A · Fachanwendung Betrieb" in page
    assert "SAP HR Support Packages · P01 · Offen" in page
    assert "SAP FI Support Packages · Erledigt" in page
    # Offene Punkte stehen vor erledigten.
    assert page.index("Quartal: Kernel tauschen") < page.index("Quartal: Transport einspielen")
    # Andere Spalten: meldendes Skript, Domäne, Applikation, Mandant des Punkts, System.
    assert f'href="/monitoring/push/{ids["push-netz"]}"' in hits(client, "skript-host netz")
    assert f'href="/adwatch/gruppen/{ids["watch-netz"]}"' in hits(client, "firma.example netz")
    assert "Gruppe-Antrag-Quartal-Netz" in hits(client, "Fachanwendung Netz")
    assert "Quartal: Kernel tauschen" in hits(client, "P01 mandant")
    # Die Startseite der Suche nennt die Anwendungen und die Neuigkeiten.
    empty = client.get("/search").text
    for title in ("Monitoring", "AD-Gruppen-Wächter", "SAP Package Bereitstellung", "Neuigkeiten"):
        assert title in empty, title


def test_hits_follow_the_right_to_open_the_app(world) -> None:
    client, w, ids = world
    as_user(client, "gerd")
    page = hits(client)
    assert f'href="/monitoring/push/{ids["push-betrieb"]}"' in page
    for hidden in ("/adwatch/", "/adperm/", "/sappackages/", "Gruppe-", "Kernel"):
        assert hidden not in page, hidden
    # Ohne die Anwendung bleibt nichts übrig (die Neuigkeiten zum Portal ausgenommen).
    w.users.set_app_role("gerd", "monitoring", "none")
    w.users.set_app_role("gerd", "tasks", ROLE_VIEWER)
    as_user(client, "gerd")
    page = hits(client)
    assert "/monitoring/push/" not in page
    assert "sicherung-quartal" not in page


def test_hits_follow_the_restriction_to_teams(world) -> None:
    client, _, ids = world
    as_user(client, "carla")
    page = hits(client)
    for href in pages(ids, "Netz").values():
        assert f'href="{href}"' in page, href
    for href in pages(ids, "Betrieb").values():
        assert f'href="{href}"' not in page, href
    for hidden in (
        "sicherung-quartal-betrieb",
        "Gruppe-Quartal-Betrieb",
        "Gruppe-Antrag-Quartal-Betrieb",
    ):
        assert hidden not in page, hidden
    # Punkte: der ohne Aufgabe ist für alle da, der an einer Aufgabe aus Betrieb nicht.
    assert "Quartal: Kernel tauschen" in page
    assert "Quartal: Transport einspielen" not in page


def test_references_resolve_by_right_and_team(world) -> None:
    client, w, ids = world
    assert set(PREFIXES) <= {target.prefix for target in TARGETS}
    wanted = {
        Ref("monitoring/push", ids["push-betrieb"]): (
            "sicherung-quartal-betrieb",
            f"/monitoring/push/{ids['push-betrieb']}",
            "Gemeldete Prüfung",
        ),
        Ref("adwatch/gruppen", ids["watch-betrieb"]): (
            "Gruppe-Quartal-Betrieb@firma.example",
            f"/adwatch/gruppen/{ids['watch-betrieb']}",
            "Beobachtete AD-Gruppe",
        ),
        Ref("adperm/groups", ids["group-betrieb"]): (
            "Gruppe-Antrag-Quartal-Betrieb",
            f"/adperm/?tenant={ids['tenant']}&application={ids['application-betrieb']}"
            f"&group={ids['group-betrieb']}",
            "AD-Gruppe (Berechtigungen)",
        ),
        Ref("sappackages", ids["item-frei"]): (
            "Quartal: Kernel tauschen",
            f"/sappackages/{ids['item-frei']}",
            "SAP-Package-Punkt",
        ),
    }
    found = RefNames(w.database, lambda app: True).lookup(wanted)
    assert {ref: (item.name, item.href, item.label) for ref, item in found.items()} == wanted
    # Ohne Recht an der Anwendung bleibt jeder Verweis Text.
    assert RefNames(w.database, lambda app: app == "tasks").lookup(wanted) == {}
    assert RefNames(w.database, lambda app: True).lookup([Ref("sappackages", 999)]) == {}

    text = " ".join(ref.token for ref in wanted) + f" #sappackages/{ids['item-betrieb']}"
    task = add_task(w, "Quartalsabschluss vorbereiten", team="Netz", description=text)
    # anna sieht alles als Link, auch das & der Adresse maskiert.
    as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    for ref, (name, href, label) in wanted.items():
        link = (
            f'<a class="task-ref" href="{href.replace("&", "&amp;")}"'
            f' title="{label} {ref.token}">{name}</a>'
        )
        assert link in page, ref
    assert f'href="/sappackages/{ids["item-betrieb"]}"' in page
    # carla (Netz) sieht die Einträge aus Betrieb nur als Text, den freien Punkt als Link.
    as_user(client, "carla")
    page = client.get(f"/tasks/{task}").text
    for ref, (_, href, _) in wanted.items():
        shown = f'href="{href.replace("&", "&amp;")}"' in page
        assert shown == (ref.prefix == "sappackages"), ref
        assert ref.token in page or shown, ref
    assert "sicherung-quartal-betrieb" not in page
    assert f'href="/sappackages/{ids["item-betrieb"]}"' not in page


def test_suggestions_offer_each_kind_by_right_and_team(world) -> None:
    client, _, ids = world
    as_user(client, "anna")
    expected = {
        "monitoring/push": [f"#monitoring/push/{ids[f'push-{t}']}" for t in ("betrieb", "netz")],
        "adwatch/gruppen": [f"#adwatch/gruppen/{ids[f'watch-{t}']}" for t in ("betrieb", "netz")],
        "adperm/groups": [f"#adperm/groups/{ids[f'group-{t}']}" for t in ("betrieb", "netz")],
        "sappackages": [f"#sappackages/{ids[key]}" for key in ("item-frei", "item-betrieb")],
    }
    for prefix, tokens in expected.items():
        answer = client.get("/refs", params={"target": prefix, "q": "quartal"})
        assert answer.status_code == 200, prefix
        assert [item["token"] for item in answer.json()["items"]] == tokens, prefix
    # Neuigkeiten sind kein Ziel eines Verweises.
    assert client.get("/refs", params={"target": "news"}).status_code == 404
    as_user(client, "carla")
    for prefix, tokens in expected.items():
        found = client.get("/refs", params={"target": prefix, "q": "quartal"}).json()["items"]
        last = tokens[0] if prefix == "sappackages" else tokens[1]
        assert [item["token"] for item in found] == [last], prefix
    # bert darf keine der vier Anwendungen öffnen.
    as_user(client, "bert")
    for prefix in expected:
        assert client.get("/refs", params={"target": prefix}).status_code == 404, prefix


def test_entry_pages_list_tasks_and_offer_a_new_one(world) -> None:
    client, w, ids = world
    entries = {
        f"/monitoring/push/{ids['push-netz']}": f"monitoring/push/{ids['push-netz']}",
        f"/adwatch/gruppen/{ids['watch-netz']}": f"adwatch/gruppen/{ids['watch-netz']}",
        (
            f"/adperm/?tenant={ids['tenant']}&application={ids['application-netz']}"
            f"&group={ids['group-netz']}"
        ): f"adperm/groups/{ids['group-netz']}",
        f"/sappackages/{ids['item-frei']}": f"sappackages/{ids['item-frei']}",
    }
    tasks = {
        ref: add_task(w, f"Klären {number}", team="Netz", description=f"siehe #{ref}")
        for number, ref in enumerate(entries.values())
    }
    hidden = add_task(w, "Nur in Betrieb", description=" ".join(f"#{ref}" for ref in tasks))
    for name in ("anna", "carla"):
        as_user(client, name)
        for path, ref in entries.items():
            page = client.get(path)
            assert page.status_code == 200, path
            assert "Aufgaben, die hierauf verweisen" in page.text, path
            assert f'href="/tasks/new?ref={ref}"' in page.text, path
            assert f'<a href="/tasks/{tasks[ref]}">Klären' in page.text, path
            # Die Aufgabe aus Betrieb sieht nur, wer nicht auf Netz eingeschränkt ist.
            assert (f'<a href="/tasks/{hidden}">' in page.text) == (name == "anna"), path
    # Das Formular der Aufgabe übernimmt den Verweis.
    ref = f"sappackages/{ids['item-frei']}"
    assert f">#{ref}</textarea>" in client.get("/tasks/new", params={"ref": ref}).text
    # Ohne Auswahl einer Gruppe zeigt das Auftragsformular keinen Abschnitt.
    assert "Aufgaben, die hierauf verweisen" not in client.get("/adperm/").text
    # Ohne Zugriff auf Aufgaben gibt es den Abschnitt nicht.
    w.users.set_app_role("carla", "tasks", "none")
    as_user(client, "carla")
    for path in entries:
        page = client.get(path)
        assert page.status_code == 200, path
        assert "Aufgaben, die hierauf verweisen" not in page.text, path


def test_news_are_found_as_far_as_the_reader_may_see_them(world) -> None:
    client, _, ids = world
    general = "Quartal: Wartung am Wochenende"
    monitoring = "Quartal: neue Meldungen im Monitoring"
    watch = "Quartal: Wächter prüft häufiger"
    draft = "Quartal: noch nicht fertig"
    # gerd: nur Monitoring. Beiträge zum Portal und zu seiner Anwendung, kein Entwurf.
    as_user(client, "gerd")
    page = hits(client)
    assert '<a href="/news">Neuigkeiten</a>' in page
    assert f'href="/news?thema=portal#beitrag-{ids[general]}"' in page
    assert f'href="/news?thema=monitoring#beitrag-{ids[monitoring]}"' in page
    assert "Portal allgemein · veröffentlicht 01.12.2026" in page
    assert "Monitoring · veröffentlicht 01.12.2026" in page
    assert watch not in page
    assert draft not in page
    # Auch der Text wird durchsucht, mit denselben Grenzen.
    page = hits(client, "jahresplanung")
    assert "2 Treffer" in page
    assert watch not in page
    # bert: keine der Anwendungen, also nur „Portal allgemein“.
    as_user(client, "bert")
    page = hits(client)
    assert general in page
    for other in (monitoring, watch, draft):
        assert other not in page, other
    # Admins sehen alles, auch den Entwurf.
    as_user(client, "admin")
    page = hits(client)
    for title in (general, monitoring, watch, draft):
        assert title in page, title
    assert "Portal allgemein · Entwurf" in page
    # Die Adresse des Treffers zeigt den Beitrag.
    news = client.get("/news", params={"thema": "monitoring"}).text
    assert f'id="beitrag-{ids[monitoring]}"' in news
