from __future__ import annotations

from datetime import timedelta

import pytest

from infraportal import security
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import (
    MAX_NOTES_LENGTH,
    REPLACED_STATUS,
    CertificateMetadata,
    DuplicateCertificateError,
    Repository,
)
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.suggestions import SuggestionStore

from .conftest import CertBundle, make_bundle


def test_password_hash_roundtrip() -> None:
    encoded = security.hash_password("ein-langes-passwort")
    assert encoded.startswith("scrypt$")
    assert security.verify_password("ein-langes-passwort", encoded)
    assert not security.verify_password("ein-langes-passwortX", encoded)
    assert not security.verify_password("x", "kaputt")


def test_duplicate_and_notes_limit(repository: Repository, bundle: CertBundle) -> None:
    user = repository.create_user("ops", "ein-langes-passwort")
    parsed = parse_certificate_file(bundle.leaf_pem).certificate
    cert_id = repository.add_certificate(
        parsed, metadata=CertificateMetadata(), source_filename="a.pem", created_by=user
    )
    with pytest.raises(DuplicateCertificateError) as info:
        repository.add_certificate(
            parsed, metadata=CertificateMetadata(), source_filename=None, created_by=user
        )
    assert info.value.existing_id == cert_id
    with pytest.raises(ValueError, match="Notizen"):
        CertificateMetadata.validated({"notes": "x" * (MAX_NOTES_LENGTH + 1)})


def test_replacing_sets_status_replaced(repository: Repository) -> None:
    user = repository.create_user("ops", "ein-langes-passwort")
    old_id = repository.add_certificate(
        parse_certificate_file(make_bundle("app.firma.example", serial=11).leaf_pem).certificate,
        metadata=CertificateMetadata(status="In Verwendung"),
        source_filename=None,
        created_by=user,
    )
    new_id = repository.add_certificate(
        parse_certificate_file(make_bundle("app.firma.example", serial=12).leaf_pem).certificate,
        metadata=CertificateMetadata(status="In Verwendung"),
        source_filename=None,
        created_by=user,
        replaces_id=old_id,
    )
    old = repository.get_certificate(old_id)
    new = repository.get_certificate(new_id)
    assert old is not None
    assert new is not None
    assert (old.metadata.status, old.archived, old.replaced_by_id) == (
        REPLACED_STATUS,
        True,
        new_id,
    )
    assert (new.metadata.status, new.archived) == ("In Verwendung", False)


def test_status_replaced_is_suggested(repository: Repository, settings: Settings) -> None:
    store = SuggestionStore(Database(settings.database_path), settings.enabled_apps)
    assert REPLACED_STATUS in store.for_forms()["status"]


def test_metadata_normalizes_products_and_whitespace() -> None:
    meta = CertificateMetadata.validated(
        {"products": " Jira ;Confluence,\njira,, Bitbucket ", "label": "  App   Proxy "}
    )
    assert meta.products == "Jira, Confluence, Bitbucket"
    assert meta.product_list == ("Jira", "Confluence", "Bitbucket")
    assert meta.label == "App Proxy"


def test_all_fields_accept_free_text() -> None:
    meta = CertificateMetadata.validated({"kind": "Partner", "status": "Geplant", "team": "X"})
    assert (meta.kind, meta.status, meta.team) == ("Partner", "Geplant", "X")


def test_too_many_or_too_long_products() -> None:
    with pytest.raises(ValueError, match="Produkte: höchstens 20 Einträge"):
        CertificateMetadata.validated({"products": ",".join(f"p{i}" for i in range(21))})
    with pytest.raises(ValueError, match="Produkte: ein Eintrag darf höchstens 100 Zeichen"):
        CertificateMetadata.validated({"products": "x" * 101})


def test_filters_and_distinct_values(repository: Repository) -> None:
    from .conftest import make_bundle

    user = repository.create_user("ops", "ein-langes-passwort")
    for serial, team, status in ((1, "Netzwerk", "In Verwendung"), (2, "Server", "Gelöscht")):
        parsed = parse_certificate_file(
            make_bundle(f"h{serial}.firma.example", serial=serial).leaf_pem
        )
        repository.add_certificate(
            parsed.certificate,
            metadata=CertificateMetadata(team=team, status=status),
            source_filename=None,
            created_by=user,
        )
    assert [c.common_name for c in repository.list_certificates(filters={"team": "Server"})] == [
        "h2.firma.example"
    ]
    assert repository.distinct_values("team") == ["Netzwerk", "Server"]
    with pytest.raises(ValueError, match="Unbekannte"):
        repository.distinct_values("notes; DROP TABLE users")
    with pytest.raises(ValueError, match="Unbekannter Filter"):
        repository.list_certificates(filters={"notes": "x"})


def test_tenant_filter_splits_lists(repository: Repository) -> None:
    """Seit 1.27.0: Filter Mandant; die Auswahl nennt jeden Mandanten einzeln."""
    from .conftest import make_bundle

    user = repository.create_user("ops", "ein-langes-passwort")
    for serial, tenants in ((1, "Mandant A, Mandant B"), (2, "mandant b"), (3, "")):
        parsed = parse_certificate_file(
            make_bundle(f"t{serial}.firma.example", serial=serial).leaf_pem
        )
        repository.add_certificate(
            parsed.certificate,
            metadata=CertificateMetadata(tenants=tenants),
            source_filename=None,
            created_by=user,
        )
    assert repository.distinct_values("tenants") == ["Mandant A", "Mandant B"]
    found = repository.list_certificates(filters={"tenants": "Mandant B"})
    assert sorted(c.common_name for c in found) == ["t1.firma.example", "t2.firma.example"]


@pytest.mark.parametrize(
    ("raw", "expected"), [("1", True), ("on", True), ("", False), ("0", False), ("nein", False)]
)
def test_external_dependency_from_form(raw: str, expected: bool) -> None:
    assert (
        CertificateMetadata.validated({"external_dependency": raw}).external_dependency is expected
    )


def test_external_dependency_roundtrip(repository: Repository, bundle: CertBundle) -> None:
    user = repository.create_user("ops", "ein-langes-passwort")
    parsed = parse_certificate_file(bundle.leaf_pem).certificate
    cert_id = repository.add_certificate(
        parsed,
        metadata=CertificateMetadata(external_dependency=True),
        source_filename=None,
        created_by=user,
    )
    cert = repository.get_certificate(cert_id)
    assert cert is not None
    assert cert.metadata.external_dependency is True
    repository.update_metadata(cert_id, CertificateMetadata())
    updated = repository.get_certificate(cert_id)
    assert updated is not None
    assert updated.metadata.external_dependency is False


def _sorting_fixture(repository: Repository) -> None:
    from datetime import UTC, datetime

    from .conftest import make_bundle

    user = repository.create_user("ops", "ein-langes-passwort")
    now = datetime.now(UTC)
    for serial, name, days, team in (
        (1, "b.firma.example", 90, "netzwerk"),
        (2, "a.firma.example", 10, ""),
        (3, "C.firma.example", 400, "Server"),
    ):
        parsed = parse_certificate_file(
            make_bundle(name, not_after=now + timedelta(days=days), serial=serial).leaf_pem
        )
        repository.add_certificate(
            parsed.certificate,
            metadata=CertificateMetadata(team=team),
            source_filename=None,
            created_by=user,
        )


def test_default_sort_is_days_remaining(repository: Repository) -> None:
    _sorting_fixture(repository)
    names = [c.common_name for c in repository.list_certificates()]
    assert names == ["a.firma.example", "b.firma.example", "C.firma.example"]
    names = [c.common_name for c in repository.list_certificates(descending=True)]
    assert names == ["C.firma.example", "b.firma.example", "a.firma.example"]


def test_sort_by_name_is_case_insensitive_and_empty_values_last(repository: Repository) -> None:
    _sorting_fixture(repository)
    by_name = [c.common_name for c in repository.list_certificates(sort="name")]
    assert by_name == ["a.firma.example", "b.firma.example", "C.firma.example"]
    by_team = [c.common_name for c in repository.list_certificates(sort="team")]
    assert by_team == ["b.firma.example", "C.firma.example", "a.firma.example"]
    by_team_desc = [
        c.common_name for c in repository.list_certificates(sort="team", descending=True)
    ]
    assert by_team_desc == ["C.firma.example", "b.firma.example", "a.firma.example"]


def test_archived_stay_last_and_unknown_sort_rejected(repository: Repository) -> None:
    _sorting_fixture(repository)
    first = repository.list_certificates()[0]
    repository.set_archived(first.id, True)
    names = [c.common_name for c in repository.list_certificates(include_archived=True)]
    assert names == ["b.firma.example", "C.firma.example", "a.firma.example"]
    with pytest.raises(ValueError, match="Unbekannte Sortierung"):
        repository.list_certificates(sort="pem; DROP TABLE users")
