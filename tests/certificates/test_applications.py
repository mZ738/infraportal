"""Feld Anwendung am Zertifikat (seit 1.29.0): Formular, Detailseite, Liste, Filter, Suche."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.certificates.repository import (
    FILTER_COLUMNS,
    LIST_COLUMNS,
    METADATA_COLUMNS,
    CertificateMetadata,
)

from .conftest import make_bundle, upload


def _detail_id(response) -> int:
    return int(response.headers["location"].rsplit("/", 1)[-1].split("?")[0])


def test_field_is_a_filterable_list_next_to_system() -> None:
    assert METADATA_COLUMNS.index("applications") == METADATA_COLUMNS.index("system") + 1
    assert "applications" in LIST_COLUMNS
    assert "applications" in FILTER_COLUMNS
    metadata = CertificateMetadata.validated({"applications": " P01 ,Q01,, p01 "})
    assert metadata.applications == "P01, Q01"
    assert metadata.application_list == ("P01", "Q01")


def test_upload_saves_the_field_and_detail_and_form_show_it(logged_in: TestClient) -> None:
    pem = make_bundle("sap.firma.example", serial=11).leaf_pem
    cert_id = _detail_id(
        upload(logged_in, pem, system="sapsrv01.example.org", applications="P01, Q01")
    )
    detail = logged_in.get(f"/certificates/{cert_id}").text
    assert "<dt>Anwendung</dt>" in detail
    assert '<span class="chip">P01</span>' in detail
    assert '<span class="chip">Q01</span>' in detail
    form = logged_in.get(f"/certificates/{cert_id}/edit").text
    assert 'id="field-applications"' in form
    assert 'value="P01, Q01"' in form


def test_list_filters_and_searches_by_application(logged_in: TestClient) -> None:
    upload(
        logged_in, make_bundle("alpha.firma.example", serial=21).leaf_pem, applications="P01, Q01"
    )
    upload(logged_in, make_bundle("beta.firma.example", serial=22).leaf_pem, applications="Q01")
    upload(logged_in, make_bundle("gamma.firma.example", serial=23).leaf_pem)
    page = logged_in.get("/").text
    assert 'name="applications"' in page
    assert '<option value="P01"' in page

    def names(**params: str) -> list[str]:
        text = logged_in.get("/", params=params).text
        return [n for n in ("alpha", "beta", "gamma") if f"{n}.firma.example" in text]

    assert names(applications="P01") == ["alpha"]
    assert names(applications="Q01") == ["alpha", "beta"]
    assert names(q="P01") == ["alpha"]
    assert names(sort="applications") == ["alpha", "beta", "gamma"]
