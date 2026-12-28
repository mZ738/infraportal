"""Seit 5.0.0: Alarme filtern und mehrere auf einmal quittieren, annehmen, abgeben oder klären.

Der Alertmanager ist an seiner HTTP-Grenze ersetzt (``AlertmanagerClient._call``), damit die
Einschränkung auf Sachgebiete und die Zahl der Abfragen echt geprüft werden.
"""

from __future__ import annotations

import html
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.alertnotes import ACKED, CLAIMED, CLEARED, RELEASED, AlertNote
from infraportal.automic.repository import AutomicRepository
from infraportal.db import Database
from infraportal.monitoring import hints
from infraportal.monitoring.alertfilter import AlertFilter, apply, choices
from infraportal.monitoring.alertmanager import AlertmanagerClient, BundleError
from infraportal.monitoring.correlation import AlertGroup
from infraportal.monitoring.hints import MAX_LINES, collective, message
from infraportal.monitoring.receivers import KIND_EMAIL, ReceiverInput, ReceiverStore
from infraportal.monitoring.web import alerts_bulk
from infraportal.monitoring.web.alerts import MAX_ALERTS
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.secretstore import SecretBox
from infraportal.web import create_app

from ..automic.fake import TOKEN, URL
from ..automic.test_web import fill
from ..conftest import csrf_from, load_settings_api, login
from .test_hinweise import NOW, OTHER, alert, env_of

BULK = "/monitoring/alerts/bulk"


class Bundle:
    """Nachgebauter Alertmanager und Versand."""

    def __init__(self) -> None:
        self.alerts: list[dict] = []
        self.asked = 0
        self.silences: list[dict] = []
        self.broken: set[str] = set()
        self.sent: list[tuple[str, object]] = []

    def add(self, fingerprint: str, server: str, name: str = "DienstSteht", **more: object) -> None:
        labels = {
            "alertname": name,
            "server": server,
            "severity": "critical",
            "sachgebiet": "Basis",
        }
        labels.update(more.pop("labels", {}))  # type: ignore[arg-type]
        self.alerts.append(
            {
                "fingerprint": fingerprint,
                "labels": labels,
                "annotations": {"summary": more.pop("summary", f"{name} auf {server}")},
                "startsAt": "2026-12-01T08:00:00Z",
                "status": {
                    "state": "active",
                    "silencedBy": more.pop("silenced", []),
                    "inhibitedBy": more.pop("inhibited", []),
                },
                "receivers": [{"name": n} for n in more.pop("to", ["ziel-1"])],  # type: ignore[attr-defined]
            }
        )
        assert not more

    def call(self, _client: object, method: str, path: str, body: object | None = None) -> object:
        if method == "GET" and path.startswith("/api/v2/alerts"):
            self.asked += 1
            return self.alerts
        if method == "POST" and path == "/api/v2/silences":
            assert isinstance(body, dict)
            values = {m["name"]: m["value"] for m in body["matchers"]}
            if values["server"] in self.broken:
                raise BundleError("Alertmanager antwortet mit HTTP 500")
            self.silences.append(body)
            return {"silenceID": "s1"}
        return []

    def deliver(self, receiver, secrets, digest, key, owner) -> None:  # type: ignore[no-untyped-def]
        self.sent.append((receiver.name, digest))


@pytest.fixture
def portal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, object, Bundle]]:
    settings = load_settings_api(
        {**env_of(tmp_path), "AUTOMIC_URL": URL, "AUTOMIC_CLIENT": "100", "AUTOMIC_TOKEN": TOKEN}
    )
    database = Database(settings.database_path)
    database.migrate()
    box = SecretBox(tmp_path / "portal.key")
    store = ReceiverStore(database, lambda: box)
    for name in ("Betrieb", "Leitung"):
        store.add(ReceiverInput(name, KIND_EMAIL, address=f"{name.lower()}@example.test"))
    bundle = Bundle()
    monkeypatch.setattr(
        AlertmanagerClient,
        "_call",
        lambda self, method, path, body=None: bundle.call(self, method, path, body),
    )
    monkeypatch.setattr(hints, "send_digest", lambda settings: bundle.deliver)
    monkeypatch.setattr(hints, "_in_thread", lambda work: work())
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        yield client, settings, bundle


def user(client: TestClient, settings, name: str, role: str = ROLE_USER, **more: object) -> str:  # type: ignore[no-untyped-def]
    repository = Repository(Database(settings.database_path))
    repository.create_user(name, OTHER, role, apps=more.get("apps", ["monitoring"]))
    if "teams" in more:
        repository.set_teams(name, more["teams"], restricted=True)
    client.cookies.clear()
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def audit(settings, like: str = "Alarm %") -> list[tuple[str, str]]:  # type: ignore[no-untyped-def]
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE ? ORDER BY id", (like,)
        ).fetchall()


def boxes(page: str) -> list[str]:
    return [html.unescape(v) for v in re.findall(r'name="id" value="([^"]*)" form="bulk"', page)]


def submit(client: TestClient, token: str, action: str, ids: list[str], **more: str):  # type: ignore[no-untyped-def]
    """Die Leiste so abschicken wie der Browser, mit allen Feldern."""
    data = {"csrf_token": token, "filter": "", "comment": "", "hours": "24", "action": action}
    return client.post(BULK, data={**data, "id": ids, **more}, follow_redirects=False)


# --- Filter ------------------------------------------------------------------------------------


def test_every_filter_narrows_the_list() -> None:
    one = replace(alert("a", labels={"sachgebiet": "Basis", "server": "app01"}), claimed_by="anna")
    two = alert("b", "LaufwerkVoll", labels={"severity": "warning", "server": "db02"})

    def hit(**values: str) -> list[str]:
        wanted = AlertFilter.read(values)
        return [h.alert.fingerprint for h in apply(map(AlertGroup, (one, two)), wanted, "anna")]

    assert hit() == ["a", "b"]
    assert hit(severity="warning") == ["b"]
    assert hit(alertname="LaufwerkVoll") == ["b"]
    assert hit(server="APP01") == ["a"]
    assert hit(team="basis") == ["a"]
    assert (hit(claim="none"), hit(claim="me"), hit(claim="others")) == (["b"], ["a"], [])
    assert hit(q="dienst app01") == ["a"]
    assert hit(q="dienst db02") == []
    assert hit(q="db02") == ["b"]
    # Unbekanntes schränkt nicht ein.
    assert hit(claim="quatsch", show="x") == ["a", "b"]


def test_a_follower_that_matches_keeps_its_cause_visible() -> None:
    cause = alert("gw", "ServerNichtErreichbar", labels={"server": "gateway"})
    first, second = alert("f1", labels={"server": "app01"}), alert("f2", labels={"server": "app02"})
    groups = [AlertGroup(cause, [first, second]), AlertGroup(alert("x"))]
    (row,) = apply(groups, AlertFilter(server="app02"), "anna")
    assert (row.alert.fingerprint, row.direct, row.found) == ("gw", False, {"f2"})
    assert [f.fingerprint for f in row.followers] == ["f2", "f1"]


def test_the_filter_survives_as_text_and_ignores_garbage() -> None:
    wanted = AlertFilter(q="Größe & mehr", team="Basis", show="all")
    assert AlertFilter.from_query(wanted.query) == wanted
    assert wanted.path("/", show="").startswith("/?q=")
    assert AlertFilter.from_query("//example.test/?x=1").path("/") == "/"
    assert AlertFilter.from_query("&".join("a=1" for _ in range(50))) == AlertFilter()
    assert not AlertFilter(show="all").active


def test_choices_keep_the_chosen_value() -> None:
    found = choices([alert("a")], AlertFilter(server="weg01"))
    assert found.servers == ("app01", "weg01")
    assert found.teams == ()


def test_the_page_filters_counts_and_resets(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("a", "app01")
    bundle.add("b", "db02", "LaufwerkVoll", labels={"severity": "warning", "sachgebiet": "Daten"})
    bundle.add("c", "db03", silenced=["s"])
    user(client, settings, "anna")
    page = client.get("/monitoring/").text
    assert "2 offen" in page
    assert '<noscript><meta http-equiv="refresh" content="60"></noscript>' in page
    page = client.get("/monitoring/?team=Daten").text
    assert "1 von 2 offen" in page
    assert boxes(page) == ["b|LaufwerkVoll auf db02"]
    assert '<option value="Daten" selected>' in page
    # Aktionen an einer Zeile behalten den Filter.
    assert page.count('name="filter" value="team=Daten"') == 3
    page = client.get("/monitoring/?q=gibtsnicht").text
    assert "Kein offener Alarm passt zum Filter (2 offen)." in page
    assert ">Filter zurücksetzen</a>" in page
    page = client.get("/monitoring/acknowledged?server=db03").text
    assert "1 von 1 quittiert" in page
    assert "Kein quittierter Alarm passt zum Filter" in (
        client.get("/monitoring/acknowledged?server=app01").text
    )


def test_a_cause_shown_for_its_follower_cannot_be_ticked(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("aa", "gateway", "ServerNichtErreichbar")
    bundle.add("bb", "app01", inhibited=["aa"])
    user(client, settings, "anna")
    assert boxes(client.get("/monitoring/").text) == ["aa|ServerNichtErreichbar auf gateway"]
    page = client.get("/monitoring/?server=app01").text
    assert "Ursache eines Treffers" in page
    assert "0 von 1 offen, dazu 1 Folgealarm" in page
    assert 'data-result-count="1"' in page
    assert "davon 1 passend zum Filter" in page
    assert "<details open>" in page
    assert boxes(page) == []
    assert boxes(client.get("/monitoring/?server=app01&show=all").text) == [
        "bb|DienstSteht auf app01"
    ]


def test_restricted_users_see_and_change_only_their_teams(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("a", "app01")
    bundle.add("b", "geheim02", "FremdeArt", labels={"sachgebiet": "Daten"})
    token = user(client, settings, "eng", teams=("Basis",))
    page = client.get("/monitoring/").text
    assert "1 offen" in page
    for foreign in ("geheim02", "Daten", "FremdeArt"):
        assert foreign not in page
    answer = submit(client, token, "ack", ["a|x", "b|x"], comment="Wartung")
    assert "1 von 2 Alarmen ist quittiert" in answer.text
    assert "geheim02" not in answer.text
    assert len(bundle.silences) == 1


# --- Quittieren --------------------------------------------------------------------------------


def test_one_reason_for_many_alerts_and_one_note_per_target(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    for number in range(3):
        bundle.add(f"a{number}", f"app0{number}", to=["ziel-1"])
    bundle.add("only", "db01", to=["ziel-1", "ziel-2"])
    token = user(client, settings, "anna")
    ids = boxes(client.get("/monitoring/").text)
    assert len(ids) == 4
    bundle.asked = 0
    answer = submit(client, token, "ack", ids, comment="Umbau im  Rack", filter="team=Basis")
    assert answer.status_code == 303
    assert answer.headers["location"] == "/monitoring/?team=Basis&n=4&msg=bulk_ack"
    assert bundle.asked == 1
    assert {s["comment"] for s in bundle.silences} == {"Umbau im Rack"}
    assert len(audit(settings)) == 4
    assert audit(settings)[0] == ("Alarm quittieren", "DienstSteht auf app00 (24 h)")
    sent = dict(bundle.sent)
    assert len(bundle.sent) == 2
    assert re.fullmatch(r"Quittiert \(bis .*\): 4 Alarme", sent["Betrieb"].title)
    # „Leitung“ bekommt nur einen davon und erfährt von den anderen nichts, auch nicht die Zahl.
    text = sent["Leitung"].text()
    assert sent["Leitung"].title.endswith("DienstSteht auf db01")
    assert "app0" not in text
    assert "4" not in sent["Leitung"].title.split("): ")[1]
    page = client.get(answer.headers["location"]).text
    assert "4 Alarme sind quittiert" in page
    for bad in ("0", "999", "x", "٣", "1e3"):
        assert "sind quittiert" not in client.get(f"/monitoring/?msg=bulk_ack&n={bad}").text


def test_a_failure_stops_only_its_own_alert(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("a", "app01")
    bundle.add("b", "app02")
    bundle.add("c", "app03")
    bundle.add("d", "app04", silenced=["s"])
    bundle.broken = {"app02"}
    token = user(client, settings, "anna")
    ids = ["b|zwei", "weg|Alarm <b>weg</b>", "d|vier", "a|eins", "c|drei"]
    answer = submit(client, token, "ack", ids)
    assert answer.status_code == 200
    assert "2 von 5 Alarmen sind quittiert" in answer.text
    assert "Alertmanager antwortet mit HTTP 500" in answer.text
    assert "Alarm &lt;b&gt;weg&lt;/b&gt;" in answer.text
    assert "Nicht mehr aktiv" in answer.text
    assert "Inzwischen schon quittiert" in answer.text
    assert [target for _, target in audit(settings)] == [
        "DienstSteht auf app01 (24 h)",
        "DienstSteht auf app03 (24 h)",
    ]
    ((_, digest),) = bundle.sent
    assert "app02" not in digest.text()


def test_nothing_starts_after_the_time_limit(portal, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("a", "app01")
    token = user(client, settings, "anna")
    monkeypatch.setattr(alerts_bulk, "MAX_SECONDS", -1)
    answer = submit(client, token, "ack", ["a|x"])
    assert "Kein Alarm ist quittiert" in answer.text
    assert "Nicht mehr versucht" in answer.text
    assert bundle.silences == []
    assert bundle.sent == []


def test_a_rejected_input_keeps_ticks_and_reason(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("a", "app01")
    bundle.add("b", "app02")
    token = user(client, settings, "anna")

    def rejected(action: str, ids: list[str], **more: str) -> str:
        answer = submit(client, token, action, ids, **more)
        assert answer.status_code == 400
        assert "http-equiv" not in answer.text
        return answer.text

    page = rejected("ack", ["b|x"], hours="0")
    assert "Unbegrenzt quittieren geht nur mit einem Grund." in page
    assert page.count(" checked>") == 1
    assert '<option value="0" selected>unbegrenzt' in page
    assert ">zu lang" in rejected("ack", ["a|x"], comment="zu lang" * 60)
    assert "Dauer aus der Liste" in rejected("ack", ["a|x"], hours="5")
    assert "mindestens einen Alarm" in rejected("ack", [])
    assert "mindestens einen Alarm" in rejected("ack", ["../x|y"])
    assert "eine Aktion" in rejected("weg", ["a|x"])
    many = [f"f{n}|{'Text ' * 16}" for n in range(MAX_ALERTS + 1)]
    assert f"angekreuzt sind {MAX_ALERTS + 1}" in rejected("ack", many)
    assert bundle.silences == []
    assert audit(settings) == []


def test_readers_and_forged_forms_change_nothing(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("a", "app01")
    token = user(client, settings, "liest", ROLE_VIEWER)
    page = client.get("/monitoring/").text
    assert 'id="bulk"' not in page
    assert boxes(page) == []
    assert submit(client, token, "ack", ["a|x"]).status_code == 403
    user(client, settings, "anna")
    assert submit(client, "falsch", "ack", ["a|x"]).status_code == 403
    assert bundle.silences == []


# --- Annehmen und abgeben ----------------------------------------------------------------------


def test_taking_over_shows_first_whom_it_concerns(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    for name in ("a", "b", "c"):
        bundle.add(name, f"app-{name}")
    ids = ["a|x", "b|x", "c|x"]
    token = user(client, settings, "anna")
    assert "msg=bulk_claim" in submit(client, token, "claim", ["a|x"]).headers["location"]
    bundle.sent.clear()

    token = user(client, settings, "bernd")
    question = submit(client, token, "claim", ids)
    assert question.status_code == 200
    assert "Es ist noch nichts geändert" in question.text
    assert "<strong>anna</strong>" in question.text
    assert "Nur die 2 freien annehmen" in question.text
    seen = re.findall(r'name="seen" value="([^"]+)"', question.text)
    assert len(seen) == 1
    assert bundle.sent == []

    # Nur die freien: Der Alarm von anna bleibt bei ihr.
    answer = submit(client, token, "claim", ids, confirmed="free", seen=seen)  # type: ignore[arg-type]
    assert "2 von 3 Alarmen sind angenommen" in answer.text
    assert "In Arbeit bei anna, nicht übernommen" in answer.text
    # Übernommen wird nur, was so in der Rückfrage stand.
    answer = submit(client, token, "claim", ["a|x"], confirmed="take", seen="falsch")
    assert "Kein Alarm ist angenommen" in answer.text
    bundle.sent.clear()
    answer = submit(client, token, "claim", ["a|x"], confirmed="take", seen=seen)  # type: ignore[arg-type]
    assert "msg=bulk_claim" in answer.headers["location"]
    assert audit(settings)[-1] == (
        "Alarm annehmen",
        "DienstSteht auf app-a (übernommen von anna)",
    )
    ((_, digest),) = bundle.sent
    assert "Übernommen von anna." in digest.intro

    # Abgeben geht nur, was man selbst hat.
    assert "msg=bulk_release" in submit(client, token, "release", ids).headers["location"]
    answer = submit(client, token, "release", ids)
    assert answer.text.count("Es kümmert sich niemand darum") == 3


# --- Klären ------------------------------------------------------------------------------------


def test_clearing_asks_the_role_in_the_application(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    fill(settings)
    job = {"name": "JOBS.FEHLER"}
    bundle.add("j1", "agent01", "AutomicJobFehler", labels=job)
    bundle.add("j2", "agent01", "AutomicJobFehler", labels={**job, "severity": "warning"})
    bundle.add("d1", "app01")
    bundle.add("r1", "app01", "UnerwarteterNeustart", labels={"server_id": "77"})
    ids = ["j1|x", "j2|x", "d1|x", "r1|x"]

    def marks() -> dict:
        return AutomicRepository(Database(settings.database_path)).cleared()

    token = user(client, settings, "nurmon")
    assert 'value="clear"' not in client.get("/monitoring/").text
    answer = submit(client, token, "clear", ids, comment="Platte voll")
    assert "Kein Alarm ist als geklärt markiert" in answer.text
    assert answer.text.count("Dafür fehlt die Rolle „Benutzer“ in „Automic“") == 2
    assert "Diese Alarmart lässt sich nicht als geklärt markieren" in answer.text
    assert marks() == {}

    token = user(client, settings, "beides", apps=["monitoring", "automic", "systems"])
    assert 'value="clear"' in client.get("/monitoring/").text
    answer = submit(client, token, "clear", ids, comment="Platte voll")
    # Zwei Alarme desselben Objekts sind ein Befund: beide geklärt, ein Eintrag, ein Hinweis.
    assert "2 von 4 Alarmen sind als geklärt markiert" in answer.text
    assert "Der Server steht nicht mehr im Bestand" in answer.text
    assert marks()["JOBS.FEHLER"].reason == "Platte voll"
    assert len(audit(settings, "Automic-Fehllauf%")) == 1
    ((_, digest),) = bundle.sent
    assert digest.title == "Geklärt: AutomicJobFehler auf agent01"


# --- Sammelhinweis -----------------------------------------------------------------------------


def test_the_collective_note_in_every_format(tmp_path: Path) -> None:
    settings = load_settings_api({**env_of(tmp_path), "BASE_URL": "https://portal.example.test"})
    note = AlertNote(ACKED, "anna", reason="Umbau", until=NOW + timedelta(hours=4))
    many = [(note, alert(f"f{n}", f"Art{n:02}")) for n in range(MAX_LINES + 12)]
    digest = collective(many, NOW, settings)
    assert digest.title.endswith(f"): {MAX_LINES + 12} Alarme")
    assert "Grund: Umbau." in digest.intro
    assert "- … und 12 weitere" in digest.text()
    assert "<li>… und 12 weitere</li>" in digest.html()
    assert "- … und 12 weitere" in str(digest.teams())
    payload = digest.webhook("2026-12-28", "anna")
    assert payload["type"] == "portal.alert.acked"
    (section,) = payload["sections"]  # type: ignore[misc]
    assert (len(section["items"]), section["more"]) == (MAX_LINES, 12)
    # Aufbau wie bei einem einzelnen Alarm, damit ein Empfänger beide lesen kann.
    single = message(note, alert(), NOW, settings).webhook("2026-12-28", "anna")
    assert payload.keys() == single.keys()

    pair = [
        (AlertNote(CLAIMED, "anna", previous="bernd"), alert("a")),
        (AlertNote(CLAIMED, "anna"), replace(alert("b"), annotations={"summary": "Platte voll"})),
    ]
    text = collective(pair, NOW, settings).text()
    assert "DienstSteht auf app01, übernommen von bernd" in text
    assert "Platte voll (app01)" in text
    for kind, title in ((CLEARED, "Geklärt: 2 Alarme"), (RELEASED, "Wieder frei: 2 Alarme")):
        pair = [(AlertNote(kind, "anna"), alert(f)) for f in "ab"]
        assert collective(pair, NOW, settings).title == title


def test_a_selection_of_one_reads_like_a_single_action(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, bundle = portal
    bundle.add("a", "app01")
    token = user(client, settings, "anna")
    data = {"csrf_token": token, "filter": "", "comment": "Umbau", "hours": "0"}
    client.post("/monitoring/alerts/a/ack", data=data)
    submit(client, token, "ack", ["a|x"], comment="Umbau", hours="0")
    (_, first), (_, second) = bundle.sent
    # Die Minute im Text kann zwischen beiden wechseln.
    clean = [re.sub(r"\d\d:\d\d", "", d.text()) for d in (first, second)]
    assert clean[0] == clean[1]
    assert first.webhook("t", "anna").keys() == second.webhook("t", "anna").keys()
