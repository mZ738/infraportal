"""Alarm-Korrelation (seit 3.67.0): Folgealarme unter ihrer Ursache, Unterdrückung entlang
der Kette „Hängt ab von“."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from infraportal.db import Database
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient
from infraportal.monitoring.correlation import ancestry, group, inhibit_rules
from infraportal.monitoring.generate import ALERTMANAGER_FILE, render_all
from infraportal.monitoring.probes import ProbeRepository
from infraportal.monitoring.receivers import ReceiverStore
from infraportal.monitoring.rules import PARENT_DOWN, SERVER_DOWN
from infraportal.repository import ROLE_USER

from .test_erreichbarkeit import _system
from .test_erreichbarkeit import database as database
from .test_monitoring import NOW, _inputs, _user, bundle_portal  # noqa: F401 - Fixtures
from .test_monitoring import store as store


def _alert(
    fingerprint: str, name: str, server: str, *, by: tuple[str, ...] = (), **labels
) -> Alert:
    severity = "none" if name == PARENT_DOWN else labels.pop("severity", "critical")
    return Alert(
        fingerprint=fingerprint,
        labels={"alertname": name, "server": server, "severity": severity, **labels},
        annotations={"summary": f"{name} {server}"},
        starts_at=NOW,
        state="suppressed" if by else "active",
        silenced_by=(),
        inhibited_by=by,
    )


def _scene() -> list[Alert]:
    """Gateway fällt aus; dahinter der Hypervisor, dahinter eine VM mit vollem Laufwerk."""
    return [
        _alert("gw", SERVER_DOWN, "gw.example.test"),
        _alert("gw-p", PARENT_DOWN, "gw.example.test", parent="gw.example.test"),
        _alert("hv", SERVER_DOWN, "hv.example.test", by=("gw-p",)),
        _alert("hv-p", PARENT_DOWN, "hv.example.test", parent="hv.example.test", by=("gw-p",)),
        _alert("vm", SERVER_DOWN, "vm.example.test", by=("hv-p",)),
        _alert("vm-disk", "LaufwerkVoll", "vm.example.test", by=("vm",), severity="warning"),
        _alert("other", "LaufwerkVoll", "db.example.test", severity="warning"),
    ]


def test_followers_hang_under_the_topmost_visible_cause() -> None:
    groups = group(_scene())
    assert [g.alert.fingerprint for g in groups] == ["gw", "other"]
    assert [f.fingerprint for f in groups[0].followers] == ["hv", "vm", "vm-disk"]
    assert groups[1].followers == []


def test_follower_without_a_visible_cause_stays_in_the_list() -> None:
    # Die Ursache ist quittiert und steht deshalb nicht mehr in der Liste.
    alerts = [_alert("vm-disk", "LaufwerkVoll", "vm.example.test", by=("weg",))]
    groups = group(alerts)
    assert [g.alert.fingerprint for g in groups] == ["vm-disk"]


def test_cause_later_in_the_list_still_collects_its_followers() -> None:
    alerts = [
        _alert("disk", "LaufwerkVoll", "vm.example.test", by=("vm",), severity="critical"),
        _alert("vm", SERVER_DOWN, "vm.example.test"),
    ]
    groups = group(alerts)
    assert [g.alert.fingerprint for g in groups] == ["vm"]
    assert [f.fingerprint for f in groups[0].followers] == ["disk"]


def test_ancestry_follows_the_chain_and_stops_at_rings() -> None:
    names = {1: "vm", 2: "hv", 3: "gw", 4: "a", 5: "b"}
    parents = {1: 2, 2: 3, 4: 5, 5: 4}
    chains = dict(ancestry(parents, names))
    assert chains["vm"] == ("hv", "gw")
    assert chains["hv"] == ("gw",)
    assert chains["a"] == ("b",)
    assert chains["b"] == ("a",)


def test_inhibit_rule_silences_every_alert_of_the_dependent_server() -> None:
    (rule,) = inhibit_rules([("vm.example.test", ("hv.example.test", 'gw"x'))])
    assert rule["target_matchers"] == ['source="portal"', 'server="vm.example.test"']
    source = cast("list[str]", rule["source_matchers"])
    assert source[0] == f'alertname="{SERVER_DOWN}"'
    # Punkte sind im regulären Ausdruck maskiert, Anführungszeichen im Matcher.
    pattern = source[1].removeprefix('server=~"').removesuffix('"')
    pattern = pattern.replace('\\"', '"').replace("\\\\", "\\")
    assert re.fullmatch(pattern, "hv.example.test")
    assert not re.fullmatch(pattern, "hvXexample.test")
    assert re.fullmatch(pattern, 'gw"x')


def test_generated_config_carries_the_dependency_rules(
    tmp_path: Path, store: ReceiverStore
) -> None:
    inputs = replace(
        _inputs(tmp_path, store), dependencies=[("vm.example.test", ("hv.example.test",))]
    )
    config = render_all(inputs).files[ALERTMANAGER_FILE]
    data = json.loads(config.split("\n", 2)[2])
    targets = [r["target_matchers"] for r in data["inhibit_rules"]]
    assert ['source="portal"', 'server="vm.example.test"'] in targets


def test_chain_names_cover_children_and_parents(database: Database) -> None:
    vm = _system(database, "vm.example.test")
    hv = _system(database, "hv.example.test", "10.0.0.2")
    _system(database, "einzeln.example.test", "10.0.0.3")
    probes = ProbeRepository(database)
    probes.set_parent(vm, hv)
    assert ancestry(probes.parents(), probes.chain_names()) == [
        ("vm.example.test", ("hv.example.test",))
    ]


def test_alert_page_shows_followers_under_the_cause(
    bundle_portal,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, settings = bundle_portal
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: _scene())
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [])
    _user(client, settings, "schreibt", ROLE_USER)
    page = client.get("/monitoring/").text
    assert "3 Folgealarme unter ihrer Ursache" in page
    assert "3 Folgealarme \N{EN DASH} still, solange die Ursache besteht" in page
    assert "LaufwerkVoll vm.example.test" in page
    # Der Alarm ohne Stufe für die Kette steht nirgends als eigener Eintrag.
    assert f"{PARENT_DOWN} gw.example.test" not in page
    flat = client.get("/monitoring/?show=all").text
    assert "still, solange die Ursache besteht" not in flat
    assert flat.count('class="pill severity-warning"') == 2
    assert 'class="pill severity-none"' not in flat
