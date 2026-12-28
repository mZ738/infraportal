"""Seit 3.63.0: Das Formular eines Abonnements zeigt, was der Bereich meldet (preview.py)."""

from __future__ import annotations

from pathlib import Path

from infraportal.config import load_settings
from infraportal.monitoring.rules import AREA_TITLES, RuleInputs, rule_file
from infraportal.notifications.preview import DESCRIPTIONS, Preview, previews

from ..conftest import base_env, csrf_from, login, make_client
from .test_benachrichtigungen_3440 import OTHER, Stores


def everything(tmp_path: Path) -> RuleInputs:
    settings = load_settings(base_env(tmp_path))
    return RuleInputs(
        settings=settings.monitoring,
        base_url="https://portal.example.test",
        forecast_warn_days=14,
        systems=True,
        certificates=True,
        endpoints=True,
        probes=True,
        vulnerability_fetch_days=3,
        ad_groups=True,
        automic=True,
        automic_silence_minutes=60,
        licenses=True,
        licenses_failures=3,
        push_checks=True,
        sap=True,
    )


def test_every_rule_with_an_area_has_a_sentence(tmp_path: Path) -> None:
    """Eine neue Regel ohne Satz fiele im Formular als nackter Regelname auf: hier schon."""
    inputs = everything(tmp_path)
    names = {
        rule["alert"]
        for group in rule_file(inputs)["groups"]  # type: ignore[union-attr]
        for rule in group["rules"]
        if rule["labels"].get("bereich")
    }
    # Die dynamische CPU-Warnung ist in der Vorgabe aus und kommt nur mit der Einstellung dazu.
    assert names - set(DESCRIPTIONS) == set()
    assert set(DESCRIPTIONS) - names <= {"CpuAuslastungUngewoehnlich"}
    found = previews(inputs)
    assert set(found) == set(AREA_TITLES)
    for rows in found.values():
        assert rows
        assert all(row.severities and row.text != row.name for row in rows)
    # Betriebsalarme des Portals tragen keinen Bereich und stehen in keiner Vorschau.
    listed = {row.name for rows in found.values() for row in rows}
    assert "PortalNichtAbfragbar" not in listed
    assert "ZuliefererMeldetNicht" not in listed


def test_severities_are_merged_and_critical_comes_first(tmp_path: Path) -> None:
    server = {row.name: row for row in previews(everything(tmp_path))["server"]}
    assert server["LaufwerkFastVoll"].severities == ("critical", "warning")
    assert server["PatchdayFehlt"].severities == ("warning",)
    assert server["PatchdayFehlt"].reaches("warning")
    assert not server["PatchdayFehlt"].reaches("critical")
    assert server["LaufwerkFastVoll"].reaches("critical")
    rows = previews(everything(tmp_path))["server"]
    first_warning_only = next(i for i, row in enumerate(rows) if "critical" not in row.severities)
    assert all("critical" not in row.severities for row in rows[first_warning_only:])
    assert Preview("X", "x", ("critical",)).reaches("warning")


def test_only_what_this_installation_sends(tmp_path: Path) -> None:
    inputs = everything(tmp_path)
    off = RuleInputs(
        settings=inputs.settings,
        base_url=None,
        forecast_warn_days=14,
        systems=False,
        certificates=False,
        endpoints=False,
        push_checks=False,
    )
    assert previews(off) == {}


def test_the_form_shows_what_the_area_reports(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        stores = Stores(tmp_path)
        stores.user("leitung", apps=("licenses",))
        assert login(client, "leitung", OTHER).status_code == 303
        csrf_from(client.get("/account").text)
        choose = client.get("/account/notifications/subscriptions/new").text
        assert "<h3>Was die Bereiche melden</h3>" in choose
        assert "Eine Lizenz läuft bald ab oder ist abgelaufen." in choose
        # Nur Bereiche, die der Benutzer sehen darf.
        assert "Der Server ist nicht erreichbar." not in choose
        form = client.get("/account/notifications/subscriptions/new", params={"area": "lizenzen"})
        assert form.status_code == 200
        text = form.text
        assert "<h2>Das kommt als Benachrichtigung</h2>" in text
        assert "Eine Lizenz oder ein Pool ist überbucht." in text
        assert '<span class="tag danger">kritisch</span>' in text
        assert "kommt mit „nur kritisch“ nicht" not in text  # Vorgabe: Warnung und kritisch
        assert "Der Server ist nicht erreichbar." not in text
