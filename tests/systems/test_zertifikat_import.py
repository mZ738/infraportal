"""Seit 2.17.0: Zertifikate vom Server ins Zertifikatsinventar übernehmen."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

from infraportal.systems.report_parse import ReportError, parse_report

from ..certificates.conftest import make_bundle
from ..conftest import csrf_from, login
from .conftest import AUTH, REPORT, report

FQDN = "web01.firma.example"


def entry(bundle, **changes: object) -> dict:
    der = bundle.leaf_cert.public_bytes(serialization.Encoding.DER)
    sha = hashlib.sha256(der).hexdigest().upper()
    data = {
        "store": "My",
        "sha256": sha,
        "subject": bundle.leaf_cert.subject.rfc4514_string(),
        "issuer": bundle.leaf_cert.issuer.rfc4514_string(),
        "not_before": "2026-01-01T00:00:00Z",
        "not_after": "2027-01-01T00:00:00Z",
        "private_key": True,
        "dns": [],
        "der": base64.b64encode(der).decode(),
    }
    data.update(changes)
    return data


def test_der_must_match_the_fingerprint() -> None:
    first, second = make_bundle(), make_bundle()
    good = entry(first)
    assert (
        parse_report(report(certificates=[good]))
        .certificates[0]
        .pem.startswith("-----BEGIN CERTIFICATE-----")
    )
    wrong = {**good, "der": entry(second)["der"]}
    with pytest.raises(ReportError, match="passt nicht zum SHA-256"):
        parse_report(report(certificates=[wrong]))
    with pytest.raises(ReportError, match="kein Base64"):
        parse_report(report(certificates=[{**good, "der": "%%%"}]))
    assert parse_report(report(certificates=[{**good, "der": ""}])).certificates[0].der == ""


def server_page(client: TestClient) -> tuple[int, str]:
    page = client.get("/systems/").text
    system_id = int(page.split('href="/systems/systems/')[1].split('"')[0])
    return system_id, client.get(f"/systems/systems/{system_id}").text


def test_select_on_the_server_and_review_each_certificate(client: TestClient) -> None:
    bundles = [make_bundle(), make_bundle(), make_bundle()]
    entries = [entry(b) for b in bundles]
    entries.append({**entry(make_bundle()), "der": "", "private_key": False})
    assert client.post(REPORT, json=report(certificates=entries), headers=AUTH).status_code == 200
    login(client)
    system_id, page = server_page(client)
    assert "Ausgewählte ins Zertifikatsinventar übernehmen" in page
    assert page.count('name="fingerprint"') == 3
    token = csrf_from(page)
    chosen = [e["sha256"] for e in entries[:2]]
    colons = [":".join(c[i : i + 2] for i in range(0, 64, 2)) for c in chosen]
    started = client.post(
        f"/certmanager/import/system/{system_id}",
        data={"csrf_token": token, "fingerprint": colons},
        follow_redirects=False,
    )
    assert started.status_code == 303
    first = started.headers["location"]
    query = parse_qs(urlparse(first).query)
    assert query["back"] == [str(system_id)]
    assert query["of"] == ["2"]
    review = client.get(first).text
    assert "Zertifikat vom Server übernehmen" in review
    assert "(1 von 2)" in review
    assert f'value="{FQDN}"' in review
    assert "Überspringen" in review
    # Erstes speichern: weiter zum zweiten.
    saved = client.post(
        urlparse(first).path,
        data={
            "csrf_token": csrf_from(review),
            "system": FQDN,
            "status": "Aktiv",
            "team": "Betrieb",
            "then": query["then"][0],
            "back": str(system_id),
            "of": "2",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303, saved.text[:500]
    second = saved.headers["location"]
    assert "msg=import_saved" in second
    review = client.get(second).text
    assert "(2 von 2)" in review
    assert "Überspringen" not in review
    # Zweites überspringen: zurück zum Server.
    skipped = client.post(
        urlparse(second).path + "/cancel",
        data={
            "csrf_token": csrf_from(review),
            "skip": "1",
            "then": "",
            "back": str(system_id),
            "of": "2",
        },
        follow_redirects=False,
    )
    assert (
        skipped.headers["location"]
        == f"/systems/systems/{system_id}?msg=certs_imported#certificates"
    )
    _, page = server_page(client)
    assert page.count("im Inventar</a>") == 1
    assert page.count('name="fingerprint"') == 2


def test_nothing_selected_goes_back_with_a_note(client: TestClient) -> None:
    assert (
        client.post(
            REPORT, json=report(certificates=[entry(make_bundle())]), headers=AUTH
        ).status_code
        == 200
    )
    login(client)
    system_id, page = server_page(client)
    done = client.post(
        f"/certmanager/import/system/{system_id}",
        data={"csrf_token": csrf_from(page)},
        follow_redirects=False,
    )
    assert done.headers["location"] == f"/systems/systems/{system_id}?msg=certs_none#certificates"


def test_without_der_there_is_no_import_button(client: TestClient) -> None:
    plain = {**entry(make_bundle()), "der": ""}
    assert client.post(REPORT, json=report(certificates=[plain]), headers=AUTH).status_code == 200
    login(client)
    _, page = server_page(client)
    assert "Ausgewählte ins Zertifikatsinventar übernehmen" not in page


def test_collection_block_sends_only_the_public_certificate() -> None:
    from pathlib import Path

    block = (
        Path(__file__).resolve().parents[2] / "src" / "infraportal" / "systems" / "abfrage.ps1"
    ).read_text(encoding="utf-8")
    assert "[Convert]::ToBase64String($cert.RawData)" in block
    assert "PrivateKey" not in block.replace("HasPrivateKey", "")
    assert "Export(" not in block
