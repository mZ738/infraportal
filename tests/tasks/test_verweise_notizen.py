"""Seit 3.57.0: ``#``-Verweise in Notizen anderer Anwendungen und ihre Rückrichtung.

Notizen von Servern, Zertifikaten (auch Workflow), Lizenzen, Pools, Zugängen und Firewall
(Server, Netze, Zweck einer Regel) zeigen Verweise als Link; das Ziel listet sie unter „Weitere
Einträge, die hierauf verweisen“, nach den Rechten und dem Sachgebiet des Lesers.
"""

from __future__ import annotations

from infraportal.tasklinks import ACK_LABEL, Backlinks, Ref, mentions

from .helpers import as_user
from .test_verweise import world  # noqa: F401 - Fixture


def _note(w, table: str, row_id: int, column: str, text: str) -> None:
    with w.database.transaction() as conn:
        conn.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (text, row_id))  # noqa: S608


def test_server_notes_link_and_the_target_lists_the_server(world) -> None:  # noqa: F811
    client, w, ids = world
    cert = ids["cert"]
    _note(
        w,
        "servers",
        ids["fw-srv-app01"],
        "description",
        f"Zertifikat: #certmanager/certificates/{cert}",
    )
    as_user(client, "anna")
    page = client.get(f"/systems/systems/{ids['srv-app01']}").text
    assert f'href="/certmanager/certificates/{cert}"' in page
    assert ">portal.firma.example</a>" in page
    target = client.get(f"/certmanager/certificates/{cert}").text
    assert "Weitere Einträge, die hierauf verweisen" in target
    # Der Firewall-Server gehört zu einem Server der Anwendung Server / Systeme: Link dorthin.
    assert f'href="/systems/systems/{ids["srv-app01"]}">srv-app01</a>' in target


def test_numbers_do_not_match_by_prefix(world) -> None:  # noqa: F811
    client, w, ids = world
    cert = ids["cert"]
    _note(w, "licenses", ids["license"], "note", f"siehe #certmanager/certificates/{cert}0")
    as_user(client, "anna")
    assert "Weitere Einträge" not in client.get(f"/certmanager/certificates/{cert}").text
    _note(w, "licenses", ids["license"], "note", f"siehe #certmanager/certificates/{cert}.")
    assert "Editor Pro</a>" in client.get(f"/certmanager/certificates/{cert}").text


def test_rule_purpose_certificate_workflow_and_credentials_count(world) -> None:  # noqa: F811
    client, w, ids = world
    system = ids["srv-app01"]
    _note(w, "firewall_rules", ids["rule"], "description", f"für #systems/{system}")
    _note(w, "certificates", ids["cert"], "workflow", f"ausrollen auf #systems/systems/{system}")
    _note(w, "credentials", ids["credential"], "note", f"läuft auf #systems/{system}")
    as_user(client, "anna")
    page = client.get(f"/systems/systems/{system}").text
    assert "Firewall-Regel:" in page
    assert "Zertifikat:" in page
    assert "svc-backup</a>" in page
    rules = client.get(f"/firewall/servers/{ids['fw-srv-app01']}").text
    assert f'href="/systems/systems/{system}"' in rules


def test_other_teams_stay_hidden(world) -> None:  # noqa: F811
    client, w, ids = world
    net = ids["srv-net01"]
    # Eine Lizenz aus Betrieb nennt einen Server aus Netz.
    _note(w, "licenses", ids["license"], "note", f"auch #systems/{net}")
    as_user(client, "anna")
    assert "Editor Pro</a>" in client.get(f"/systems/systems/{net}").text
    as_user(client, "carla")
    page = client.get(f"/systems/systems/{net}").text
    assert "Editor Pro" not in page


def test_license_form_lists_the_links_and_offers_suggestions(world) -> None:  # noqa: F811
    client, w, ids = world
    _note(w, "licenses", ids["license"], "note", f"Server #systems/{ids['srv-app01']}")
    as_user(client, "anna")
    form = client.get(f"/licenses/licenses/{ids['license']}").text
    assert 'class="ref-mentions' in form
    assert f'href="/systems/systems/{ids["srv-app01"]}"' in form
    assert 'data-ref-targets data-url="/refs"' in form
    assert '<script src="/-/static/refs.js?v=' in form
    assert form.count(" data-refs") == 1


def test_text_is_escaped_before_links_are_added(world) -> None:  # noqa: F811
    client, w, ids = world
    _note(w, "servers", ids["fw-srv-app01"], "description", "<b>fett</b> #tasks/999999")
    as_user(client, "anna")
    page = client.get(f"/systems/systems/{ids['srv-app01']}").text
    assert "&lt;b&gt;fett&lt;/b&gt; #tasks/999999" in page


def test_mentions_and_acknowledgements_directly(world) -> None:  # noqa: F811
    _, w, ids = world
    _note(w, "license_pools", ids["pool"], "note", f"#licenses/licenses/{ids['license']}")
    found = mentions(w.database, [("licenses/licenses", ids["license"])], lambda app: True)
    assert [(item.label, item.name) for item in found] == [("Lizenzpool", "Pool Editor")]
    assert mentions(w.database, [("licenses/licenses", ids["license"])], lambda app: False) == []
    assert mentions(w.database, [], lambda app: True) == []

    links = Backlinks(
        None,
        w.database,
        lambda app: True,
        acknowledged=lambda: [
            ("Hängt an #tasks/5", "LaufwerkVoll · srv01"),
            ("ohne Verweis", "Dienst · srv02"),
        ],
    )
    acks = links._acks({Ref("tasks", 5)})
    assert [(a.label, a.name, a.href) for a in acks] == [
        (ACK_LABEL, "LaufwerkVoll · srv01", "/monitoring/acknowledged")
    ]

    def broken() -> list[tuple[str, str]]:
        raise RuntimeError("weg")

    assert (
        Backlinks(None, w.database, lambda app: True, acknowledged=broken)._acks({Ref("tasks", 5)})
        == []
    )
