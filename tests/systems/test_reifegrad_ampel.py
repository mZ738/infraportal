"""Reifegrad an den Servern: Deckel der Stufe, neue Prüfungen, Spalte der Liste, Serverseite.

Die Bewertung hängt nicht von der Person ab; Links in andere Anwendungen und Zahlen daraus sieht
nur, wer sie öffnen darf.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.docs.gaps import Inventory, ServerFact, documented_systems
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems import maturity
from infraportal.systems.checks import SUPPORT_ENDED, SUPPORT_ENDING, SUPPORT_OK, Findings, in_use
from infraportal.systems.maturity import (
    BAND_FAIR,
    BAND_GOOD,
    BAND_WEAK,
    CERTIFICATES,
    CHECK_TITLES,
    DOCUMENTATION,
    INVENTORY,
    PATCH,
    RUNTIMES,
    SUPPORT,
    VULNERABILITIES,
    Rating,
    by_score,
    rate,
    summarize,
)
from infraportal.systems.maturity_reasons import Facts, failed_reasons, skipped_reasons
from infraportal.systems.models import ServerCertificate
from infraportal.systems.patchstate import STATE_MISSING, STATE_PENDING, STATE_REBOOT
from infraportal.systems.runtime_checks import RuntimeMark
from infraportal.systems.runtime_support import SUPPORT_UNKNOWN
from infraportal.web.maturity_bridge import certificate_weaknesses

from ..certificates.test_schwache_zertifikate import make_pem, rsa_key, short_key
from ..conftest import base_env, csrf_from, load_settings_api, login, make_client
from .conftest import AUTH, OTHER, REPORT, TOKEN, report
from .test_reifegrad import NOW, health, inputs, php, system

STAMP = "2026-12-01T00:00:00Z"


def rated(**changes: object) -> Rating:
    return rate(system(1), inputs(**changes))  # type: ignore[arg-type]


def results(passed: int, failed: int, *caps: str) -> Rating:
    keys = list(CHECK_TITLES)
    values: dict[str, bool | None] = dict.fromkeys(keys)
    values |= {key: index >= failed for index, key in enumerate(keys[: passed + failed])}
    return Rating(system(1), values, caps=caps)  # type: ignore[arg-type]


# --- Deckel der Stufe ---------------------------------------------------------------------------


def test_a_cap_limits_the_band_and_keeps_the_percent() -> None:
    free, capped = results(10, 1), results(10, 1, SUPPORT, PATCH)
    assert (free.score, free.band, free.capped, free.cap_note) == (91, BAND_GOOD, False, "")
    assert (capped.score, capped.band, capped.capped) == (91, BAND_FAIR, True)
    assert capped.cap_note == (
        "höchstens mittel: Support des Betriebssystems abgelaufen, Patchday fehlt"
    )
    # Unter 90 % ändert der Deckel nichts und wird nicht genannt.
    fair, weak = results(8, 2, PATCH), results(5, 5, PATCH)
    assert (fair.band, fair.cap_note) == (BAND_FAIR, "")
    assert (weak.band, weak.cap_note) == (BAND_WEAK, "")
    assert summarize([free, capped, weak]).bands == {"gut": 1, "mittel": 1, "schwach": 1, "ohne": 0}


@pytest.mark.parametrize(
    ("changes", "caps"),
    [
        ({"vulnerabilities": {1: {3: 1}}}, (VULNERABILITIES,)),
        ({"vulnerabilities": {1: {4: 1}}}, (VULNERABILITIES,)),
        ({"vulnerabilities": {1: {2: 5}}}, ()),
        ({"findings": {1: Findings(support_state=SUPPORT_ENDED)}}, (SUPPORT,)),
        ({"findings": {1: Findings(support_state=SUPPORT_ENDING)}}, ()),
        ({"health": {1: health(STATE_MISSING)}}, (PATCH,)),
        ({"health": {1: health(STATE_REBOOT)}}, ()),
    ],
)
def test_only_three_things_cap(changes: dict, caps: tuple[str, ...]) -> None:
    assert rated(**changes).caps == caps


# --- Neue Prüfungen -----------------------------------------------------------------------------


def test_runtimes_count_like_the_existing_check() -> None:
    def result(*entries: object) -> bool | None:
        return rated(findings={1: Findings(runtimes=entries)}).results[RUNTIMES]  # type: ignore[arg-type]

    ended = php("8.1.30", SUPPORT_ENDED)
    mark = RuntimeMark(SUPPORT_ENDED, "admin", NOW)
    assert result() is None
    assert result(php("9.9.1", SUPPORT_UNKNOWN)) is None
    assert result(php("8.4.1", SUPPORT_OK), php("9.9.1", SUPPORT_UNKNOWN)) is True
    assert result(php("8.4.1", SUPPORT_OK), ended) is False
    assert result(php("8.2.1", SUPPORT_ENDING)) is False
    assert result(php("8.1.30", SUPPORT_ENDED, excluded=True)) is True
    assert result(php("8.1.30", SUPPORT_ENDED, mark=mark)) is True


def test_weak_certificates_share_the_certificate_check() -> None:
    weak = rated(findings={1: Findings(weak_certificates={"AA": ("RSA 1024 Bit",)})})
    assert weak.results[CERTIFICATES] is False
    # Ein unerwarteter Neustart zählt nicht.
    restarted = rated(findings={1: Findings(restarts=("x",))})  # type: ignore[arg-type]
    assert restarted.failed == []


def test_a_server_that_never_reported_passes_nothing() -> None:
    silent = rate(system(1, has_report=False), inputs(findings={}, health={}))  # type: ignore[arg-type]
    assert silent.results[INVENTORY] is False
    assert (silent.passed, silent.applicable) == (0, 1)
    texts = {reason.key: reason.text for reason in skipped_reasons(silent)}
    assert texts[PATCH] == "noch keine Daten"


def test_documentation_follows_the_rules_of_the_gaps() -> None:
    facts = Inventory(
        (
            ServerFact("db01", 1, 11, "", "Betrieb", "Datenbank"),
            ServerFact("db02", 2, 12, "", "Betrieb", "Datenbank, Webserver"),
            ServerFact("app01", 3, 13, "", "Netz", "Proxy"),
            ServerFact("netz", None, 14, "", "Netz", "Proxy"),
            ServerFact("leer", 5),
        ),
        {7: "Proxy"},
    )
    nothing: frozenset = frozenset()
    assert documented_systems(facts, nothing, nothing) == nothing
    # Ein Dokument zu einem Server deckt sein Produkt ab, auf jedem Server mit dem Produkt.
    assert documented_systems(facts, frozenset({("systems", 1)}), nothing) == {1, 2}
    assert documented_systems(facts, nothing, frozenset({"webserver"})) == {2}
    assert documented_systems(facts, frozenset({("software/products", 7)}), nothing) == {3}
    assert rated().results[DOCUMENTATION] is None
    assert rated(documented={2}).results[DOCUMENTATION] is False
    assert rated(documented={1}).results[DOCUMENTATION] is True


def certificate(fingerprint: str, **changes: object) -> ServerCertificate:
    values: dict = {
        "store": "My",
        "fingerprint_sha256": fingerprint,
        "subject": "CN=web",
        "issuer": "CN=Beispiel-CA",
        "not_before": None,
        "not_after": NOW + timedelta(days=100),
        "serial": "01",
        "friendly_name": "",
        "private_key": True,
        "dns_names": (),
    }
    values.update(changes)
    return ServerCertificate(**values)


def test_which_certificates_are_examined() -> None:
    past = NOW - timedelta(days=5)
    items = [
        certificate("ok"),
        certificate("ohne-schluessel", private_key=False),
        certificate("selbst", issuer="CN=web"),
        certificate("alt", not_after=past, thumbprint="AA"),
        certificate("alt-gebunden", not_after=past, thumbprint="BB"),
    ]
    found = [c.fingerprint_sha256 for c in in_use(items, frozenset({"BB"}), NOW)]
    assert found == ["ok", "alt-gebunden"]


# --- Seiten -------------------------------------------------------------------------------------


def entry(pem: bytes, name: str) -> dict:
    """Ein Zertifikat, wie das Sammelskript es meldet."""
    der = x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    return {
        "store": "My",
        "sha256": hashlib.sha256(der).hexdigest().upper(),
        "subject": f"CN={name}",
        "issuer": "CN=Beispiel-CA",
        "not_before": "2026-01-01T00:00:00Z",
        "not_after": (datetime.now(UTC) + timedelta(days=200)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "serial": "0A1B2C",
        "friendly_name": "",
        "private_key": True,
        "dns": [name],
        "der": base64.b64encode(der).decode("ascii"),
    }


@pytest.fixture(scope="module")
def weak_pem() -> bytes:
    return make_pem("kurz.example.org", short_key())


@pytest.fixture(scope="module")
def strong_pem() -> bytes:
    return make_pem("lang.example.org", rsa_key())


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    root = tmp_path / "doku"
    (root / "Netz").mkdir(parents=True)
    (root / "Betrieb").mkdir()
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, "DOCS_ROOT": str(root)}
    return load_settings_api(env)


@pytest.fixture
def portal(settings: Settings) -> Iterator[tuple[TestClient, Database]]:
    with make_client(settings) as client:
        yield client, Database(settings.database_path)


def send(client: TestClient, name: str, **parts: object) -> int:
    data = report(name=name, fqdn=name, addresses=[], **parts)
    answer = client.post(REPORT, json=data, headers=AUTH)
    assert answer.status_code == 200, answer.text
    systems = client.app.state.systems.state.repository.list_systems()  # type: ignore[attr-defined]
    return next(s.id for s in systems if s.name == name)


def windows(name: str, version: str, build: str) -> dict:
    return {
        "family": "windows",
        "name": name,
        "version": version,
        "build": build,
        "last_boot": "2026-11-14T06:00:00Z",
        "last_update": "2026-11-12",
    }


def assign(database: Database, system_id: int, team: str) -> None:
    with database.transaction() as conn:
        name = conn.execute("SELECT name FROM systems WHERE id = ?", (system_id,)).fetchone()[0]
        conn.execute(
            "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (system_id, name, team, STAMP, STAMP),
        )


def document(database: Database, team: str, name: str, system_id: int) -> None:
    with database.transaction() as conn:
        doc = conn.execute(
            "INSERT INTO docs (team, path, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (team, f"{team}/{name}.md", name, STAMP, STAMP),
        ).lastrowid
        conn.execute("INSERT INTO doc_links VALUES (?, 'systems', ?)", (doc, system_id))


def person(
    database: Database, name: str, role: str, *apps: str, teams: tuple[str, ...] = ()
) -> None:
    users = Repository(database)
    users.record_login(users.create_user(name, OTHER, role, apps=list(apps)))
    if teams:
        users.set_teams(name, teams, restricted=True)


def sign_in(client: TestClient, name: str) -> None:
    client.cookies.clear()
    assert login(client, name, OTHER).status_code == 303


def names(page: str) -> list[str]:
    return re.findall(r'<td data-label="Server"><a href="/systems/systems/\d+">([^<]+)</a>', page)


def bar(page: str, name: str) -> str:
    row = page.split(f">{name}</a>")[1].split("</tr>")[0]
    return row.split('<td data-label="Reifegrad">')[1].split("</td>")[0]


def card(page: str) -> str:
    return page.split('<div class="mt-server" id="reifegrad">')[1].split("\n</div>")[0]


def test_weak_certificates_from_the_report_and_the_inventory(
    portal, weak_pem: bytes, strong_pem: bytes
) -> None:
    client, database = portal
    listed_pem = make_pem("inventar.example.org", short_key())
    # Der Server meldet das Zertifikat mit: Es wird selbst gelesen.
    own = send(client, "a.example.org", certificates=[entry(weak_pem, "kurz.example.org")])
    good = send(client, "b.example.org", certificates=[entry(strong_pem, "lang.example.org")])
    # Ohne das Zertifikat selbst entscheidet das Inventar, wenn es dort steht.
    bare = {k: v for k, v in entry(listed_pem, "inventar.example.org").items() if k != "der"}
    other = send(client, "c.example.org", certificates=[bare])
    service = client.app.state.systems.state.checks  # type: ignore[attr-defined]
    systems = client.app.state.systems.state.repository.list_systems()  # type: ignore[attr-defined]

    def weak() -> dict[int, list[tuple[str, ...]]]:
        found = service.assess(systems, datetime.now(UTC))
        return {
            sid: list(item.weak_certificates.values())
            for sid, item in found.items()
            if item.weak_certificates
        }

    assert weak() == {own: [("RSA 1024 Bit",)]}
    assert good not in weak()
    repository = CertificateRepository(database)
    login(client)
    user = repository_user(database)
    repository.add_certificate(
        parse_certificate_file(listed_pem).certificate,
        metadata=CertificateMetadata(label="Kurz", team="Fremd"),
        source_filename=None,
        created_by=user,
    )
    assert weak() == {own: [("RSA 1024 Bit",)], other: [("RSA 1024 Bit",)]}
    # Auch wer den Eintrag des Inventars nicht sehen darf, bekommt dieselbe Bewertung.
    with teamscope.restricted(["Netz"]):
        cert = certificate(":".join(re.findall("..", bare["sha256"])))
        assert list(certificate_weaknesses(database, [cert]).values()) == [("RSA 1024 Bit",)]
    page = client.get(f"/systems/systems/{own}").text
    assert "1 schwach" in card(page)
    assert re.search(r'<span class="pill[^"]*"[^>]*>schwach</span>', page)


def repository_user(database: Database):
    from ..conftest import TEST_PASSWORD

    user = Repository(database).authenticate("admin", TEST_PASSWORD)
    assert user is not None
    return user


def test_the_list_sorts_filters_and_exports(portal, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = portal
    send(client, "gut.example.org")
    old = windows("Windows Server 2012 R2 Standard", "6.3.9600", "9600")
    # Ohne Support und mit fehlgeschlagener Aufgabe: der schwächste.
    task = {"path": "\\Sicherung", "enabled": True, "last_result": 1, "last_run": STAMP}
    send(client, "alt.example.org", os=old, scheduled_tasks=[task])
    login(client)
    page = client.get("/systems/").text
    assert names(page) == ["alt.example.org", "gut.example.org"]
    assert 'href="?sort=reifegrad&amp;dir=asc"' in page or "sort=reifegrad" in page
    assert re.search(r'<progress max="100" value="\d+" aria-hidden="true"></progress>', page)
    assert '<span class="mt-percent">' in bar(page, "gut.example.org")
    up = client.get("/systems/", params={"sort": "reifegrad", "dir": "asc"}).text
    down = client.get("/systems/", params={"sort": "reifegrad", "dir": "desc"}).text
    assert names(up) == names(down)[::-1] == ["alt.example.org", "gut.example.org"]
    # Der Filter nach Stufe: beide Server zusammen verteilen sich auf die Stufen.
    split = {
        band: names(client.get("/systems/", params={"band": band}).text)
        for band in ("gut", "mittel", "schwach", "ohne")
    }
    assert sorted(name for found in split.values() for name in found) == [
        "alt.example.org",
        "gut.example.org",
    ]
    assert split["ohne"] == []
    word = next(band for band, found in split.items() if found.count("alt.example.org"))
    assert f'<span class="visually-hidden">, Stufe {word}' in bar(page, "alt.example.org")
    assert len(names(client.get("/systems/", params={"band": "unsinn"}).text)) == 2

    def export(**params: str) -> list[list[str]]:
        text = client.get("/systems/systems.csv", params=params).content.decode("utf-8-sig")
        return [line.split(";") for line in text.strip().split("\r\n")]

    rows = export(sort="reifegrad", dir="desc")
    assert rows[0][-2:] == ["Reifegrad (%)", "Stufe"]
    assert [row[0] for row in rows[1:]] == ["gut.example.org", "alt.example.org"]
    assert rows[2][-1] == word
    assert [row[0] for row in export(band=word)[1:]] == split[word]


def test_the_bulk_edit_keeps_the_band_filter(portal) -> None:
    client, database = portal
    assign(database, send(client, "a.example.org"), "Betrieb")
    login(client)
    token = csrf_from(client.get("/account").text)
    hits = {}
    for band in ("gut", "mittel", "schwach", "ohne"):
        page = client.get("/systems/", params={"band": band}).text
        data = {"csrf_token": token, "all": "1", "f_band": band, "field": "environment"}
        data |= {"mode": "set", "value": "Test"}
        answer = client.post("/systems/bulk", data=data, follow_redirects=True)
        hits[band] = (names(page), answer.text.count("a.example.org") > 0)
    assert [found for found, _ in hits.values() if found] == [["a.example.org"]]
    assert all(bool(found) == edited for found, edited in hits.values())


def test_the_server_page_names_what_is_missing(portal, monkeypatch: pytest.MonkeyPatch) -> None:
    client, database = portal
    old = windows("Windows Server 2012 R2 Standard", "6.3.9600", "9600")
    system_id = send(client, "alt.example.org", os=old)
    person(database, "leser", ROLE_VIEWER, "systems")
    person(database, "doku", ROLE_USER, "systems", "docs")
    login(client)
    page = card(client.get(f"/systems/systems/{system_id}").text)
    assert re.search(r"\d+ von \d+ Prüfungen erfüllt", page)
    assert (
        '<a href="#pruefungen">Betriebssystem im Support</a>: Support abgelaufen am 10.10.2023'
        in page
    )
    assert f'<a href="/systems/systems/{system_id}/edit">Angaben zum Server vollständig</a>' in page
    assert "Nicht anwendbar (" in page
    assert "Laufzeiten im Support: <span" in page
    assert "/docs/new?" in page
    # Nur-Lesen ohne die Anwendung Dokumentation: derselbe Stand, aber keine Links dorthin.
    sign_in(client, "leser")
    viewer = card(client.get(f"/systems/systems/{system_id}").text)
    assert "/docs/" not in viewer
    assert f"/systems/systems/{system_id}/edit" not in viewer
    assert '<span class="mt-gap-title">Dokumentation vorhanden</span>' in viewer
    count = re.compile(r"\d+ von \d+ Prüfungen")
    assert count.search(viewer)[0] == count.search(page)[0]  # type: ignore[index]
    sign_in(client, "doku")
    assert "/docs/new?" in card(client.get(f"/systems/systems/{system_id}").text)
    # Der Deckel steht an Balken und Seite; ab wann „gut“ gilt, ist hier heruntergesetzt.
    monkeypatch.setattr(maturity, "GOOD", 1)
    monkeypatch.setattr(maturity, "FAIR", 1)
    capped = card(client.get(f"/systems/systems/{system_id}").text)
    assert '<p class="mt-cap">Stufe höchstens mittel: Support des Betriebssystems' in capped
    listed = bar(client.get("/systems/").text, "alt.example.org")
    assert "Stufe mittel, höchstens mittel: Support des Betriebssystems abgelaufen" in listed
    assert "mt-bar-mittel" in listed


def test_the_rating_does_not_depend_on_the_person(portal) -> None:
    client, database = portal
    own = send(client, "netz.example.org", os=server_2025("30000"))
    other = send(client, "betrieb.example.org", os=server_2025("32230"))
    assign(database, own, "Netz")
    assign(database, other, "Betrieb")
    # Ein Dokument eines fremden Teams beschreibt den eigenen Server.
    document(database, "Betrieb", "Geheimplan", own)
    # Der andere Server hat den neueren Stand seit Wochen: Der eigene hinkt hinterher.
    with database.transaction() as conn:
        conn.execute("UPDATE systems SET first_report_at = ?", (STAMP,))
    person(database, "nina", ROLE_USER, "systems", "docs", teams=("Netz",))
    login(client)
    everything = client.get("/systems/").text
    detail = card(client.get(f"/systems/systems/{own}").text)
    sign_in(client, "nina")
    page = client.get("/systems/").text
    assert names(page) == ["netz.example.org"]
    assert bar(page, "netz.example.org") == bar(everything, "netz.example.org")
    own_page = client.get(f"/systems/systems/{own}").text
    assert re.search(r"\d+ von \d+", card(own_page))[0] == re.search(r"\d+ von \d+", detail)[0]  # type: ignore[index]
    assert "Dokumentation vorhanden" not in card(own_page).split("<details")[0]
    assert "Geheimplan" not in own_page
    assert "Geheimplan" not in client.get("/systems/reifegrad").text


def server_2025(revision: str) -> dict:
    return {**windows("Microsoft Windows Server 2025 Standard", "10.0.26100", "26100")} | {
        "revision": revision,
        "last_update": "",
        "reboot_pending": False,
    }


def test_reasons_are_short_and_carry_numbers() -> None:
    rating = rated(
        findings={1: Findings(runtimes=(php("8.1.30", SUPPORT_ENDED),))},
        vulnerabilities={1: {4: 1, 3: 2, 1: 9}},
        health={1: SimpleNamespace(patch=SimpleNamespace(state=STATE_PENDING, urgent=True))},
    )
    assert set(rating.failed) == {PATCH, RUNTIMES, VULNERABILITIES}

    def texts(severities: dict[int, int] | None) -> dict[str, str]:
        facts = Facts(
            Findings(runtimes=(php("8.1.30", SUPPORT_ENDED),)),
            SimpleNamespace(patch=SimpleNamespace(title="Updates offen")),  # type: ignore[arg-type]
            severities=severities,
        )
        return {reason.key: reason.text for reason in failed_reasons(rating, facts)}

    found = texts({4: 1, 3: 2, 1: 9})
    assert found[VULNERABILITIES] == "3 offene Funde"
    assert found[PATCH] == "Updates offen"
    assert found[RUNTIMES].startswith("PHP 8.1")
    # Wer die Schwachstellen nicht sehen darf, erfährt keine Zahl.
    assert texts(None)[VULNERABILITIES] == "offene Funde"


def test_without_a_rating_the_server_stays_last() -> None:
    rows = [("ohne", None), ("halb", results(5, 5)), ("voll", results(5, 0))]
    order = [name for name, _ in by_score(rows, lambda row: row[1])]
    assert order == ["halb", "voll", "ohne"]
    order = [name for name, _ in by_score(rows, lambda row: row[1], descending=True)]
    assert order == ["voll", "halb", "ohne"]


def test_status_buttons_keep_the_other_filters(portal) -> None:
    client, _ = portal
    send(client, "a.example.org")
    send(client, "b.example.org")
    login(client)
    page = client.get("/systems/", params={"mine": "none"}).text
    assert "/systems/?status=inv_extern&amp;mine=none" in page
    # Eine Auswahl ohne Treffer zählt null, der Knopf verschwindet; ohne Auswahl steht er da.
    assert "status=inv_extern" not in client.get("/systems/", params={"mine": "1"}).text
    assert "status=inv_extern" in client.get("/systems/").text
    # „Alle zeigen“ hebt nur den Status auf.
    page = client.get("/systems/", params={"mine": "none", "status": "inv_extern"}).text
    assert 'href="/systems/?mine=none">Alle zeigen</a>' in page
