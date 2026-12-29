"""Ein Alarm kommt je Ziel einmal, auch wenn ihn mehrere Gründe treffen, und nie gar nicht.

Der Alertmanager läuft hier nicht. ``receivers_of`` bildet nach, wie er seinen Baum durchläuft
(Doku des Alertmanagers, „Route“): Ohne ``continue`` endet die Suche beim ersten passenden Kind;
passt kein Kind, gilt die Route selbst. Passt eine Route mehrfach, zählt sie mehrfach.
"""

from __future__ import annotations

import itertools
import json
import re
from pathlib import Path

import pytest

from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.generate import (
    ALERTMANAGER_FILE,
    NULL_RECEIVER,
    GenerateInputs,
    render_all,
)
from infraportal.monitoring.receivers import KIND_WEBHOOK, Receiver, ReceiverInput
from infraportal.monitoring.rules import RuleInputs
from infraportal.notifications.routing import Personal, once
from infraportal.notifications.store import Recipient, Subscription, UserReceiver

from .test_benachrichtigungen_3440 import STAMP, Stores, subscription

ANNA = "benutzer-1-ziel-1"
ANNA_SECOND = "benutzer-1-ziel-2"
BEN = "benutzer-2-ziel-3"
_MATCHER = re.compile(r'(\w+)(=~|!~|!=|=)"(.*)"', re.DOTALL)


def _matches(matchers: list[str], labels: dict[str, str]) -> bool:
    for raw in matchers:
        found = _MATCHER.fullmatch(raw)
        assert found is not None, raw
        name, sign, value = found.groups()
        value = value.replace('\\"', '"').replace("\\\\", "\\")
        actual = labels.get(name, "")
        hit = actual == value if sign in ("=", "!=") else bool(re.fullmatch(value, actual))
        if hit == sign.startswith("!"):
            return False
    return True


def _nodes(route: dict, labels: dict[str, str]) -> list[dict]:
    if not _matches(route.get("matchers", []), labels):
        return []
    found: list[dict] = []
    for child in route.get("routes", []):
        hits = _nodes(child, labels)
        found += hits
        if hits and not child.get("continue"):
            break
    return found or [route]


def receivers_of(config: dict, **labels: str) -> list[str]:
    """Empfänger eines Alarms, je Nachricht einmal; der Empfänger ohne Zustellung fehlt."""
    alert = {"source": "portal", "alertname": "PatchdayFehlt", "severity": "warning", **labels}
    names = [str(node["receiver"]) for node in _nodes(config["route"], alert)]
    return sorted(name for name in names if name != NULL_RECEIVER)


def _receiver(number: int, user_id: int, *, default: bool = True) -> UserReceiver:
    return UserReceiver(
        id=number,
        name=f"Ziel {number}",
        kind=KIND_WEBHOOK,
        address="",
        has_secret=True,
        has_token=False,
        min_severity="warning",
        watchdog=False,
        enabled=True,
        updated_at=STAMP,
        user_id=user_id,
        is_default=default,
    )


def _config(
    tmp_path: Path,
    *subscriptions: Subscription,
    owners: tuple[tuple[int, int, str], ...] = (),
    targets: tuple[Receiver, ...] = (),
) -> dict:
    settings = MonitoringSettings(
        config_dir=str(tmp_path / "monitoring"),
        prometheus_url="http://prometheus:9090",
        alertmanager_url="http://alertmanager:9093",
        scrape_url="http://portal:8080/api/v1/monitoring/metrics",
    )
    apps = frozenset({"systems", "certificates", "automic"})
    rendered = render_all(
        GenerateInputs(
            settings=settings,
            rules=RuleInputs(settings, "https://portal.example.test", 30, True, True, False),
            receivers=list(targets),
            receiver_secrets=lambda _: ("https://hook.example.test/verwaltung", ""),
            smtp=None,
            base_url="https://portal.example.test",
            personal=Personal(
                receivers=[_receiver(1, 1), _receiver(2, 1, default=False), _receiver(3, 2)],
                subscriptions=subscriptions,
                recipients={
                    1: Recipient("anna", False, False, apps),
                    2: Recipient("ben", False, False, apps),
                },
                owners=owners,
            ),
            user_receiver_secrets=lambda r: (f"https://hook.example.test/{r.id}", ""),
        )
    )
    return json.loads(rendered.files[ALERTMANAGER_FILE].split("\n", 2)[2])


def _sub(number: int, **changes: object) -> Subscription:
    return subscription(**{"id": number, "area": "server", **changes})


SERVER_ALERT = {
    "bereich": "server",
    "server": "app01",
    "server_id": "7",
    "sachgebiet": "Betrieb",
    "mandanten": "|A|B|",
}


def test_responsible_and_subscribed_to_the_same_target_comes_once(tmp_path: Path) -> None:
    config = _config(tmp_path, _sub(1), owners=((7, 1, "warning"),))
    for severity in ("critical", "warning"):
        assert receivers_of(config, **SERVER_ALERT, severity=severity) == [ANNA]
    # Ein fremder Server kommt weiter über das Abonnement.
    assert receivers_of(config, **{**SERVER_ALERT, "server_id": "8"}) == [ANNA]


def test_what_only_one_reason_covers_still_arrives(tmp_path: Path) -> None:
    # Verantwortlich nur kritisch, abonniert auch Warnung: Die Warnung kommt über das Abo.
    config = _config(tmp_path, _sub(1), owners=((7, 1, "critical"),))
    assert receivers_of(config, **SERVER_ALERT) == [ANNA]
    # Umgekehrt: Abonniert nur kritisch, verantwortlich auch Warnung.
    config = _config(tmp_path, _sub(1, min_severity="critical"), owners=((7, 1, "warning"),))
    assert receivers_of(config, **SERVER_ALERT) == [ANNA]
    assert receivers_of(config, **{**SERVER_ALERT, "server_id": "8"}) == []
    # Automic-Alarm auf dem eigenen Server ohne Abonnement des Bereichs.
    assert receivers_of(config, bereich="automic", server_id="7", name="JOB") == [ANNA]


def test_overlapping_subscriptions_to_one_target_come_once(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        _sub(1, objects=(("server", "7"),)),
        _sub(2, team="Betrieb"),
        _sub(3, tenants=("A",)),
        _sub(4, min_severity="critical"),
    )
    assert receivers_of(config, **SERVER_ALERT) == [ANNA]
    assert receivers_of(config, **SERVER_ALERT, severity="critical") == [ANNA]
    # Jede Teilmenge für sich: nur der gewählte Server, nur das Team, nur der Mandant.
    only = {"bereich": "server", "server_id": "9"}
    assert receivers_of(config, **{**only, "server_id": "7"}) == [ANNA]
    assert receivers_of(config, **only, sachgebiet="Betrieb") == [ANNA]
    assert receivers_of(config, **only, mandanten="|A|") == [ANNA]
    assert receivers_of(config, **only, severity="critical") == [ANNA]
    assert receivers_of(config, **only, sachgebiet="Netz", mandanten="|C|") == []


def test_other_targets_and_persons_keep_their_own_copy(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        _sub(1, user_receiver_id=2),
        _sub(2, user_id=2, user_receiver_id=3),
        owners=((7, 1, "warning"), (7, 2, "warning")),
    )
    # Anna hat den Alarm an zwei verschiedene Ziele bestellt: beide bekommen ihn, je einmal.
    assert receivers_of(config, **SERVER_ALERT) == [ANNA, ANNA_SECOND, BEN]


def test_a_weekly_subscription_never_takes_an_immediate_alert_away(tmp_path: Path) -> None:
    config = _config(tmp_path, _sub(1, mode="woechentlich"), owners=((7, 1, "warning"),))
    assert receivers_of(config, **SERVER_ALERT) == [ANNA]
    assert receivers_of(config, **{**SERVER_ALERT, "server_id": "8"}) == []


def test_targets_of_the_administration_get_one_copy_too(tmp_path: Path, stores: Stores) -> None:
    for name in ("Leitstand", "Betrieb"):
        stores.receivers.add(
            ReceiverInput(name, KIND_WEBHOOK, url="https://hook.example.test/x", watchdog=True)
        )
    targets = {r.name: r for r in stores.receivers.list()}
    narrowed = targets["Leitstand"]
    changes = {"user_id": None, "user_receiver_id": None, "monitor_receiver_id": narrowed.id}
    config = _config(
        tmp_path,
        _sub(1, **changes),
        _sub(2, team="Betrieb", **changes),
        targets=tuple(targets.values()),
    )
    both = sorted(f"ziel-{r.id}" for r in targets.values())
    assert receivers_of(config, **SERVER_ALERT) == both
    # Ohne passendes Abonnement nur das Ziel ohne Abonnements.
    assert receivers_of(config, bereich="sap") == [f"ziel-{targets['Betrieb'].id}"]
    # Lebenszeichen und Testnachricht laufen am Block vorbei.
    assert receivers_of(config, alertname="Watchdog", severity="none") == ["watchdog"]
    test = {"alertname": "PortalTestnachricht", "source": "portal-test"}
    route = next(r for r in config["route"]["routes"] if r["receiver"] == f"{both[0]}-test")
    test["alertname"] = route["matchers"][0].split('"')[1]
    test["receiver_id"] = route["matchers"][1].split('"')[1]
    assert receivers_of(config, **test) == [f"{both[0]}-test"]


def test_the_block_changes_the_number_of_messages_only(tmp_path: Path) -> None:
    """Jede Kombination von Labels erreicht dieselben Ziele wie ohne Blöcke, je genau einmal."""
    subs = (
        _sub(1, objects=(("server", "7"), ("server", "8"))),
        _sub(2, team="Betrieb", min_severity="critical"),
        _sub(3, tenants=("A", "C.D")),
        _sub(4, owner_teams=("Netz",), user_receiver_id=2),
        _sub(5, user_id=2, user_receiver_id=3, area="zertifikate"),
        _sub(6, user_id=2, user_receiver_id=3, area="zertifikate", team="Netz"),
    )
    config = _config(
        tmp_path, *subs, owners=((7, 1, "critical"), (9, 1, "warning"), (9, 2, "warning"))
    )
    flat = [child for route in config["route"]["routes"] for child in route.get("routes", [route])]
    doubled = 0
    for area, server, team, tenants, severity in itertools.product(
        ("server", "zertifikate", "automic", ""),
        ("", "7", "8", "9", "10"),
        ("", "Betrieb", "Netz"),
        ("", "|A|", "|CxD|", "|B|C.D|"),
        ("critical", "warning"),
    ):
        labels = {
            "source": "portal",
            "alertname": "X",
            "bereich": area,
            "server_id": server,
            "sachgebiet": team,
            "mandanten": tenants,
            "severity": severity,
        }
        before = [
            str(r["receiver"])
            for r in flat
            if _matches(r["matchers"], labels) and r["receiver"] != NULL_RECEIVER
        ]
        assert receivers_of(config, **labels) == sorted(set(before)), labels
        doubled += len(before) > len(set(before))
    assert doubled  # Sonst prüfte der Test keine Überschneidung.


def test_a_block_keeps_grouping_and_reminders(tmp_path: Path) -> None:
    config = _config(tmp_path, _sub(1), owners=((7, 1, "warning"),))
    [block] = [r for r in config["route"]["routes"] if r.get("routes")]
    assert block["receiver"] == NULL_RECEIVER
    assert block["continue"] is True
    assert {tuple(r["group_by"]) for r in block["routes"]} == {tuple(config["route"]["group_by"])}
    # Je Schweregrad ein Abstand: Welche Route zuerst passt, ändert die Erinnerung nicht.
    pace = {(r["matchers"][-1], r["repeat_interval"]) for r in block["routes"]}
    assert len(pace) == 2
    assert not any(r.get("continue") for r in block["routes"])


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    return Stores(tmp_path)


def test_no_block_without_routes() -> None:
    assert once([], nowhere=NULL_RECEIVER, group_by=("server",)) == []
