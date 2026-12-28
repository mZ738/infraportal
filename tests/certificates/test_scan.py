"""Seit 3.68.0: eine Liste Host:Port einmal scannen."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from infraportal.certificates.monitoring import (
    RESULT_BLOCKED,
    RESULT_OK,
    MonitorService,
    ProbeResult,
)
from infraportal.certificates.scan import MAX_SCAN, ScanEntry, parse_entries, scan

from .conftest import CertBundle, PrefixedClient, confirm, csrf_from, make_bundle
from .test_monitoring import FakeProbe, monitor  # noqa: F401 - Fixture


def test_parse_entries_accepts_common_spellings() -> None:
    entries, errors = parse_entries(
        "web01.firma.example\napp01.firma.example:8443, 10.0.0.15:636;"
        " [fd00::15]:8443 fd00::16 https://Portal.Firma.Example:9443/login web01.firma.example"
    )
    assert errors == []
    assert entries == [
        ScanEntry("web01.firma.example", 443),
        ScanEntry("app01.firma.example", 8443),
        ScanEntry("10.0.0.15", 636),
        ScanEntry("fd00::15", 8443),
        ScanEntry("fd00::16", 443),
        ScanEntry("portal.firma.example", 9443),
    ]
    assert entries[3].endpoint == "[fd00::15]:8443"


def test_parse_entries_reports_bad_entries_and_limits() -> None:
    entries, errors = parse_entries("ok.firma.example bad_host!:443 x.example:99999")
    assert entries == [ScanEntry("ok.firma.example", 443)]
    assert len(errors) == 2
    assert parse_entries("   ")[1] == ["Bitte mindestens eine Adresse angeben."]
    many = " ".join(f"h{i}.firma.example" for i in range(MAX_SCAN + 1))
    entries, errors = parse_entries(many)
    assert len(entries) == MAX_SCAN + 1
    assert errors[-1].startswith(f"Höchstens {MAX_SCAN} Adressen")


def test_scan_marks_inventory_and_monitoring(bundle: CertBundle) -> None:
    probe = FakeProbe()
    probe.answers["a.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.5", bundle.leaf_der)
    probe.answers["b.firma.example"] = ProbeResult(RESULT_BLOCKED, "Adresse nicht erlaubt")
    rows = scan(
        [ScanEntry("a.firma.example", 443), ScanEntry("b.firma.example", 443)],
        lambda host, port, timeout: probe(host, port, timeout, None),  # type: ignore[arg-type]
        inventory=lambda fingerprint: 7,
        monitored={("b.firma.example", 443)},
    )
    assert [row.result for row in rows] == [RESULT_OK, RESULT_BLOCKED]
    assert rows[0].certificate_id == 7
    assert "app.firma.example" in rows[0].subject
    assert rows[0].not_after is not None
    assert rows[1].monitored
    assert rows[1].certificate_id is None


def _save_in_queue(client: PrefixedClient, url: str):
    """Wie ``confirm``, aber mit den versteckten Feldern der Warteschlange."""
    query = parse_qs(urlsplit(url).query)
    return confirm(client, url, then=query.get("then", [""])[0], of=query.get("of", ["1"])[0])


def _scan(client: PrefixedClient, text: str):
    page = client.get("/monitoring/scan")
    assert page.status_code == 200
    return client.post(
        "/monitoring/scan", data={"csrf_token": csrf_from(page.text), "addresses": text}
    )


def test_scan_page_shows_result_and_creates_targets(
    monitor: MonitorService,  # noqa: F811
    logged_in: PrefixedClient,
    bundle: CertBundle,
) -> None:
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    probe.answers["app.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.5", bundle.leaf_der)
    page = _scan(logged_in, "app.firma.example\nneu.firma.example:8443\nkaputt!")
    assert page.status_code == 200
    assert "erreichbar" in page.text
    assert "Nr. 1" in page.text  # steht im Inventar (hochgeladen von der Fixture)
    assert "Übersprungen" in page.text  # „kaputt!“
    assert "neu.firma.example:8443" in page.text
    done = logged_in.post(
        "/monitoring/scan/apply",
        data={
            "csrf_token": csrf_from(page.text),
            "action": "watch",
            "endpoint": ["neu.firma.example:8443"],
        },
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert done.headers["location"].endswith("/monitoring?msg=targets_added")
    assert ("neu.firma.example", 8443) in {(t.host, t.port) for t in monitor.targets()}


def test_scan_imports_missing_certificates_through_the_review(
    monitor: MonitorService,  # noqa: F811
    logged_in: PrefixedClient,
) -> None:
    fresh = make_bundle("neu.firma.example", serial=0x5CA4)
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    probe.answers["neu.firma.example"] = ProbeResult(RESULT_OK, "", "10.0.0.9", fresh.leaf_der)
    page = _scan(logged_in, "neu.firma.example tot.firma.example")
    assert '<span class="badge warning">fehlt</span>' in page.text
    moved = logged_in.post(
        "/monitoring/scan/apply",
        data={
            "csrf_token": csrf_from(page.text),
            "action": "import",
            "endpoint": ["neu.firma.example:443", "tot.firma.example:443"],
        },
        follow_redirects=False,
    )
    assert moved.status_code == 303
    location = moved.headers["location"]
    path = urlsplit(location).path
    assert "/uploads/" in path
    assert parse_qs(urlsplit(location).query)["of"] == ["1"]
    review = logged_in.get(location.split("/certmanager", 1)[-1])
    assert "Scan neu.firma.example:443" in review.text
    saved = confirm(logged_in, location.split("/certmanager", 1)[-1])
    assert saved.status_code == 303
    assert saved.headers["location"].endswith("/certificates/2?msg=added")
    again = _scan(logged_in, "neu.firma.example")
    assert '<span class="badge warning">fehlt</span>' not in again.text
    assert "Nr. 2" in again.text


def test_scan_import_walks_the_whole_queue(
    monitor: MonitorService,  # noqa: F811
    logged_in: PrefixedClient,
) -> None:
    probe: FakeProbe = monitor.probe  # type: ignore[assignment]
    for index, name in enumerate(("eins", "zwei", "drei")):
        cert = make_bundle(f"{name}.firma.example", serial=0x6000 + index)
        probe.answers[f"{name}.firma.example"] = ProbeResult(
            RESULT_OK, "", "10.0.0.2", cert.leaf_der
        )
    page = _scan(logged_in, "eins.firma.example zwei.firma.example drei.firma.example")
    moved = logged_in.post(
        "/monitoring/scan/apply",
        data={
            "csrf_token": csrf_from(page.text),
            "action": "import",
            "endpoint": [
                "eins.firma.example:443",
                "zwei.firma.example:443",
                "drei.firma.example:443",
            ],
        },
        follow_redirects=False,
    )
    first = moved.headers["location"].split("/certmanager", 1)[-1]
    review = logged_in.get(first)
    assert "(1 von 3)" in review.text
    assert "Überspringen" in review.text
    assert "Alle abbrechen" in review.text
    second = _save_in_queue(logged_in, first).headers["location"].split("/certmanager", 1)[-1]
    assert "/uploads/" in second
    assert "(2 von 3)" in logged_in.get(second).text
    skip_page = logged_in.get(second)
    skipped = logged_in.post(
        second.split("?", 1)[0] + "/cancel",
        data={
            "csrf_token": csrf_from(skip_page.text),
            "then": parse_qs(urlsplit(second).query)["then"][0],
            "of": "3",
            "skip": "1",
        },
        follow_redirects=False,
    )
    third = skipped.headers["location"].split("/certmanager", 1)[-1]
    assert "(3 von 3)" in logged_in.get(third).text
    last = _save_in_queue(logged_in, third)
    # Nach dem letzten: die Seite des Zertifikats, wie nach jedem Hochladen.
    assert "/certificates/" in last.headers["location"]
    assert last.headers["location"].endswith("?msg=added")
    names = _scan(logged_in, "eins.firma.example zwei.firma.example drei.firma.example").text
    assert names.count('<span class="badge warning">fehlt</span>') == 1  # „zwei“ übersprungen


def test_scan_without_choice_and_too_many(
    monitor: MonitorService,  # noqa: F811
    logged_in: PrefixedClient,
) -> None:
    page = _scan(logged_in, "tot.firma.example")
    nothing = logged_in.post(
        "/monitoring/scan/apply",
        data={
            "csrf_token": csrf_from(page.text),
            "action": "watch",
            "addresses": "tot.firma.example",
        },
    )
    assert nothing.status_code == 400
    assert "Bitte mindestens eine Adresse ankreuzen." in nothing.text
    too_many = _scan(logged_in, " ".join(f"h{i}.firma.example" for i in range(MAX_SCAN + 1)))
    assert too_many.status_code == 400
