"""Stufen der Ablaufbenachrichtigung. Den Versand macht seit 3.0.0 der Alertmanager; seine
Regeln und Messwerte prüft tests/monitoring/test_monitoring.py."""

from datetime import timedelta

import pytest

from infraportal.certificates.config import SmtpConfig
from infraportal.certificates.notify import EXPIRED_STAGE, determine_stage

THRESHOLDS = (30, 14, 7, 1)


@pytest.mark.parametrize(
    ("remaining", "expected"),
    [
        (timedelta(days=31), None),
        (timedelta(days=30), (30, [])),
        (timedelta(days=20), (30, [])),
        (timedelta(days=14), (14, [30])),
        (timedelta(days=5), (7, [30, 14])),
        (timedelta(hours=1), (1, [30, 14, 7])),
        (timedelta(0), (EXPIRED_STAGE, [30, 14, 7, 1])),
        (timedelta(days=-3), (EXPIRED_STAGE, [30, 14, 7, 1])),
    ],
)
def test_determine_stage(remaining: timedelta, expected: tuple[int, list[int]] | None) -> None:
    assert determine_stage(remaining, THRESHOLDS) == expected


def test_secrets_not_in_repr() -> None:
    smtp = SmtpConfig(
        host="mail.example.test",
        port=587,
        security="starttls",
        username="u",
        password="geheim-smtp",
        sender="a@example.test",
    )
    assert "geheim-smtp" not in repr(smtp)
