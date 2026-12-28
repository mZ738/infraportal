"""Seit 5.0.0: Personen stehen mit ihrem Anzeigenamen da, nicht mit dem Anmeldenamen.

Je Anwendung prüft außerdem ein vorhandener Test eine echte Seite (``name_person`` aus conftest);
hier stehen der Baustein, die Seiten des Portals und die Regel für neue Vorlagen.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment

import infraportal
from infraportal import people
from infraportal.audit import AuditLog
from infraportal.config import Settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.repository import ROLE_USER, Repository

from ..conftest import TEST_PASSWORD, name_person, token_store

PACKAGE = Path(infraportal.__file__).parent


@pytest.fixture
def database(settings: Settings) -> Database:
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    users.create_user("chef", TEST_PASSWORD)
    for name in ("kim", "robin", "kim@example.com"):
        users.create_user(name, TEST_PASSWORD, ROLE_USER)
    name_person(database.path, "kim", "Muster, Kim")
    return database


def render(database: Database | None, text: str, value: object) -> str:
    env = Environment(autoescape=True)
    people.install(env, database)
    return env.from_string(text).render(v=value)


def shown(database: Database, value: object) -> str:
    return render(database, "{{ v|person }}", value)


KIM = '<span title="kim">Muster, Kim</span>'


def test_a_known_account_becomes_its_name_with_the_account_as_title(database: Database) -> None:
    assert shown(database, "kim") == KIM
    assert shown(database, "KIM") == KIM
    assert render(database, "{{ v|person_name }}", "Kim") == "Muster, Kim"
    assert (
        render(database, "{{ v|person_account }}", "kim")
        == 'Muster, Kim <span class="muted mono small">kim</span>'
    )


@pytest.mark.parametrize(
    "value",
    [
        "robin",  # Benutzer ohne Anzeigenamen
        "niemand",
        "System",
        "API-Token",
        "API-Token: inventar",
        "Kommandozeile (kim)",
        "Update auf 5.0.0",
        "Portal (Ablauf)",
        "extern",
        r"ANDERE\kim",
        "kim@andere.example",
    ],
)
def test_everything_else_stays_as_it_is(database: Database, value: str) -> None:
    for name in ("person", "person_name", "person_account"):
        assert render(database, "{{ v|" + name + " }}", value) == value


def test_nothing_stays_nothing_and_without_a_database_nothing_changes(database: Database) -> None:
    assert shown(database, None) == ""
    assert shown(database, "") == ""
    assert render(None, "{{ v|person }}", "kim") == "kim"
    assert render(None, "{{ v|person }}", None) == ""


def test_a_user_called_system_does_not_take_over_the_entries_of_the_system(
    database: Database,
) -> None:
    Repository(database).create_user("system", TEST_PASSWORD, ROLE_USER)
    name_person(database.path, "system", "Techniker, Sam")
    assert shown(database, "System") == "System"
    assert "Techniker, Sam" in shown(database, "system")


def test_the_forms_with_a_domain_only_match_the_own_domain(database: Database) -> None:
    with database.transaction() as conn:
        conn.execute(
            "UPDATE users SET ad_account = 'kmuster', ad_domain = 'firma.example'"
            " WHERE username = 'kim'"
        )
    people.names(database).forget()
    for value in (
        r"FIRMA\kmuster",
        r"firma.example\KMuster",
        "kmuster@firma.example",
    ):
        assert shown(database, value) == KIM
    for value in (r"ANDERE\kmuster", "kmuster@andere.example", "kmuster"):
        assert shown(database, value) == value


def test_an_ambiguous_form_matches_nobody(database: Database) -> None:
    with database.transaction() as conn:
        conn.execute(
            "UPDATE users SET ad_account = 'kmuster', ad_domain = username || '.example',"
            " display_name = 'Name ' || username"
        )
        conn.execute("UPDATE users SET ad_domain = 'firma.example' WHERE username = 'kim'")
        conn.execute("UPDATE users SET ad_domain = 'firma.test' WHERE username = 'robin'")
    people.names(database).forget()
    assert shown(database, r"FIRMA\kmuster") == r"FIRMA\kmuster"
    assert "Name kim" in shown(database, r"firma.example\kmuster")


def test_a_username_goes_before_every_other_form(database: Database) -> None:
    """„kim@example.com“ ist selbst ein Benutzer, auch wenn kim in example.com ein Konto hat."""
    with database.transaction() as conn:
        conn.execute(
            "UPDATE users SET ad_account = 'kim', ad_domain = 'example.com' WHERE username = 'kim'"
        )
    name_person(database.path, "kim@example.com", "Anders, Kim")
    assert "Anders, Kim" in shown(database, "kim@example.com")
    # Der Dateiname einer Dokumentversion trägt „-“ statt „@“.
    assert "Anders, Kim" in shown(database, "kim-example.com")


def test_two_people_with_the_same_name_carry_their_account(database: Database) -> None:
    name_person(database.path, "robin", "muster, kim")
    assert shown(database, "kim") == '<span title="kim">Muster, Kim (kim)</span>'
    assert shown(database, "robin") == '<span title="robin">muster, kim (robin)</span>'
    # Wo das Konto ohnehin dahinter steht, steht es nur einmal da.
    assert render(database, "{{ v|person_account }}", "kim").count("kim<") == 1


def test_a_name_is_never_markup(database: Database) -> None:
    name_person(database.path, "kim", "<script>alert(1)</script>\" onclick='x'")
    for name in ("person", "person_name", "person_account"):
        page = render(database, '<p title="{{ v|person_name }}">{{ v|' + name + " }}</p>", "kim")
        assert "<script" not in page
        assert "&lt;script&gt;" in page
        assert '" onclick' not in page


def test_changes_are_visible_at_once_and_a_deleted_user_falls_back(database: Database) -> None:
    users = Repository(database)
    assert shown(database, "kim") == KIM
    user, _ = users.user_for_ad("S-1-5-21-1-2-3-1001", "neu", "firma.example", display_name="Neu")
    assert "Neu" in shown(database, user.username)
    users.user_for_ad("S-1-5-21-1-2-3-1001", "neu", "firma.example", display_name="Neuer Name")
    assert "Neuer Name" in shown(database, user.username)
    users.delete_user("kim")
    assert shown(database, "kim") == "kim"


def test_another_process_is_noticed_after_a_few_seconds(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(people.time, "monotonic", lambda: clock[0])
    people.names(database).forget()
    assert shown(database, "kim") == KIM
    with sqlite3.connect(database.path) as conn:
        conn.execute("UPDATE users SET display_name = 'Muster, Kimberly' WHERE username = 'kim'")
    conn.close()
    assert shown(database, "kim") == KIM
    clock[0] += people.KEEP_SECONDS + 0.1
    assert "Muster, Kimberly" in shown(database, "kim")


def test_a_long_list_reads_the_names_once(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []
    connect = Database.connect

    def counted(self: Database):
        reads.append(1)
        return connect(self)

    people.names(database).forget()
    monkeypatch.setattr(Database, "connect", counted)
    page = render(database, "{% for _ in range(500) %}{{ v|person }}{% endfor %}", "kim")
    assert page.count(KIM) == 500
    assert len(reads) == 1


# --- Seiten des Portals und von Anwendungen ohne eigenen Test dafür ----------------------------


def _count_connects(monkeypatch: pytest.MonkeyPatch, client: TestClient, path: str) -> int:
    reads: list[int] = []
    connect = Database.connect
    with monkeypatch.context() as patch:
        patch.setattr(Database, "connect", lambda self: (reads.append(1), connect(self))[1])
        assert client.get(path).status_code == 200
    return len(reads)


def test_audit_log_shows_name_and_account_and_finds_both(
    logged_in: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = Database(settings.database_path)
    Repository(database).create_user("kim", TEST_PASSWORD, ROLE_USER)
    name_person(settings.database_path, "kim", "Muster, Kim")
    log = AuditLog(database)
    log.record("kim", "", "Eintrag von kim")
    log.record("System", "", "Eintrag vom System")
    page = logged_in.get("/admin/audit").text
    who = 'Muster, Kim <span class="muted mono small">kim</span>'
    assert f'<td data-label="Wer">{who}</td>' in page
    assert '<td data-label="Wer">System</td>' in page
    for wanted in ("kim", "KIM", "Muster, Kim", "muster"):
        found = logged_in.get("/admin/audit", params={"actor": wanted}).text
        assert "Eintrag von kim" in found, wanted
        assert "Eintrag vom System" not in found, wanted
    assert "Eintrag von kim" not in logged_in.get("/admin/audit?actor=niemand").text
    # Gespeichert ist weiter der Anmeldename.
    assert {entry.actor for entry in log.entries()} >= {"kim", "System"}

    few = _count_connects(monkeypatch, logged_in, "/admin/audit")
    for _ in range(60):
        log.record("kim", "", "Noch einer")
    assert _count_connects(monkeypatch, logged_in, "/admin/audit") <= few + 1


def test_pages_show_the_name_of_the_person(logged_in: TestClient, settings: Settings) -> None:
    path = settings.database_path
    token_store(path)
    from infraportal.apitokens import KIND_READ

    token_store(path).create("inventar", KIND_READ, ("systems",), None, "admin")
    stamp = to_db_timestamp(utc_now())
    with Database(path).transaction() as conn:
        conn.execute(
            "INSERT INTO ad_orders (created_at, actor, start_user, tenant, tenant_number,"
            " ad_group, action, username, display_name, csv_file)"
            " VALUES (?, 'admin', 'amuster', 'Mandant A', '11', 'g-1', 'ADD', 'admin',"
            " 'Beispiel, Erika', 'a.csv')",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO certificate_requests (team, system, common_name, csr_pem,"
            " public_key_sha256, created_by, created_at)"
            " VALUES ('', 'web01.firma.example', 'app.firma.example', 'x', 'y', 'admin', ?)",
            (stamp,),
        )
    name = name_person(path, "admin", "Muster, Kim")

    orders = logged_in.get("/adperm/orders").text
    assert f'<td data-label="Ausgelöst von">{name} <span class="muted">(amuster)</span>' in orders
    # Das Konto im AD bleibt das Konto.
    assert '<span class="mono">admin</span> Beispiel, Erika' in orders
    assert f"von {name}" in logged_in.get("/certmanager/csr").text
    assert f'<span class="muted small">{name}</span>' in logged_in.get("/api?tab=tokens").text
    account = logged_in.get("/account").text
    assert "Angemeldet als <strong>Muster, Kim</strong> (Konto admin)" in account
    assert 'title="Konto von Muster, Kim (admin)"' in account
    sessions = logged_in.get("/admin/users/sessions?username=admin").text
    assert 'Sitzungen von Muster, Kim <span class="muted mono small">admin</span>' in sessions


def test_firewall_and_tasks_show_the_name(logged_in: TestClient, settings: Settings) -> None:
    from infraportal.tasks.models import TaskInput
    from infraportal.tasks.repository import TaskRepository

    database = Database(settings.database_path)
    admin = Repository(database).list_users().index("admin") + 1
    today = utc_now().date()
    task = TaskRepository(database).create(
        TaskInput(title="Muster", team="Betrieb", assignee_id=admin),
        actor="admin",
        now=utc_now(),
        actor_id=admin,
        today=today,
    )
    stamp = to_db_timestamp(utc_now())
    with database.transaction() as conn:
        server = conn.execute(
            "INSERT INTO servers (name, created_by, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("web01.firma.example", admin, stamp, stamp),
        ).lastrowid
    name = name_person(settings.database_path, "admin", "Muster, Kim")
    page = logged_in.get(f"/tasks/{task}").text
    assert f"von {name}</dd>" in page
    assert f'<td data-label="Wer">{name}</td>' in page
    assert f"von {name}</dd>" in logged_in.get(f"/firewall/servers/{server}").text


# --- Regel für Vorlagen ------------------------------------------------------------------------

_OUTPUT = re.compile(r"\{\{-?\s*(.*?)\s*-?\}\}", re.S)
_ACCOUNT = re.compile(r"\b(?:\w+\.)+(?:\w+_by|by|author|actor|username)\b(?!\()")

_FORM = "Wert eines Formulars oder einer Adresse, kein Text"
_BOTH = "Name und Anmeldename stehen nebeneinander"
_COUNT = "Zahl oder Pfad, keine Person"
ALLOWED: dict[tuple[str, str], str] = {
    ("adperm/templates/orders.html", "o.username"): "Konto im AD, um das es im Auftrag geht",
    (
        "monitoring/templates/alerts.html",
        '"Übernehmen" if a.claimed_by else "Ich kümmere mich"',
    ): "fragt nur, ob jemand eingetragen ist",
    ("systems/templates/detail.html", "r.used_by"): _COUNT,
    ("systems/templates/runtimes.html", "r.used_by"): _COUNT,
    ("tasks/templates/preset_checklist_form.html", "preset.used_by"): _COUNT,
    (
        "tasks/templates/preset_checklist_form.html",
        '"Aufgabenvorlage verweist" if preset.used_by == 1 else "Aufgabenvorlagen verweisen"',
    ): _COUNT,
    ("tasks/templates/preset_delete.html", "preset.used_by"): _COUNT,
    (
        "tasks/templates/preset_delete.html",
        '"Aufgabenvorlage verweist" if preset.used_by == 1 else "Aufgabenvorlagen verweisen"',
    ): _COUNT,
    ("tasks/templates/preset_delete.html", '"hat" if preset.used_by == 1 else "haben"'): _COUNT,
    ("tasks/templates/presets.html", "preset.used_by"): _COUNT,
    (
        "tasks/templates/presets.html",
        '"Aufgabenvorlage" if preset.used_by == 1 else "Aufgabenvorlagen"',
    ): _COUNT,
    ("templates/_portalbar.html", "user.username"): _BOTH,
    ("templates/_sessions_table.html", "item.username|urlencode"): _FORM,
    ("templates/_sessions_table.html", "item.display_name or item.username"): _BOTH,
    ("templates/_sessions_table.html", "item.username"): _BOTH,
    ("templates/_sessions_table.html", "item.username or target"): _BOTH,
    ("templates/account.html", "user.username"): _BOTH,
    ("templates/account_requests.html", "item.username"): _BOTH,
    ("templates/account_setup.html", "user.username"): _BOTH,
    ("templates/admin_audit.html", "values.actor"): _FORM,
    ("templates/admin_permissions.html", "row.username|urlencode"): _FORM,
    ("templates/admin_permissions.html", "row.display_name or row.username"): _BOTH,
    ("templates/admin_permissions.html", "row.username"): _BOTH,
    (
        "templates/admin_team_defaults_apply.html",
        "change.user.display_name or change.user.username",
    ): _BOTH,
    ("templates/admin_team_defaults_apply.html", "change.user.username"): _BOTH,
    ("templates/admin_users.html", "row.display_name or row.username"): _BOTH,
    ("templates/admin_users.html", "row.username"): _BOTH,
    ("templates/admin_users.html", "row.username|urlencode"): _FORM,
    ("templates/home.html", "user.username"): _BOTH,
    ("templates/no_access.html", "user.username"): _BOTH,
}


def _bare(text: str) -> set[str]:
    return {
        found
        for found in _OUTPUT.findall(text)
        if _ACCOUNT.search(found) and not re.search(r"\|\s*person(_name|_account)?\b", found)
    }


def test_no_template_prints_an_account_without_the_filter() -> None:
    """Neue Ausgaben von ``*_by``, ``by``, ``actor``, ``author`` und ``username`` gehen durch
    ``|person`` (people.py) oder stehen mit Grund in ``ALLOWED``."""
    found = {
        (path.relative_to(PACKAGE).as_posix(), expression)
        for path in PACKAGE.rglob("templates/*.html")
        for expression in _bare(path.read_text(encoding="utf-8"))
    }
    assert sorted(found - set(ALLOWED)) == []
    assert sorted(set(ALLOWED) - found) == [], "Ausnahme ohne Fundstelle"


def test_the_rule_finds_a_bare_output() -> None:
    assert _bare("{{ item.created_by }} {{- mark.by -}}") == {"item.created_by", "mark.by"}
    assert _bare("{{ item.created_by|person }} {{ x.author | person_name }} {{ x.title }}") == set()
