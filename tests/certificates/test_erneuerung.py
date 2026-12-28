"""Seit 3.68.0: Feld „Erneuerung“ und der Alarm „Erneuerung ausgeblieben“."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from infraportal.certificates.repository import (
    CertificateMetadata,
    normalize_renewal,
)
from infraportal.monitoring.metrics import CertificateDue, renewal_family
from infraportal.monitoring.rules import CERTIFICATE_RENEWAL_MISSING, certificate_rules
from infraportal.monitoring.sources import certificate_renewals

from .conftest import PrefixedClient, make_bundle, upload
from .test_sammelbearbeitung import confirm as bulk_confirm
from .test_sammelbearbeitung import post as bulk_post


def test_normalize_renewal() -> None:
    assert normalize_renewal("") == ""
    assert normalize_renewal(" acme ") == "ACME"
    assert normalize_renewal("Adcs") == "ADCS"
    assert normalize_renewal("MANUELL") == "manuell"
    with pytest.raises(ValueError, match="Erneuerung"):
        normalize_renewal("certbot")


def test_validated_metadata_carries_renewal() -> None:
    meta = CertificateMetadata.validated({"team": "Betrieb", "renewal": "acme"})
    assert meta.renewal == "ACME"
    assert meta.renews_itself
    assert not CertificateMetadata.validated({"renewal": "manuell"}).renews_itself


def _new_id(response) -> int:
    return int(response.headers["location"].split("/certificates/", 1)[1].split("?", 1)[0])


def test_form_detail_filter_csv_and_api(logged_in: PrefixedClient) -> None:
    soon = make_bundle("acme.firma.example", not_after=datetime.now(UTC) + timedelta(days=10))
    saved = upload(logged_in, soon.leaf_pem, renewal="ACME")
    assert saved.status_code == 303
    number = _new_id(saved)
    detail = logged_in.get(f"/certificates/{number}").text
    assert "ACME" in detail
    assert "(automatisch)" in detail
    edit = logged_in.get(f"/certificates/{number}/edit").text
    assert '<option value="ACME" selected>' in edit
    listed = logged_in.get("/?renewal=ACME").text
    assert "acme.firma.example" in listed
    assert "acme.firma.example" not in logged_in.get("/?renewal=ADCS").text
    csv = logged_in.get("/certificates.csv").text
    assert "Erneuerung" in csv
    assert ";ACME;" in csv
    other = make_bundle("falsch.firma.example", serial=0x7A)
    rejected = upload(logged_in, other.leaf_pem, renewal="certbot")
    assert rejected.status_code == 400
    assert "Erneuerung: ACME, ADCS, manuell oder leer" in rejected.text


def test_bulk_edit_sets_renewal(logged_in: PrefixedClient) -> None:
    bundle = make_bundle("viele.firma.example", serial=0x7B)
    number = _new_id(upload(logged_in, bundle.leaf_pem))
    done = bulk_confirm(logged_in, [number], field="renewal", value="ADCS")
    assert done.status_code == 303
    state = logged_in.app.state.certificates.state  # type: ignore[attr-defined]
    assert state.repository.get_certificate(number).metadata.renewal == "ADCS"
    wrong = bulk_post(logged_in, [number], field="renewal", value="certbot")
    assert "Erneuerung: ACME, ADCS, manuell oder leer" in wrong.text


def test_alarm_source_and_rule(logged_in: PrefixedClient) -> None:
    now = datetime.now(UTC)
    for name, days, renewal, serial in (
        ("acme.firma.example", 10, "ACME", 0x81),
        ("adcs.firma.example", 3, "ADCS", 0x82),
        ("hand.firma.example", 5, "manuell", 0x83),
        ("spaeter.firma.example", 40, "ACME", 0x84),
    ):
        bundle = make_bundle(name, not_after=now + timedelta(days=days), serial=serial)
        assert upload(logged_in, bundle.leaf_pem, renewal=renewal).status_code == 303
    state = logged_in.app.state.certificates.state  # type: ignore[attr-defined]
    switched_on = replace(state.settings, notify_enabled=True)
    assert (
        certificate_renewals(state.repository, replace(switched_on, notify_enabled=False))(now)
        == []
    )
    found = certificate_renewals(state.repository, switched_on)(now)
    assert sorted((item.name, item.renewal) for item in found) == [
        ("acme.firma.example", "ACME"),
        ("adcs.firma.example", "ADCS"),
    ]
    text = renewal_family(found).render()
    assert "portal_certificate_renewal_missing{" in text
    assert 'erneuerung="ADCS"' in text


def test_family_and_rule_shape() -> None:
    family = renewal_family(
        [CertificateDue(id=5, name="x.firma.example", days_left=-1, renewal="ACME", team="Netz")]
    )
    text = family.render()
    assert 'certificate_id="5"' in text
    assert 'sachgebiet="Netz"' in text
    assert " -1" in text
    assert renewal_family([]).render().count("portal_certificate_renewal_missing{") == 0

    from infraportal.monitoring.config import MonitoringSettings
    from infraportal.monitoring.rules import RuleInputs

    inputs = RuleInputs(
        settings=MonitoringSettings(),
        base_url="https://portal.firma.example",
        forecast_warn_days=30,
        systems=False,
        certificates=True,
        endpoints=False,
    )
    rules = certificate_rules(inputs)
    renewal = next(rule for rule in rules if rule["alert"] == CERTIFICATE_RENEWAL_MISSING)
    assert renewal["expr"] == "portal_certificate_renewal_missing"
    assert renewal["labels"]["severity"] == "critical"  # type: ignore[index]
