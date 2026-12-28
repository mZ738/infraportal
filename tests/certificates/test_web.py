from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from infraportal.certificates.repository import METADATA_COLUMNS
from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.repository import Repository as UserRepository
from infraportal.web import create_app

from ..conftest import register_servers
from .conftest import (
    TEST_PASSWORD,
    CertBundle,
    PrefixedClient,
    confirm,
    csrf_from,
    login,
    make_bundle,
    preview,
    upload,
)

DASH = chr(0x2013)  # Gedankenstrich in "1-20 von 57"


def _detail_id(response) -> int:
    match = re.match(r"/certificates/(\d+)\?", response.headers["location"])
    assert match, response.headers.get("location")
    return int(match.group(1))


def test_security_headers(logged_in: TestClient) -> None:
    response = logged_in.get("/")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def test_upload_shows_parsed_data(logged_in: TestClient, bundle: CertBundle) -> None:
    response = upload(logged_in, bundle.leaf_pem, notes="Reverse Proxy\nTicket OPS-42")
    assert response.status_code == 303
    detail = logged_in.get(response.headers["location"])
    assert "Zertifikat wurde hinzugefügt" in detail.text
    for expected in (
        "app.firma.example",
        "DNS:alt.firma.example",
        "IP:192.0.2.10",
        "Test CA",
        "ECDSA secp256r1",
        "TLS-Server",
        "Ticket OPS-42",
        "0A:1B:2C",
    ):
        assert expected in detail.text

    listing = logged_in.get("/")
    assert "app.firma.example" in listing.text


def test_upload_chain_shows_hint(logged_in: TestClient, bundle: CertBundle) -> None:
    response = upload(logged_in, bundle.chain_pem)
    detail = logged_in.get(response.headers["location"])
    assert "enthielt 2 Zertifikate" in detail.text


def test_duplicate_upload_redirects_to_existing(logged_in: TestClient, bundle: CertBundle) -> None:
    first = _detail_id(upload(logged_in, bundle.leaf_pem))
    second = upload(logged_in, bundle.leaf_der, filename="cert.der")
    assert second.headers["location"] == f"/certificates/{first}?msg=duplicate"


def test_upload_rejects_private_key(logged_in: TestClient, bundle: CertBundle) -> None:
    response = upload(logged_in, bundle.leaf_pem + bundle.key_pem)
    assert response.status_code == 400
    assert "privaten Schlüssel" in response.text
    assert "app.firma.example" not in logged_in.get("/").text


def test_upload_requires_csrf(logged_in: TestClient, bundle: CertBundle) -> None:
    response = logged_in.post(
        "/certificates/preview",
        data={"csrf_token": "x"},
        files={"file": ("c.pem", bundle.leaf_pem, "application/x-pem-file")},
    )
    assert response.status_code == 403


def test_oversized_body_is_rejected(tmp_path, bundle: CertBundle) -> None:
    settings = load_settings(
        {
            "DATABASE_PATH": str(tmp_path / "s.sqlite3"),
            "COOKIE_SECURE": "false",
            "NOTIFY_ENABLED": "false",
            "MAX_UPLOAD_BYTES": "2048",
            "BOOTSTRAP_ADMIN_USERNAME": "admin",
            "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
        }
    )
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/certmanager") as client:
        assert login(client).status_code == 303
        response = upload(client, b"A" * (2048 + 70 * 1024))
        assert response.status_code == 413
        small_but_too_big = upload(client, bundle.leaf_pem + b"\n" * 2048)
        assert small_but_too_big.status_code == 400
        assert "größer als 2 KiB" in small_but_too_big.text


def test_edit_dialog_saves_all_fields_escaped(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    detail = logged_in.get(f"/certificates/{cert_id}")
    assert f'href="{logged_in.url_prefix}/certificates/{cert_id}/edit"' in detail.text

    register_servers(logged_in, "dateiserver.example.com")
    dialog = logged_in.get(f"/certificates/{cert_id}/edit")
    # Eigene Seite seit 1.24.0, kein Dialog über der Detailseite.
    assert "<h1>Angaben bearbeiten</h1>" in dialog.text
    assert "<dialog" not in dialog.text
    response = logged_in.post(
        f"/certificates/{cert_id}/edit",
        data={
            **dict.fromkeys(METADATA_COLUMNS, ""),
            "csrf_token": csrf_from(dialog.text),
            "label": "Appliance  Web",
            "system": "dateiserver.example.com",
            "purpose": "Weboberfläche",
            "owner": "Ops",
            "team": "Betrieb",
            "notes": "<script>alert(1)</script>",
        },
        follow_redirects=True,
    )
    assert "Änderungen wurden gespeichert" in response.text
    for expected in ("Appliance Web", "dateiserver.example.com", "Weboberfläche", "Ops"):
        assert expected in response.text
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert "Appliance Web" in logged_in.get("/").text


def test_edit_rejects_too_long_field(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem, system="alt.example.org"))
    dialog = logged_in.get(f"/certificates/{cert_id}/edit")
    response = logged_in.post(
        f"/certificates/{cert_id}/edit",
        data={
            "csrf_token": csrf_from(dialog.text),
            "label": "x" * 201,
            "system": "neu.example.org",
        },
    )
    assert response.status_code == 400
    assert "Bezeichnung darf höchstens 200 Zeichen" in response.text
    assert 'value="neu.example.org"' in response.text
    assert "alt.example.org" in logged_in.get(f"/certificates/{cert_id}").text


def test_edit_requires_csrf(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    response = logged_in.post(f"/certificates/{cert_id}/edit", data={"label": "x"})
    assert response.status_code == 403


def test_upload_opens_review_dialog_and_saves_only_on_confirm(
    logged_in: TestClient, bundle: CertBundle
) -> None:
    response = preview(logged_in, bundle.leaf_pem)
    assert response.status_code == 303
    review_url = response.headers["location"]
    assert review_url.startswith("/uploads/")

    dialog = logged_in.get(review_url)
    assert '<div class="page-head">' in dialog.text
    assert "<dialog" not in dialog.text
    for expected in (
        'name="label"',
        'name="system"',
        'name="owner"',
        'name="purpose"',
        'name="notes"',
        "DNS:alt.firma.example",
        "Test CA",
    ):
        assert expected in dialog.text
    assert "app.firma.example" not in logged_in.get("/").text

    saved = confirm(
        logged_in, review_url, label="App", system="vm-app.example.org", notes="Ticket OPS-42"
    )
    detail = logged_in.get(saved.headers["location"])
    assert "Zertifikat wurde hinzugefügt" in detail.text
    assert "vm-app.example.org" in detail.text
    assert "Ticket OPS-42" in detail.text
    assert logged_in.get(review_url, follow_redirects=False).headers["location"] == (
        "/certificates/new?msg=upload_expired"
    )


def test_review_cancel_discards_upload(logged_in: TestClient, bundle: CertBundle) -> None:
    review_url = preview(logged_in, bundle.leaf_pem).headers["location"]
    dialog = logged_in.get(review_url)
    response = logged_in.post(
        f"{review_url}/cancel", data={"csrf_token": csrf_from(dialog.text)}, follow_redirects=False
    )
    assert response.headers["location"] == "/"
    assert logged_in.get(review_url, follow_redirects=False).status_code == 303
    assert "app.firma.example" not in logged_in.get("/").text


def test_pending_upload_is_private_to_uploader(settings: Settings, bundle: CertBundle) -> None:
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/certmanager") as alice:
        login(alice)
        UserRepository(Database(settings.database_path)).create_user("bob", "ein-langes-passwort")
        review_url = preview(alice, bundle.leaf_pem).headers["location"]
    with PrefixedClient(app, "/certmanager") as bob:
        assert login(bob, "bob", "ein-langes-passwort").status_code == 303
        response = bob.get(review_url, follow_redirects=False)
        assert response.headers["location"] == "/certificates/new?msg=upload_expired"


def test_replace_prefills_old_values_and_links_both(logged_in: TestClient) -> None:
    old_id = _detail_id(
        upload(
            logged_in,
            make_bundle("app.firma.example", serial=1).leaf_pem,
            label="App-Proxy",
            system="proxy01.example.org",
            owner="Ops",
            purpose="TLS",
            notes="via ACME",
        )
    )
    detail = logged_in.get(f"/certificates/{old_id}")
    assert f'href="{logged_in.url_prefix}/certificates/{old_id}/replace"' in detail.text

    response = preview(
        logged_in, make_bundle("app.firma.example", serial=2).leaf_pem, replaces=old_id
    )
    review_url = response.headers["location"]
    dialog = logged_in.get(review_url)
    for expected in (
        'value="App-Proxy"',
        'value="proxy01.example.org"',
        'value="Ops"',
        'value="TLS"',
        ">via ACME</textarea>",
        "Ersetzt",
    ):
        assert expected in dialog.text

    saved = confirm(
        logged_in, review_url, label="App-Proxy", system="proxy02.example.org", notes="neu"
    )
    new_id = _detail_id(saved)
    new_detail = logged_in.get(saved.headers["location"]).text
    assert "Zertifikat wurde ersetzt" in new_detail
    assert f'href="{logged_in.url_prefix}/certificates/{old_id}"' in new_detail

    old_detail = logged_in.get(f"/certificates/{old_id}").text
    assert f'href="{logged_in.url_prefix}/certificates/{new_id}"' in old_detail
    assert '<dt>Status</dt><dd><span class="pill">Ersetzt</span></dd>' in old_detail
    assert f"/certificates/{old_id}/replace" not in old_detail
    listing = logged_in.get("/").text
    assert f'href="{logged_in.url_prefix}/certificates/{new_id}"' in listing
    assert f'href="{logged_in.url_prefix}/certificates/{old_id}"' not in listing


def test_replace_with_same_certificate_is_rejected(
    logged_in: TestClient, bundle: CertBundle
) -> None:
    old_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    response = preview(logged_in, bundle.leaf_der, filename="c.der", replaces=old_id)
    assert response.status_code == 400
    assert "dasselbe Zertifikat" in response.text


def test_replaced_certificate_cannot_be_replaced_again(logged_in: TestClient) -> None:
    old_id = _detail_id(upload(logged_in, make_bundle(serial=1).leaf_pem))
    first = preview(logged_in, make_bundle(serial=2).leaf_pem, replaces=old_id)
    second = preview(logged_in, make_bundle(serial=3).leaf_pem, replaces=old_id)
    confirm(logged_in, first.headers["location"])

    late = confirm(logged_in, second.headers["location"])
    assert late.headers["location"] == f"/certificates/{old_id}?msg=already_replaced"
    response = logged_in.get(f"/certificates/{old_id}/replace", follow_redirects=False)
    assert response.headers["location"] == f"/certificates/{old_id}?msg=already_replaced"


def test_search(logged_in: TestClient) -> None:
    upload(
        logged_in, make_bundle("alpha.firma.example", serial=1).leaf_pem, system="nas.example.org"
    )
    upload(logged_in, make_bundle("beta.firma.example", serial=2).leaf_pem, notes="Drucker_100%")

    by_name = logged_in.get("/", params={"q": "alpha"}).text
    assert "alpha.firma.example" in by_name
    assert "beta.firma.example" not in by_name

    by_notes = logged_in.get("/", params={"q": "_100%"}).text
    assert "beta.firma.example" in by_notes
    assert "alpha.firma.example" not in by_notes

    wildcard = logged_in.get("/", params={"q": "%"}).text
    assert "alpha.firma.example" not in wildcard


def test_archive_hides_from_default_list(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    page = logged_in.get(f"/certificates/{cert_id}")
    logged_in.post(
        f"/certificates/{cert_id}/archive",
        data={"csrf_token": csrf_from(page.text), "archived": "1"},
    )
    assert "app.firma.example" not in logged_in.get("/").text
    assert "app.firma.example" in logged_in.get("/", params={"archived": 1}).text


def test_delete_with_confirmation(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    confirm = logged_in.get(f"/certificates/{cert_id}/delete")
    assert "Endgültig löschen" in confirm.text
    response = logged_in.post(
        f"/certificates/{cert_id}/delete",
        data={"csrf_token": csrf_from(confirm.text)},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?msg=deleted"
    assert logged_in.get(f"/certificates/{cert_id}").status_code == 404


def test_delete_requires_csrf(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    assert logged_in.post(f"/certificates/{cert_id}/delete", data={}).status_code == 403
    assert logged_in.get(f"/certificates/{cert_id}").status_code == 200


def test_download_pem(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    response = logged_in.get(f"/certificates/{cert_id}/download")
    assert response.content == bundle.leaf_pem
    assert 'filename="app.firma.example.pem"' in response.headers["content-disposition"]


def test_unknown_certificate_404(logged_in: TestClient) -> None:
    assert logged_in.get("/certificates/999").status_code == 404


def test_new_fields_in_review_edit_and_list(logged_in: TestClient) -> None:
    review_url = preview(logged_in, make_bundle("jira.firma.example", serial=7).leaf_pem).headers[
        "location"
    ]
    dialog = logged_in.get(review_url).text
    assert 'name="status" value="Angelegt"' in dialog
    for option in ("Intern", "Extern", "Sonstige", "In Verwendung", "Gelöscht"):
        assert f'<option value="{option}">' in dialog

    saved = confirm(
        logged_in,
        review_url,
        kind="Intern",
        status="In Verwendung",
        team="Plattform",
        products="Jira, Confluence",
    )
    cert_id = _detail_id(saved)
    detail = logged_in.get(f"/certificates/{cert_id}").text
    chip = '<span class="chip">Confluence</span>'
    for expected in ("Intern", "In Verwendung", "Plattform", chip):
        assert expected in detail

    upload(logged_in, make_bundle("other.firma.example", serial=8).leaf_pem, team="Netzwerk")
    filtered = logged_in.get("/", params={"team": "plattform"}).text
    assert "jira.firma.example" in filtered
    assert "other.firma.example" not in filtered
    assert '<option value="Netzwerk"' in filtered
    assert "jira.firma.example" in logged_in.get("/", params={"q": "confluence"}).text


def test_known_values_are_suggested_but_not_for_notes(logged_in: TestClient) -> None:
    upload(
        logged_in,
        make_bundle("a.firma.example", serial=1).leaf_pem,
        team="Plattform",
        products="Jira, Wiki",
        system="vm-a.example.org",
        notes="geheime Notiz",
    )
    review_url = preview(logged_in, make_bundle("b.firma.example", serial=2).leaf_pem).headers[
        "location"
    ]
    dialog = logged_in.get(review_url).text
    for datalist, value in (
        ("team", "Plattform"),
        ("products", "Wiki"),
        ("system", "vm-a.example.org"),
    ):
        block = dialog.split(f'<datalist id="{datalist}-suggestions">', 1)[1].split("</datalist>")[
            0
        ]
        assert f'<option value="{value}">' in block
    assert "geheime Notiz" not in dialog
    assert 'list="notes-suggestions"' not in dialog
    assert 'list="label-suggestions"' not in dialog
    assert '<script src="/-/static/combobox.js?v=' in dialog


def _pfx_upload(client: TestClient, data: bytes, password: str):
    page = client.get("/certificates/new")
    return client.post(
        "/certificates/preview",
        data={"csrf_token": csrf_from(page.text), "file_password": password},
        files={"file": ("app.pfx", data, "application/x-pkcs12")},
        follow_redirects=False,
    )


def test_pkcs12_upload_flow(logged_in: TestClient, bundle: CertBundle, caplog) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs12

    data = pkcs12.serialize_key_and_certificates(
        b"app",
        bundle.leaf_key,
        bundle.leaf_cert,
        None,
        serialization.BestAvailableEncryption(b"Pfx-Passwort-42"),
    )
    missing = _pfx_upload(logged_in, data, "")
    assert missing.status_code == 400
    assert "passwortgeschützt" in missing.text
    wrong = _pfx_upload(logged_in, data, "falsch")
    assert wrong.status_code == 400
    assert "Passwort ist falsch" in wrong.text
    assert "falsch" not in wrong.text.split("Passwort ist falsch", 1)[1][:200]

    caplog.set_level("DEBUG")
    ok = _pfx_upload(logged_in, data, "Pfx-Passwort-42")
    assert ok.status_code == 303
    dialog = logged_in.get(ok.headers["location"]).text
    assert "privaten Schlüssel" in dialog
    assert "Pfx-Passwort-42" not in dialog
    saved = confirm(
        logged_in, ok.headers["location"], workflow="1. Auf proxy01 kopieren\n2. nginx reload"
    )
    detail = logged_in.get(saved.headers["location"]).text
    assert "nginx reload" in detail
    download = logged_in.get(f"/certificates/{_detail_id(saved)}/download").text
    assert "PRIVATE KEY" not in download
    assert "Pfx-Passwort-42" not in caplog.text


def test_workflow_field_is_editable_and_searchable(
    logged_in: TestClient, bundle: CertBundle
) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem, workflow="Ansible-Rolle tls_deploy"))
    dialog = logged_in.get(f"/certificates/{cert_id}/edit").text
    assert ">Ansible-Rolle tls_deploy</textarea>" in dialog
    assert 'list="workflow-suggestions"' not in dialog
    assert "app.firma.example" in logged_in.get("/", params={"q": "tls_deploy"}).text


def test_detail_page_shows_permalink(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    detail = logged_in.get(f"/certificates/{cert_id}").text
    assert (
        f'value="https://certs.example.test/certmanager/certificates/{cert_id}" data-permalink'
        in detail
    )
    assert '<script src="/-/static/permalink.js?v=' in detail
    assert detail.count("/static/permalink.js") == 1
    title = detail.split("<title>", 1)[1].split("</title>", 1)[0]
    assert "<script" not in title


def test_external_dependency_checkbox(logged_in: TestClient) -> None:
    review_url = preview(logged_in, make_bundle("ext.firma.example", serial=91).leaf_pem).headers[
        "location"
    ]
    dialog = logged_in.get(review_url).text
    assert 'type="checkbox" id="field-external_dependency" name="external_dependency"' in dialog
    assert "checked" not in dialog.split('name="external_dependency"', 1)[1].split(">", 1)[0]

    cert_id = _detail_id(confirm(logged_in, review_url, external_dependency="1"))
    detail = logged_in.get(f"/certificates/{cert_id}").text
    assert '<dt>Externe Abhängigkeit</dt><dd><span class="pill external">Ja</span>' in detail
    listing = logged_in.get("/").text
    assert (
        'data-label="Externe Abhängigkeit" class="hide-lt-1050"><span class="pill external"'
        in listing
    )

    edit = logged_in.get(f"/certificates/{cert_id}/edit").text
    assert 'value="1" checked' in edit
    # Browser senden eine nicht angehakte Checkbox gar nicht mit.
    data = {name: "" for name in METADATA_COLUMNS if name != "external_dependency"}
    data["team"] = "Betrieb"
    logged_in.post(f"/certificates/{cert_id}/edit", data={**data, "csrf_token": csrf_from(edit)})
    assert (
        "<dt>Externe Abhängigkeit</dt><dd>Nein</dd>"
        in logged_in.get(f"/certificates/{cert_id}").text
    )

    other = upload(logged_in, make_bundle("int.firma.example", serial=92).leaf_pem)
    assert (
        "<dt>Externe Abhängigkeit</dt><dd>Nein</dd>"
        in logged_in.get(other.headers["location"]).text
    )


def test_replace_keeps_external_dependency(logged_in: TestClient) -> None:
    old_id = _detail_id(upload(logged_in, make_bundle(serial=93).leaf_pem, external_dependency="1"))
    response = preview(logged_in, make_bundle(serial=94).leaf_pem, replaces=old_id)
    dialog = logged_in.get(response.headers["location"]).text
    assert 'name="external_dependency" value="1" checked' in dialog


def _row_names(page: str) -> list[str]:
    return re.findall(r'<td data-label="Name">\s*<a href="[^"]*">([^<]+)</a>', page)


def test_live_filter_markup_and_reset(logged_in: TestClient) -> None:
    prefix = logged_in.url_prefix
    upload(
        logged_in, make_bundle("live.firma.example", serial=71).leaf_pem, team="Netz", kind="Intern"
    )

    plain = logged_in.get("/")
    assert "data-live-filter" in plain.text
    # Seit 1.44.0 sagt eine eigene Statuszeile nur die Trefferzahl an, nicht die ganze Tabelle.
    assert '<div id="results">' in plain.text
    assert 'id="filter-status" class="visually-hidden" role="status"' in plain.text
    assert '<script src="/-/static/filters.js?v=' in plain.text
    # Ohne JavaScript bleibt "Filtern" nutzbar; ohne aktiven Filter kein Zurücksetzen
    assert "data-filter-submit>Suchen</button>" in plain.text
    assert f'href="{prefix}/" data-filter-reset hidden>Filter zurücksetzen</a>' in plain.text
    assert "connect-src 'self'" in plain.headers["content-security-policy"]

    filtered = logged_in.get("/?team=Netz&q=live").text
    assert f'href="{prefix}/" data-filter-reset>Filter zurücksetzen</a>' in filtered
    archived_only = logged_in.get("/?archived=1").text
    assert "data-filter-reset>Filter zurücksetzen" in archived_only

    # Sortierung bleibt beim Zurücksetzen erhalten
    sorted_page = logged_in.get("/?team=Netz&sort=name&dir=desc").text
    assert f'href="{prefix}/?sort=name&amp;dir=desc" data-filter-reset>' in sorted_page

    script = logged_in.get("http://testserver/-/static/filters.js")
    assert script.status_code == 200
    assert "data-live-filter" in script.text


def test_certificate_list_has_pages(logged_in: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Kleine Seitengröße statt 200 Uploads; Logik identisch (seit 1.24.0 Seiten).
    monkeypatch.setattr("infraportal.certificates.web.certificates.LIST_PAGE_SIZE", 2)
    for serial in range(81, 86):
        upload(
            logged_in,
            make_bundle(f"lim{serial}.firma.example", serial=serial).leaf_pem,
            team="Netz",
        )
    prefix = logged_in.url_prefix
    row = 'data-label="Name">'
    first = logged_in.get("/?team=Netz&sort=name").text
    assert first.count(row) == 2
    assert f"1{DASH}2 von 5 Zertifikat(e)" in first
    assert '<nav class="pager" aria-label="Seiten der Zertifikatsliste">' in first
    # Seitenlinks behalten Filter und Sortierung.
    assert f'href="{prefix}/?team=Netz&amp;sort=name&amp;dir=asc&amp;page=2" rel="next"' in first
    second = logged_in.get("/?team=Netz&sort=name&page=2").text
    assert second.count(row) == 2
    assert '<span aria-current="page">2</span>' in second
    assert f'href="{prefix}/?team=Netz&amp;sort=name&amp;dir=asc" rel="prev"' in second
    last = logged_in.get("/?team=Netz&sort=name&page=99").text
    assert last.count(row) == 1
    assert f"5{DASH}5 von 5" in last
    assert logged_in.get("/?team=Netz&page=abc").status_code == 200
    # Filter wechseln führt zurück auf Seite 1 (die Filterleiste trägt keine Seite).
    assert 'name="page"' not in second


def test_list_sorting_via_column_headers(logged_in: TestClient) -> None:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    for serial, name, days in (
        (61, "b.firma.example", 90),
        (62, "a.firma.example", 10),
        (63, "c.firma.example", 400),
    ):
        bundle = make_bundle(name, not_after=now + timedelta(days=days), serial=serial)
        assert upload(logged_in, bundle.leaf_pem).status_code == 303

    page = logged_in.get("/").text
    assert _row_names(page) == ["a.firma.example", "b.firma.example", "c.firma.example"]
    assert 'aria-sort="ascending"' in page
    prefix = logged_in.url_prefix
    # Aktive Standardspalte: nächster Klick kehrt um; andere Spalten starten aufsteigend.
    assert f'href="{prefix}/?sort=days&amp;dir=desc"' in page
    assert f'href="{prefix}/?sort=name&amp;dir=asc"' in page

    descending = logged_in.get("/?sort=days&dir=desc").text
    assert _row_names(descending) == ["c.firma.example", "b.firma.example", "a.firma.example"]
    assert 'aria-sort="descending"' in descending
    # Zurück zur Standardsortierung ohne Parameter.
    assert f'href="{prefix}/"' in descending

    by_name_desc = logged_in.get("/?sort=name&dir=desc").text
    assert _row_names(by_name_desc) == ["c.firma.example", "b.firma.example", "a.firma.example"]


def test_sorting_keeps_filters_and_ignores_unknown_values(logged_in: TestClient) -> None:
    assert (
        upload(
            logged_in, make_bundle("x.firma.example", serial=71).leaf_pem, team="Netz"
        ).status_code
        == 303
    )
    page = logged_in.get("/?team=Netz&q=x&sort=name&dir=desc").text
    prefix = logged_in.url_prefix
    assert f'href="{prefix}/?q=x&amp;team=Netz&amp;sort=name&amp;dir=asc"' in page
    assert '<input type="hidden" name="sort" value="name">' in page
    assert '<input type="hidden" name="dir" value="desc">' in page

    fallback = logged_in.get("/?sort=pem&dir=sideways")
    assert fallback.status_code == 200
    assert 'aria-sort="ascending"' in fallback.text
    assert 'name="sort"' not in fallback.text


def test_system_field_uses_unified_label(logged_in: TestClient, bundle: CertBundle) -> None:
    """Gleiche Beschriftung wie im Firewall-Management (fwinv): "Server / System"."""
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem, system="web01.example.org"))
    detail = logged_in.get(f"/certificates/{cert_id}").text
    assert "<dt>Server / System</dt>" in detail
    assert "<div>web01.example.org" in detail
    dialog = logged_in.get(f"/certificates/{cert_id}/edit")
    assert '<label for="field-system">Server / System <span' in dialog.text
    response = logged_in.post(
        f"/certificates/{cert_id}/edit",
        data={
            **dict.fromkeys(METADATA_COLUMNS, ""),
            "csrf_token": csrf_from(dialog.text),
            # Seit 1.34.0 je Eintrag ein FQDN, also bis 253 Zeichen (vorher 100).
            "system": "a" * 250 + ".org",
        },
    )
    assert response.status_code == 400
    assert "Server / System: ein Eintrag darf höchstens 253 Zeichen lang sein" in response.text


# --- Querverweis Firewall-Management (fwinv) ------------------------------------------------


def test_system_filter_is_exact_and_case_insensitive(
    logged_in: TestClient, bundle: CertBundle
) -> None:
    upload(
        logged_in, make_bundle("a.firma.example", serial=401).leaf_pem, system="web01.example.org"
    )
    upload(
        logged_in, make_bundle("b.firma.example", serial=402).leaf_pem, system="web010.example.org"
    )
    upload(
        logged_in,
        make_bundle("c.firma.example", serial=403).leaf_pem,
        system="db01.example.org",
        notes="web01.example.org",
    )

    page = logged_in.get("/?system=WEB01.EXAMPLE.ORG")
    assert "a.firma.example" in page.text
    assert "b.firma.example" not in page.text
    assert "c.firma.example" not in page.text
    assert "Gefiltert nach Server / System: <strong>WEB01.EXAMPLE.ORG</strong>" in page.text
    assert 'name="system" value="WEB01.EXAMPLE.ORG"' in page.text
    assert f'href="{logged_in.url_prefix}/">Filter entfernen</a>' in page.text
    assert "web01.example.org" in logged_in.get("/?system=web01.example.org&q=a.example").text
    empty = logged_in.get("/?system=gibt-es-nicht")
    assert "Keine Treffer" in empty.text


# --- Härtung aus dem Code-Review -------------------------------------------------------------


def test_every_post_route_requires_csrf(logged_in: TestClient) -> None:
    cert_id = _detail_id(upload(logged_in, make_bundle("csrf.firma.example", serial=91).leaf_pem))
    pending = preview(logged_in, make_bundle("csrf2.firma.example", serial=92).leaf_pem)
    token = pending.headers["location"].rsplit("/", 1)[1]
    routes = [
        "/certificates/preview",
        f"/uploads/{token}",
        f"/uploads/{token}/cancel",
        f"/certificates/{cert_id}/edit",
        f"/certificates/{cert_id}/archive",
        f"/certificates/{cert_id}/delete",
    ]
    for path in routes:
        response = logged_in.post(path, data={"value": "x"}, follow_redirects=False)
        assert response.status_code == 403, path
    assert logged_in.get(f"/certificates/{cert_id}").status_code == 200


def test_static_files_are_cacheable(logged_in: TestClient) -> None:
    static = logged_in.get("/static/style.css")
    assert static.status_code == 200
    assert "no-store" not in static.headers.get("cache-control", "")
    assert logged_in.get("/").headers["cache-control"] == "no-store"


def test_team_is_required_and_named_together_with_the_server_names(
    logged_in: TestClient,
) -> None:
    """Seit 3.45.0: Ohne Sachgebiet sähe ein eingeschränkter Benutzer das Zertifikat nie."""
    review_url = preview(
        logged_in, make_bundle("pflicht.firma.example", serial=93).leaf_pem
    ).headers["location"]
    page = logged_in.get(review_url).text
    label = page[page.index('<label for="field-team">') :].split("</label>", 1)[0]
    assert "(optional)" not in label
    assert " required" in page[page.index('id="field-team"') :].split(">", 1)[0]

    # Beide Fehler auf einmal: Sachgebiet fehlt, Server ist kein FQDN.
    refused = confirm(logged_in, review_url, team="", system="web01")
    assert refused.status_code == 400
    assert "Bitte das Sachgebiet angeben." in refused.text
    assert "ist kein vollständiger Name (FQDN)" in refused.text
    assert 'href="#field-team"' in refused.text

    cert_id = _detail_id(confirm(logged_in, review_url, team="Betrieb"))
    edit = logged_in.get(f"/certificates/{cert_id}/edit").text
    data = dict.fromkeys(METADATA_COLUMNS, "")
    kept = logged_in.post(
        f"/certificates/{cert_id}/edit", data={**data, "csrf_token": csrf_from(edit)}
    )
    assert kept.status_code == 400
    assert "Bitte das Sachgebiet angeben." in kept.text
