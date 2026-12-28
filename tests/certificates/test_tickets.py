"""Tickets für Zertifikate: Auswahl, Lauf, Oberfläche und Kommandozeile."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from infraportal.__main__ import main
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata, Repository
from infraportal.certificates.tickets import TicketService, build_draft
from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.repository import Repository as UserRepository
from infraportal.web import create_app

from ..conftest import FakeDevops, FakeWorkItems, hold_pat, use_own_pat
from .conftest import (
    TEST_PASSWORD,
    PrefixedClient,
    csrf_from,
    login,
    make_bundle,
    preview,
    upload,
)

NOW = datetime.now(UTC).replace(microsecond=0)
BERLIN = ZoneInfo("Europe/Berlin")
AZDO_ENV = {
    "AZDO_URL": "https://devops.example.test/Sammlung",
    "CERT_TICKETS_PROJECT": "Projekt B",
    "AZDO_PAT": "pat-geheim",
}
TICKET_LINK = "https://devops.example.test/Sammlung/Projekt%20B/_workitems/edit/"


def ticket_settings(tmp_path: Path, **extra: str) -> Settings:
    return load_settings(
        {
            "DATABASE_PATH": str(tmp_path / "test.sqlite3"),
            "COOKIE_SECURE": "false",
            "NOTIFY_ENABLED": "false",
            "BASE_URL": "https://certs.example.test",
            "BOOTSTRAP_ADMIN_USERNAME": "admin",
            "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
            **AZDO_ENV,
            **extra,
        }
    )


def _expiry(days: float) -> str:
    return f"{(NOW + timedelta(days=days)).astimezone(BERLIN):%Y-%m-%d}"


def _add(
    repository: Repository,
    cn: str,
    days: float,
    *,
    serial: int = 0x0A1B2C,
    replaces_id: int | None = None,
    **metadata: str,
) -> int:
    parsed = parse_certificate_file(
        make_bundle(cn, not_after=NOW + timedelta(days=days), serial=serial).leaf_pem
    ).certificate
    return repository.add_certificate(
        parsed,
        metadata=CertificateMetadata(**metadata),
        source_filename=None,
        created_by=repository.create_user(f"u-{cn}-{serial}", "ein-langes-passwort"),
        replaces_id=replaces_id,
    )


@pytest.fixture
def core_settings(tmp_path: Path) -> Settings:
    return ticket_settings(tmp_path)


@pytest.fixture
def fake() -> FakeWorkItems:
    return FakeWorkItems()


@pytest.fixture
def service(repository: Repository, core_settings: Settings, fake: FakeWorkItems) -> TicketService:
    assert core_settings.azure_devops is not None
    return TicketService(repository, core_settings.certificates, core_settings.azure_devops, fake)


# --- Einstellungen ---------------------------------------------------------------------------


def test_ticket_settings_defaults(core_settings: Settings) -> None:
    tickets = core_settings.certificates.tickets
    assert tickets.threshold_days == 45
    assert tickets.due_days_before_expiry == 1
    assert tickets.skip_statuses == ("Gelöscht", "Ersetzt")
    # Automatik ist bewusst aus: erst Probelauf, dann einschalten.
    assert tickets.auto is False
    assert tickets.assigned_to is None
    assert tickets.parent_id is None


def test_ticket_settings_custom(tmp_path: Path) -> None:
    tickets = ticket_settings(
        tmp_path,
        CERT_TICKETS_THRESHOLD_DAYS="30",
        CERT_TICKETS_DUE_DAYS_BEFORE_EXPIRY="3",
        CERT_TICKETS_SKIP_STATUSES="Gelöscht, Ersetzt, Abgelaufen",
        CERT_TICKETS_AUTO="true",
        CERT_TICKETS_INTERVAL_MINUTES="1440",
        CERT_TICKETS_ASSIGNED_TO=r"FIRMA\zert",
        CERT_TICKETS_PARENT_ID="100",
    ).certificates.tickets
    assert tickets.threshold_days == 30
    assert tickets.due_days_before_expiry == 3
    assert tickets.skip_statuses == ("Gelöscht", "Ersetzt", "Abgelaufen")
    assert tickets.auto is True
    assert tickets.interval_minutes == 1440
    assert tickets.assigned_to == r"FIRMA\zert"
    assert tickets.parent_id == 100


# --- Auswahl und Lauf ------------------------------------------------------------------------


def test_selection(repository: Repository, service: TicketService) -> None:
    due = _add(repository, "faellig.example.test", 44.9, serial=1)
    _add(repository, "spaeter.example.test", 45.1, serial=2)
    _add(repository, "abgelaufen.example.test", -0.4, serial=3)
    _add(repository, "geloescht.example.test", 10, serial=4, status="gelöscht")
    archived = _add(repository, "archiviert.example.test", 10, serial=5)
    repository.set_archived(archived, True)
    linked = _add(repository, "verknuepft.example.test", 10, serial=6)
    repository.set_ticket(linked, 777)
    soon = _add(repository, "bald.example.test", 3, serial=7, status="In Verwendung")

    assert [cert.id for cert in service.find_due(NOW)] == [soon, due]


def test_run_creates_one_ticket_per_certificate(
    repository: Repository, service: TicketService, fake: FakeWorkItems
) -> None:
    first = _add(repository, "a.example.test", 10, serial=1, products="Jira, Wiki")
    second = _add(repository, "b.example.test", 20, serial=2)

    dry = service.run_once(NOW, dry_run=True)
    assert [outcome.certificate_id for outcome in dry.created] == [first, second]
    assert fake.drafts == []
    assert repository.get_certificate(first).ticket_id is None

    run = service.run_once(NOW)
    assert [(o.certificate_id, o.work_item_id) for o in run.created] == [
        (first, 5001),
        (second, 5002),
    ]
    assert run.created[0].url == TICKET_LINK + "5001/"
    assert run.failed == []
    assert run.not_attempted == 0
    assert repository.get_certificate(first).ticket_id == 5001
    assert fake.drafts[0].title == f"Zertifikatablauf am {_expiry(10)}: Jira, Wiki"
    assert fake.drafts[1].title == f"Zertifikatablauf am {_expiry(20)}: b.example.test"

    # Mit Ticket entsteht nie ein zweites.
    again = service.run_once(NOW)
    assert again.created == []
    assert len(fake.drafts) == 2


def test_ticket_stays_on_replaced_certificate(
    repository: Repository, service: TicketService
) -> None:
    old = _add(repository, "app.example.test", 10, serial=1)
    service.run_once(NOW)
    new = _add(repository, "app.example.test", 30, serial=2, replaces_id=old)

    assert repository.get_certificate(old).ticket_id == 5001
    assert repository.get_certificate(new).ticket_id is None
    # Der Nachfolger ist selbst fällig und bekommt sein eigenes Ticket.
    run = service.run_once(NOW)
    assert [(o.certificate_id, o.work_item_id) for o in run.created] == [(new, 5002)]
    assert repository.get_certificate(old).ticket_id == 5001


def test_failure_releases_claim_and_stops(
    repository: Repository, service: TicketService, fake: FakeWorkItems
) -> None:
    _add(repository, "a.example.test", 5, serial=1)
    broken = _add(repository, "b.example.test", 10, serial=2)
    _add(repository, "c.example.test", 15, serial=3)
    fake.fail_on = "b.example.test"

    run = service.run_once(NOW)
    assert len(run.created) == 1
    assert [(o.certificate_id, o.error) for o in run.failed] == [
        (broken, "Azure DevOps antwortete mit HTTP 400: Feld fehlt")
    ]
    assert run.not_attempted == 1
    assert repository.get_certificate(broken).ticket_id is None

    fake.fail_on = None
    retry = service.run_once(NOW)
    assert len(retry.created) == 2
    assert retry.failed == []


def test_claim_blocks_parallel_run_until_stale(repository: Repository) -> None:
    # Die Reservierung trägt die echte Uhrzeit (utc_now), nicht NOW. Mit NOW aus dem Modulimport
    # schlug der Test fehl, wenn die Testsuite bis hierher länger als eine Minute lief.
    now = datetime.now(UTC)
    cert = _add(repository, "a.example.test", 5)
    assert repository.claim_ticket(cert, now - timedelta(minutes=15)) is True
    assert repository.claim_ticket(cert, now - timedelta(minutes=15)) is False
    # Reservierung eines abgebrochenen Laufs: wird nach Ablauf der Frist übernommen.
    assert repository.claim_ticket(cert, now + timedelta(minutes=1)) is True
    repository.complete_ticket(cert, 99)
    assert repository.claim_ticket(cert, now + timedelta(minutes=1)) is False
    assert repository.get_certificate(cert).ticket_id == 99


def test_manual_link_and_unlink(repository: Repository, service: TicketService) -> None:
    cert = _add(repository, "a.example.test", 5)
    repository.set_ticket(cert, 4242)
    assert service.find_due(NOW) == []
    repository.set_ticket(cert, None)
    assert [c.id for c in service.find_due(NOW)] == [cert]


def test_deleting_certificate_removes_ticket_row(repository: Repository) -> None:
    cert = _add(repository, "a.example.test", 5)
    repository.set_ticket(cert, 1)
    assert repository.delete_certificate(cert) is True
    again = _add(repository, "a.example.test", 5, serial=2)
    assert repository.get_certificate(again).ticket_id is None


def test_draft_content(repository: Repository, core_settings: Settings) -> None:
    cert_id = _add(
        repository,
        "app.example.test",
        10,
        kind="Intern",
        purpose="Web <Portal> & API",
        system="web01, web02",
        tenants="Mandant A",
    )
    cert = repository.get_certificate(cert_id)
    certificates = replace(
        core_settings.certificates,
        tickets=replace(
            core_settings.certificates.tickets, assigned_to=r"FIRMA\zert", parent_id=100
        ),
    )
    draft = build_draft(cert, certificates, NOW)

    assert f"{draft.due_date:%Y-%m-%d}" == _expiry(9)
    assert draft.project == "Projekt B"
    assert draft.assigned_to == r"FIRMA\zert"
    assert draft.parent_id == 100
    assert draft.description_html == (
        "<div><b>Seriennummer:</b> 0A:1B:2C</div>\n"
        "<div><b>Art:</b> Intern</div>\n"
        "<div><b>Ausgestellt von:</b> Test CA</div>\n"
        "<div><b>Zweck:</b> Web &lt;Portal&gt; &amp; API</div>\n"
        "<div><b>Systeme:</b> web01, web02</div>\n"
        "<div><b>Ausgestellt für:</b> app.example.test</div>"
    )


def test_due_date_is_never_in_the_past(repository: Repository, core_settings: Settings) -> None:
    cert = repository.get_certificate(_add(repository, "app.example.test", 0.2))
    draft = build_draft(cert, core_settings.certificates, NOW)
    assert draft.due_date == NOW.astimezone(BERLIN).date()


# --- Oberfläche ------------------------------------------------------------------------------


def _portal(settings: Settings, fake: FakeWorkItems) -> PrefixedClient:
    app = create_app(settings, start_scheduler=False, work_items=fake)
    return PrefixedClient(app, "/certmanager")


def _detail_path(response) -> str:
    return response.headers["location"].split("?")[0]


def _soon(cn: str = "bald.example.test", days: int = 10, serial: int = 0x0A1B2C):
    return make_bundle(cn, not_after=datetime.now(UTC) + timedelta(days=days), serial=serial)


def test_pages_without_azure_devops(tmp_path: Path) -> None:
    settings = load_settings(
        {
            "DATABASE_PATH": str(tmp_path / "ohne.sqlite3"),
            "COOKIE_SECURE": "false",
            "NOTIFY_ENABLED": "false",
            "BOOTSTRAP_ADMIN_USERNAME": "admin",
            "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
        }
    )
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/certmanager") as client:
        assert login(client).status_code == 303
        assert client.get("/tickets").status_code == 404
        assert 'href="/certmanager/tickets"' not in client.get("/").text
        # Die Nummer lässt sich auch ohne Anbindung pflegen, dann ohne Link.
        detail = _detail_path(upload(client, make_bundle().leaf_pem))
        page = client.get(detail + "/edit")
        data = {"csrf_token": csrf_from(page.text), "team": "Betrieb", "ticket_id": "815"}
        assert client.post(detail + "/edit", data=data, follow_redirects=False).status_code == 303
        assert "<dt>Ticket</dt><dd>815</dd>" in client.get(detail).text


def test_ticket_page_and_button(core_settings: Settings, fake: FakeWorkItems) -> None:
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        hold_pat(client)
        detail = _detail_path(upload(client, _soon().leaf_pem, products="Jira"))
        upload(client, _soon("spaeter.example.test", days=200, serial=7).leaf_pem)

        assert 'href="/certmanager/tickets"' in client.get("/").text
        page = client.get("/tickets")
        assert page.status_code == 200
        assert "Fällig ohne Ticket (1)" in page.text
        assert "bald.example.test" in page.text
        assert "spaeter.example.test" not in page.text
        assert "pat-geheim" not in page.text

        assert client.post("/tickets/run", data={"csrf_token": "falsch"}).status_code == 403
        assert fake.drafts == []
        result = client.post("/tickets/run", data={"csrf_token": csrf_from(page.text)})
        assert result.status_code == 200
        assert "1 Ticket(s) angelegt" in result.text
        assert f'href="{TICKET_LINK}5001/"' in result.text
        assert "Fällig ohne Ticket (0)" in result.text
        assert len(fake.drafts) == 1
        assert fake.drafts[0].title.endswith(": Jira")

        # Die Nummer ist an Zertifikat und in der Übersicht ein Link zum Ticket.
        assert f'href="{TICKET_LINK}5001/"' in client.get(detail).text
        assert f'href="{TICKET_LINK}5001/"' in client.get("/").text


def test_button_reports_failure(core_settings: Settings, fake: FakeWorkItems) -> None:
    fake.fail_on = "bald.example.test"
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        hold_pat(client)
        upload(client, _soon().leaf_pem)
        page = client.get("/tickets")
        result = client.post("/tickets/run", data={"csrf_token": csrf_from(page.text)})
        assert "wurde nicht angelegt: Azure DevOps antwortete mit HTTP 400: Feld fehlt" in (
            result.text
        )
        assert "Fällig ohne Ticket (1)" in result.text


def test_edit_ticket_number_and_replace(core_settings: Settings, fake: FakeWorkItems) -> None:
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        hold_pat(client)
        detail = _detail_path(upload(client, _soon("app.example.test").leaf_pem))
        form = client.get(detail + "/edit")
        assert 'name="ticket_id" value=""' in form.text

        bad = client.post(
            detail + "/edit",
            data={"csrf_token": csrf_from(form.text), "team": "Betrieb", "ticket_id": "OPS-1"},
        )
        assert bad.status_code == 400
        assert "Ticket: nur die Nummer" in bad.text
        assert 'name="ticket_id" value="OPS-1"' in bad.text

        data = {
            "csrf_token": csrf_from(form.text),
            "team": "Betrieb",
            "ticket_id": " #123456 ",
            "notes": "bleibt",
        }
        assert client.post(detail + "/edit", data=data, follow_redirects=False).status_code == 303
        assert f'href="{TICKET_LINK}123456/"' in client.get(detail).text
        assert 'name="ticket_id" value="123456"' in client.get(detail + "/edit").text
        # Von Hand verknüpft: Der Lauf legt kein zweites Ticket an.
        assert "Fällig ohne Ticket (0)" in client.get("/tickets").text

        # Ersetzen: Das Ticket bleibt am ersetzten Zertifikat, der Nachfolger hat keines.
        old_id = int(detail.rsplit("/", 1)[1])
        newer = _soon("app.example.test", days=400, serial=9)
        review = preview(client, newer.leaf_pem, replaces=old_id).headers["location"]
        page = client.get(review)
        assert 'name="ticket_id"' not in page.text
        done = client.post(
            review,
            data={"csrf_token": csrf_from(page.text), "team": "Betrieb"},
            follow_redirects=False,
        )
        new_detail = _detail_path(done)
        assert new_detail != detail
        assert "<dt>Ticket</dt><dd>—</dd>" in client.get(new_detail).text
        assert f'href="{TICKET_LINK}123456/"' in client.get(detail).text

        # Leeren löst die Verknüpfung.
        form = client.get(detail + "/edit")
        client.post(
            detail + "/edit",
            data={"csrf_token": csrf_from(form.text), "team": "Betrieb", "ticket_id": ""},
        )
        assert "<dt>Ticket</dt><dd>—</dd>" in client.get(detail).text


def test_metadata_edit_without_ticket_field_keeps_link(
    core_settings: Settings, fake: FakeWorkItems
) -> None:
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        detail = _detail_path(upload(client, _soon().leaf_pem))
        form = client.get(detail + "/edit")
        client.post(
            detail + "/edit",
            data={"csrf_token": csrf_from(form.text), "team": "Betrieb", "ticket_id": "12"},
        )
        client.post(
            detail + "/edit",
            data={"csrf_token": csrf_from(form.text), "notes": "neu", "team": "Betrieb"},
        )
        assert f'href="{TICKET_LINK}12/"' in client.get(detail).text


# --- Kommandozeile ---------------------------------------------------------------------------


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("LOG_FILE", "PORTAL_ENV_FILE", "LOG_LEVEL"):
        monkeypatch.delenv(key, raising=False)
    database = tmp_path / "cli.sqlite3"
    monkeypatch.setenv("DATABASE_PATH", str(database))
    monkeypatch.setenv("NOTIFY_ENABLED", "false")
    return database


def _cli_devops(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("AZDO_URL", url)
    monkeypatch.setenv("CERT_TICKETS_PROJECT", "Projekt B")
    monkeypatch.setenv("AZDO_PAT", "pat-geheim")


def _cli_certificate(database: Path) -> tuple[Repository, int]:
    user = UserRepository(Database(database)).create_user("cli", "ein-langes-passwort")
    repository = Repository(Database(database))
    parsed = parse_certificate_file(_soon("cli.example.test", days=5).leaf_pem).certificate
    cert_id = repository.add_certificate(
        parsed, metadata=CertificateMetadata(), source_filename=None, created_by=user
    )
    return repository, cert_id


def test_cli_without_configuration(cli_env: Path, capsys) -> None:
    assert main(["certificate-tickets", "--dry-run"]) == 1
    assert "nicht konfiguriert" in capsys.readouterr().err


def test_cli_dry_run_validate_and_run(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, devops: tuple[str, type[FakeDevops]], capsys
) -> None:
    url, handler = devops
    _cli_devops(monkeypatch, url)
    assert main(["check"]) == 0
    out = capsys.readouterr().out
    assert "Azure DevOps: " in out
    assert "API für Skripte: aus" in out
    assert "pat-geheim" not in out

    assert main(["certificate-tickets"]) == 0
    assert "Kein Zertifikat ist fällig." in capsys.readouterr().out

    repository, cert_id = _cli_certificate(cli_env)
    assert main(["certificate-tickets", "--dry-run"]) == 0
    assert f"cli.example.test (Nr. {cert_id}): Ticket würde angelegt" in capsys.readouterr().out
    assert handler.received == []

    assert main(["certificate-tickets", "--validate"]) == 0
    assert "geprüft und nichts gespeichert" in capsys.readouterr().out
    assert "validateOnly=true" in handler.received[0][0]
    assert repository.get_certificate(cert_id).ticket_id is None

    assert main(["certificate-tickets"]) == 0
    assert f"cli.example.test (Nr. {cert_id}): Ticket 4712" in capsys.readouterr().out
    assert repository.get_certificate(cert_id).ticket_id == 4712

    assert main(["certificate-tickets", "--validate"]) == 1
    assert "nichts zu prüfen" in capsys.readouterr().err


def test_cli_reports_failure(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, devops: tuple[str, type[FakeDevops]], capsys
) -> None:
    url, handler = devops
    handler.status, handler.body = 401, b""
    _cli_devops(monkeypatch, url)
    assert main(["check"]) == 0
    capsys.readouterr()
    repository, cert_id = _cli_certificate(cli_env)

    assert main(["certificate-tickets"]) == 1
    err = capsys.readouterr().err
    assert "FEHLER Azure DevOps antwortete mit HTTP 401" in err
    assert "pat-geheim" not in err
    assert repository.get_certificate(cert_id).ticket_id is None


# --- Ticket-Vorlage (im Portal gespeichert) ------------------------------------------------


def test_stored_template_is_used(
    repository: Repository, core_settings: Settings, tmp_path: Path, fake: FakeWorkItems
) -> None:
    text = "# Kommentar\n\nTitel: Ablauf {name}\n\n<p>{zweck} {resttage}</p>\n"
    settings = ticket_settings(tmp_path, CERT_TICKETS_TEMPLATE=text)
    cert = repository.get_certificate(_add(repository, "a.example.test", 10, purpose="<Web>"))

    draft = build_draft(cert, settings.certificates, NOW)
    assert draft.title == "Ablauf a.example.test"
    assert draft.description_html == "<p>&lt;Web&gt; 10</p>"


def test_without_stored_template_the_default_applies(
    repository: Repository, core_settings: Settings, tmp_path: Path
) -> None:
    settings = ticket_settings(tmp_path)
    cert = repository.get_certificate(_add(repository, "a.example.test", 10))
    assert build_draft(cert, settings.certificates, NOW).title.startswith("Zertifikatablauf am ")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("<p>ohne Titel</p>", "Es fehlt die Zeile"),
        ("Titel:\n<p></p>", "Titel ist leer"),
        ("Titel: {gibtsnicht}\n", "unbekannte Platzhalter: gibtsnicht"),
        ("Titel: x\n" + "y" * 20_001, "höchstens 20000 Zeichen"),
    ],
)
def test_invalid_template_is_rejected(tmp_path: Path, content: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        ticket_settings(tmp_path, CERT_TICKETS_TEMPLATE=content)


def test_cli_ticket_template(tmp_path: Path, capsys) -> None:
    target = tmp_path / "sub" / "vorlage.txt"
    assert main(["ticket-template", "--output", str(target)]) == 0
    assert "Titel: Zertifikatablauf am {ablaufdatum}: {produkte}" in target.read_text("utf-8")
    target.write_text("Titel: eigen\n", "utf-8")
    assert main(["ticket-template", "--output", str(target)]) == 0
    assert "bleibt unverändert" in capsys.readouterr().out
    assert target.read_text("utf-8") == "Titel: eigen\n"


def test_own_token_creates_the_tickets(core_settings: Settings, fake: FakeWorkItems) -> None:
    """Seit 4.2.0: Der Knopf nutzt das eigene Zugriffstoken, der Zeitplan das gemeinsame."""
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        own = use_own_pat(client, fake)
        upload(client, _soon().leaf_pem, products="Jira")
        page = client.get("/tickets")
        client.post("/tickets/run", data={"csrf_token": csrf_from(page.text)})
        assert len(own.drafts) == 1
        assert fake.drafts == []


def test_without_an_own_token_the_button_creates_nothing(
    core_settings: Settings, fake: FakeWorkItems
) -> None:
    """Kein Ticket ohne eigenes Zugriffstoken; Zeitplan und API nutzen weiter das gemeinsame."""
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        upload(client, _soon().leaf_pem, products="Jira")
        page = client.get("/tickets")
        assert "Fällig ohne Ticket (1)" in page.text  # Lesen geht ohne Token
        assert "Kein eigenes Zugriffstoken" in page.text
        assert 'href="/account#devops"' in page.text

        refused = client.post("/tickets/run", data={"csrf_token": csrf_from(page.text)})
        assert refused.status_code == 403
        assert "Nichts angelegt" in refused.text
        assert fake.drafts == []
        assert fake.validated == []
        assert "Fällig ohne Ticket (1)" in client.get("/tickets").text

        hold_pat(client)
        page = client.get("/tickets")
        assert "Kein eigenes Zugriffstoken" not in page.text
        done = client.post("/tickets/run", data={"csrf_token": csrf_from(page.text)})
        assert done.status_code == 200
        assert len(fake.drafts) == 1
        assert fake.own == fake.drafts


def test_scheduled_run_keeps_the_shared_token(core_settings: Settings, fake: FakeWorkItems) -> None:
    """Der Lauf ohne Person (Zeitplan, Kommandozeile, API für Skripte) braucht kein eigenes
    Token: Er nutzt das gemeinsame."""
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        upload(client, _soon().leaf_pem, products="Jira")
        run = client.app.state.certificates.state.tickets.run_once()
        assert len(run.created) == 1
        assert len(fake.drafts) == 1
        assert fake.own == []


# --- Gemeinsamer Ablauf (devopstickets): Änderungsprotokoll mit Ticketnummer ---------------------


def _ticket_log(settings: Settings) -> list[tuple[str, str, str]]:
    with Database(settings.database_path).connect() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT action, target, outcome FROM audit_log"
                " WHERE action IN ('Zertifikats-Ticket anlegen', 'Ticket-Lauf starten')"
                " ORDER BY id"
            )
        ]


def test_each_ticket_is_logged_with_its_number(
    core_settings: Settings, fake: FakeWorkItems
) -> None:
    """Bis 4.11.0 stand nur „1 angelegt, 0 fehlgeschlagen“ im Protokoll."""
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        hold_pat(client)
        upload(client, _soon().leaf_pem, products="Jira")
        page = client.get("/tickets")
        client.post("/tickets/run", data={"csrf_token": csrf_from(page.text)})
    assert _ticket_log(core_settings) == [
        ("Zertifikats-Ticket anlegen", "#5001 für Zertifikat 1: bald.example.test", "ok"),
        ("Ticket-Lauf starten", "1 angelegt, 0 fehlgeschlagen", "ok"),
    ]


def test_a_failed_ticket_is_logged_with_its_reason(
    core_settings: Settings, fake: FakeWorkItems
) -> None:
    fake.fail_on = "bald.example.test"
    with _portal(core_settings, fake) as client:
        assert login(client).status_code == 303
        hold_pat(client)
        upload(client, _soon().leaf_pem)
        page = client.get("/tickets")
        client.post("/tickets/run", data={"csrf_token": csrf_from(page.text)})
    assert _ticket_log(core_settings) == [
        (
            "Zertifikats-Ticket anlegen",
            "für Zertifikat 1: bald.example.test"
            " (Azure DevOps antwortete mit HTTP 400: Feld fehlt)",
            "fehlgeschlagen",
        ),
        ("Ticket-Lauf starten", "0 angelegt, 1 fehlgeschlagen", "ok"),
    ]


def test_runs_without_a_person_write_no_ticket_entries(
    core_settings: Settings, repository: Repository, service: TicketService
) -> None:
    """Zeitplan und API (technisches Konto): unverändert ohne diese Einträge."""
    _add(repository, "bald.example.test", 10)
    assert len(service.run_once(NOW).created) == 1
    assert _ticket_log(core_settings) == []
