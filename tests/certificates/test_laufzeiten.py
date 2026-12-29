"""Seite „Laufzeiten“: öffentliche Zertifikate erkennen, Erneuerungen pro Jahr, Stufen."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtensionOID, NameOID

from infraportal.certificates.certparse import has_embedded_scts, parse_certificate_file
from infraportal.certificates.lifetimes import (
    efforts,
    lead_days,
    lifetime_days,
    public_certificates,
    renewals_per_year,
    stage_on,
)
from infraportal.certificates.repository import CertificateMetadata, CertificateRecord
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_VIEWER
from infraportal.repository import Repository as UserRepository

from .conftest import (
    TEST_PASSWORD,
    PrefixedClient,
    Repository,
    csrf_from,
    login,
    make_bundle,
    upload,
)

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)


def sct_list() -> bytes:
    """Eine SCT-Liste (RFC 6962) mit einem Eintrag, als OCTET STRING."""
    signature = bytes.fromhex("0403") + (8).to_bytes(2, "big") + bytes(8)
    timestamp = (1_767_225_600_000).to_bytes(8, "big")
    sct = b"\x00" + bytes(32) + timestamp + (0).to_bytes(2, "big") + signature
    entry = len(sct).to_bytes(2, "big") + sct
    body = len(entry).to_bytes(2, "big") + entry
    return b"\x04" + bytes([len(body)]) + body


def make_pem(
    name: str, days: int, *, start: datetime | None = None, public: bool = True, ca: bool = False
) -> bytes:
    begin = (start or datetime.now(UTC) - timedelta(days=1)).replace(microsecond=0)
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Beispiel-CA")]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(begin)
        .not_valid_after(begin + timedelta(days=days) - timedelta(seconds=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if public:
        oid = ExtensionOID.PRECERT_SIGNED_CERTIFICATE_TIMESTAMPS
        builder = builder.add_extension(x509.UnrecognizedExtension(oid, sct_list()), False)
    signer = ec.generate_private_key(ec.SECP256R1())
    return builder.sign(signer, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


def record(number: int, pem: bytes, renewal: str = "", **changes: object) -> CertificateRecord:
    facts = vars(parse_certificate_file(pem).certificate)
    base = CertificateRecord(
        **facts,
        id=number,
        source_filename=None,
        metadata=CertificateMetadata(renewal=renewal),
        archived=False,
        replaced_by_id=None,
        predecessor_id=None,
        created_by=None,
        created_at=NOW,
        updated_at=NOW,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def test_public_only_with_embedded_scts() -> None:
    assert has_embedded_scts(make_pem("www.example.org", 90).decode())
    assert not has_embedded_scts(make_pem("srv-app-01.example.org", 90, public=False).decode())
    assert not has_embedded_scts(make_bundle().leaf_pem.decode())


@pytest.mark.parametrize(
    ("issued", "days"),
    [
        (date(2026, 3, 14), None),
        (date(2026, 3, 15), 200),
        (date(2027, 3, 14), 200),
        (date(2027, 3, 15), 100),
        (date(2029, 3, 14), 100),
        (date(2029, 3, 15), 47),
        (date(2035, 1, 1), 47),
    ],
)
def test_stage_by_day_of_issue(issued: date, days: int | None) -> None:
    stage = stage_on(issued)
    assert (stage.max_days if stage else None) == days


def test_lifetime_and_renewals_per_year() -> None:
    assert lifetime_days(record(1, make_pem("a.example.org", 398))) == 398
    assert lifetime_days(record(1, make_pem("a.example.org", 90))) == 90
    assert renewals_per_year(379) == pytest.approx(1.0)
    assert renewals_per_year(47) == pytest.approx(365 / 33)
    assert lead_days(42) == 14
    # Kürzer als der Vorlauf: trotzdem ein Abstand größer null.
    assert renewals_per_year(6) == pytest.approx(365 / 4)


def test_only_active_public_certificates_manual_first() -> None:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    long = make_pem("lang.example.org", 398, start=start)
    short = make_pem("kurz.example.org", 90, start=start)
    records = [
        record(1, short, "ACME"),
        record(2, short),
        record(3, long, "manuell"),
        record(4, short, "ADCS"),
        record(5, long, "manuell", archived=True),
        record(6, long, "manuell", replaced_by_id=3),
        record(7, make_pem("ca.example.org", 398, start=start, ca=True), "manuell"),
        record(8, make_pem("intern.example.org", 398, start=start, public=False), "manuell"),
    ]
    found = public_certificates(records, NOW)
    assert [c.record.id for c in found] == [3, 2, 1, 4]
    # 90 Tage ab 01.12.2026 enden vor dem 15.03.2027, 398 Tage danach.
    assert [c.next_stage.max_days for c in found if c.next_stage] == [100, 200, 200, 200]
    rows, total = efforts(found)
    assert [(r.title, r.certificates) for r in rows] == [
        ("manuell", 1),
        ("nicht angegeben", 1),
        ("ACME (automatisch)", 1),
        ("ADCS-Autoenrollment (automatisch)", 1),
    ]
    assert rows[0].per_year == pytest.approx((365 / 384, 365 / 186, 365 / 86, 365 / 33))
    # Eine Laufzeit unter der Grenze ändert sich nicht.
    assert rows[1].per_year == pytest.approx((365 / 76, 365 / 76, 365 / 76, 365 / 33))
    assert total.certificates == 4
    assert total.per_year[3] == pytest.approx(4 * 365 / 33)


def test_expired_certificate_is_renewed_today() -> None:
    old = make_pem("alt.example.org", 300, start=datetime(2025, 1, 1, tzinfo=UTC))
    found = public_certificates([record(1, old)], NOW)
    assert found[0].next_stage is not None
    assert found[0].next_stage.max_days == 200


def test_page(logged_in: PrefixedClient) -> None:
    empty = logged_in.get("/laufzeiten").text
    assert "Kein aktives öffentliches Zertifikat im Inventar erkannt." in empty
    assert '<a class="button view" href="/certmanager/laufzeiten" aria-current="page">' in empty
    for pem, renewal in (
        (make_pem("acme.example.org", 90), "ACME"),
        (make_pem("hand.example.org", 398), "manuell"),
        (make_pem("intern.example.org", 398, public=False), "manuell"),
    ):
        assert upload(logged_in, pem, renewal=renewal).status_code == 303
    page = logged_in.get("/laufzeiten").text
    assert page.index(">hand.example.org</a>") < page.index(">acme.example.org</a>")
    assert "intern.example.org" not in page
    assert "Von Hand: 1,0 Erneuerungen im Jahr" in page
    assert "11,1 mit höchstens 47 Tagen (Ausstellung ab 15.03.2029)" in page
    assert "Öffentliche Zertifikate ohne eingebettete SCTs werden nicht erkannt." in page
    assert "2 Zertifikat(e)" in page
    assert logged_in.get("/laufzeiten?page=quatsch").status_code == 200


def test_restricted_viewer_sees_only_own_team(
    logged_in: PrefixedClient, repository: Repository, settings: Settings
) -> None:
    upload(logged_in, make_pem("eigen.example.org", 90), team="Betrieb")
    upload(logged_in, make_pem("fremd.example.org", 90), team="Netz")
    users = UserRepository(Database(settings.database_path))
    users.create_user("leser", TEST_PASSWORD, ROLE_VIEWER)
    users.set_teams("leser", ("Betrieb",), restricted=True)
    token = csrf_from(logged_in.get("/").text)
    logged_in.post("http://testserver/logout", data={"csrf_token": token})
    assert login(logged_in, "leser").status_code == 303
    page = logged_in.get("/laufzeiten").text
    assert ">eigen.example.org</a>" in page
    assert ">fremd.example.org</a>" not in page
    assert "1 Zertifikat(e)" in page
