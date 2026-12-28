"""Seit 3.62.0: ein Zertifikat beim Hochladen auf Server ausrollen und IIS-Bindungen umstellen.

Ein echter Server kommt nicht vor: ``FakeServer`` ersetzt ihn, merkt sich Kopien und Skripte und
spielt die Antwort des Skripts. Import und Umstellen selbst sind an keinem IIS gemessen.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import BinaryIO

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12
from fastapi.testclient import TestClient

from infraportal.certificates.certparse import sha1_thumbprint
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.keyhold import HOLD, MAX_PER_USER, TTL, HeldKey, KeyHold, fingerprint_key
from infraportal.software.certdeploy import (
    KIND_CERT,
    RESTART_TIMEOUT_SECONDS,
    SCRIPT_TIMEOUT_SECONDS,
    Binding,
    parse_rollout,
    rollout_script,
)
from infraportal.software.deploy import STATE_FAILED, STATE_OK, DeployError, Installer
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..certificates.conftest import CertBundle, confirm, make_bundle
from ..conftest import csrf_from, login, name_person
from .test_software import (  # noqa: F401 - Fixtures
    client,
    database,
    fake_installers,
    settings,
    system_report,
)

CERTS = "/certmanager"
URL = "/software/iis-certificate"
PFX_PASSWORD = "Pfx-Passwort-42"
SECRET = "Konto-Passwort-17"
WEB = "web01.firma.example"
APP = "app01.firma.example"
OTHER = "F" * 40
NEW = "A" * 40
OLD = "B" * 40


@pytest.fixture(autouse=True)
def empty_hold():
    HOLD.clear()
    yield
    HOLD.clear()


def pem(bundle: CertBundle) -> bytes:
    return bundle.leaf_cert.public_bytes(serialization.Encoding.PEM)


def thumb(bundle: CertBundle) -> str:
    return sha1_thumbprint(pem(bundle).decode("ascii"))


def sha256(bundle: CertBundle) -> str:
    return hashlib.sha256(bundle.leaf_cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def pfx(bundle: CertBundle, password: str = PFX_PASSWORD) -> bytes:
    return pkcs12.serialize_key_and_certificates(
        b"app",
        bundle.leaf_key,
        bundle.leaf_cert,
        None,
        serialization.BestAvailableEncryption(password.encode()),
    )


def servers(db: Database, old: CertBundle) -> None:
    """web01: zwei Bindungen mit dem alten Zertifikat, eine mit einem fremden; app01: eine."""
    repository = SystemRepository(db)
    mine = {"protocol": "https", "thumbprint": thumb(old), "store": "My", "state": "Started"}
    known = {
        "store": "My",
        "sha256": sha256(old),
        "subject": "CN=app.firma.example",
        "issuer": "CN=Test CA",
        "thumbprint": thumb(old),
    }
    for name, bindings in (
        (
            WEB,
            [
                {**mine, "site": "Default Web Site", "binding": "*:443:"},
                {**mine, "site": "Kunden's Portal", "binding": "*:8443:app.firma.example"},
                {**mine, "site": "Fremd", "binding": "*:9443:", "thumbprint": OTHER},
                {"site": "Default Web Site", "protocol": "http", "binding": "*:80:"},
            ],
        ),
        (APP, [{**mine, "site": "API", "binding": "*:443:api.firma.example"}]),
    ):
        repository.store_report(
            parse_report({**system_report(name, []), "iis": bindings, "certificates": [known]})
        )


class FakeServer:
    """Server-Attrappe für Kopie über C$ und Skript über WinRM."""

    def __init__(self) -> None:
        self.copies: list[tuple[str, str, bytes]] = []
        self.scripts: list[tuple[str, str, int]] = []
        self.removed: list[tuple[str, str]] = []
        self.credentials: list[tuple[str, str, str]] = []
        self.answers: dict[str, list[str]] = {}
        self.reject: set[str] = set()
        self.host = ""
        self.closed = 0

    def factory(self, host: str, username: str, password: str) -> FakeServer:
        self.credentials.append((host, username, password))
        self.host = host
        return self

    def copy(self, source: BinaryIO, name: str) -> tuple[str, str]:
        if self.host in self.reject:
            raise DeployError("Kopie nach C$ fehlgeschlagen: Anmeldung abgewiesen", auth=True)
        data = source.read()
        self.copies.append((self.host, name, data))
        return f"C:\\Windows\\Temp\\{name}", hashlib.sha256(data).hexdigest()

    def script(self, text: str, timeout_seconds: int) -> list[str]:
        self.scripts.append((self.host, text, timeout_seconds))
        if self.host in self.answers:
            return self.answers[self.host]
        count = text.count("@{ Site = ")
        lines = [f"BINDING {number} ok" for number in range(1, count + 1)]
        if "Start-Website" in text:
            sites = text.split("$sites = @(", 1)[1].split(")\n", 1)[0].split(", ")
            lines += [f"SITE {number} restarted" for number in range(1, len(sites) + 1)]
        if "-DeleteKey" in text:
            lines.append("OLD removed")
        return [*lines, "RESULT done"]

    def remove(self, name: str) -> None:
        self.removed.append((self.host, name))

    def close(self) -> None:
        self.closed += 1


def installer_of(client: TestClient) -> Installer:  # noqa: F811
    return client.app.state.software.state.installer


def fake(client: TestClient) -> FakeServer:  # noqa: F811
    server = FakeServer()
    installer_of(client).target_factory = server.factory
    return server


def upload(client: TestClient, content: bytes, name: str, **fields: str):  # noqa: F811
    page = client.get(f"{CERTS}/certificates/new")
    return client.post(
        f"{CERTS}/certificates/preview",
        data={"csrf_token": csrf_from(page.text), **fields},
        files={"file": (name, content, "application/octet-stream")},
        follow_redirects=False,
    )


def replace(client: TestClient, certificate_id: int, content: bytes, **fields: str):  # noqa: F811
    page = client.get(f"{CERTS}/certificates/{certificate_id}/replace")
    data = {"csrf_token": csrf_from(page.text), "replaces_id": str(certificate_id), **fields}
    return client.post(
        f"{CERTS}/certificates/preview",
        data=data,
        files={"file": ("neu.pfx", content, "application/x-pkcs12")},
        follow_redirects=False,
    )


def stored(client: TestClient, bundle: CertBundle) -> int:  # noqa: F811
    """Legt das Zertifikat ohne Rollout im Inventar an und liefert seine Nummer."""
    review = upload(client, pem(bundle), "alt.pem")
    assert review.status_code == 303, review.text
    saved = confirm(client, review.headers["location"])
    assert saved.status_code == 303, saved.text
    return int(saved.headers["location"].split("/certificates/")[1].split("?")[0])


def to_rollout(client: TestClient, old: CertBundle, new: CertBundle) -> str:  # noqa: F811
    """Altes Zertifikat anlegen, mit dem neuen samt Rollout ersetzen; Adresse der Rollout-Seite."""
    old_id = stored(client, old)
    review = replace(client, old_id, pfx(new), file_password=PFX_PASSWORD, rollout="1")
    assert review.status_code == 303, review.text
    saved = confirm(client, review.headers["location"])
    assert saved.status_code == 303, saved.text
    return saved.headers["location"]


def start(client: TestClient, url: str, *bindings: str, **changes: str):  # noqa: F811
    form = client.get(url)
    old = form.text.split('<option value="', 2)
    data: dict[str, object] = {
        "binding": list(bindings),
        "account": "FIRMA\\adm-test",
        "password": SECRET,
        "csrf_token": csrf_from(form.text),
    }
    data.update(changes)
    assert len(old) > 1
    target = form.text.split('action="/software/iis-certificate?', 1)[1].split('"', 1)[0]
    return client.post(f"{URL}?{target.replace('&amp;', '&')}", data=data, follow_redirects=False)


def audit(cfg: Settings) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(cfg.database_path)) as conn:
        return conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action LIKE 'Zertifikat-Roll%'"
            " ORDER BY id"
        ).fetchall()


# --- Skript und Ergebnis ------------------------------------------------------------------------


def test_script_imports_rebinds_and_never_carries_the_password() -> None:
    bindings = [Binding("Default Web Site", "*:443:"), Binding("Kunden's Portal", "*:8443:a.b")]
    script = rollout_script("C:\\T\\x.pfx", "C:\\T\\x.txt", NEW, OLD, bindings, remove_old=False)
    assert "Import-PfxCertificate -FilePath $pfx" in script
    assert "'Cert:\\LocalMachine\\' + $store" in script
    assert f"$new = '{NEW}'" in script
    assert f"$old = '{OLD}'" in script
    # Das Passwort kommt aus der zweiten Datei, nie als Text ins Skript.
    assert "[IO.File]::ReadAllText($pwf" in script
    assert PFX_PASSWORD not in script
    # Beide Dateien verschwinden auch, wenn der Import scheitert.
    assert "finally { Remove-Item -LiteralPath $pfx, $pwf -Force" in script
    # Namen stehen als Literale: ein Hochkomma beendet sie nicht.
    assert "Site = 'Kunden''s Portal'; Binding = '*:8443:a.b'" in script
    # Nur Bindungen mit dem alten Fingerabdruck werden angefasst.
    assert 'if ($current -ne $old) { $failed++; "BINDING $n other"; continue }' in script
    assert "$_.Exception.GetType().Name" in script
    assert "Exception.Message" not in script
    for word in ("-DeleteKey", "Restart-", "iisreset", "Stop-Website", "Remove-WebBinding"):
        assert word not in script
    assert script.rstrip().endswith("'RESULT done'")


def test_script_removes_the_old_certificate_only_on_request_and_when_free() -> None:
    script = rollout_script("p", "w", NEW, OLD, [Binding("A", "*:443:")], remove_old=True)
    assert "if ($failed -eq 0 -and $old -ne $new)" in script
    assert "if ($used.Count -gt 0) { 'OLD kept' }" in script
    assert "Remove-Item -LiteralPath $path -DeleteKey; 'OLD removed'" in script


def test_script_restarts_each_site_once_only_on_request() -> None:
    bindings = [
        Binding("Kunden's Portal", "*:443:"),
        Binding("Kunden's Portal", "*:8443:a.b"),
        Binding("API", "*:443:api"),
    ]
    plain = rollout_script("p", "w", NEW, OLD, bindings, remove_old=True)
    for word in ("Stop-Website", "Start-Website", "$switched", "$sites", "SITE "):
        assert word not in plain
    script = rollout_script("p", "w", NEW, OLD, bindings, remove_old=True, restart_sites=True)
    assert "$sites = @('Kunden''s Portal', 'API')" in script
    # Gemerkt wird die Site erst nach dem Umstellen, nicht wenn die Bindung schon das neue trug.
    assert '    $switched += $w.Site\n    "BINDING $n ok"' in script
    assert script.count("$switched += ") == 1
    # Reihenfolge: umstellen, neu starten, altes Zertifikat entfernen.
    order = ("RebindSslCertificate($new", "Stop-Website -Name", "Start-Website -Name", "-DeleteKey")
    places = [script.index(word) for word in order]
    assert places == sorted(places)
    # Nur eine gestartete Site, und nur die Site: kein Anwendungspool, kein Dienst.
    assert "if ($state -ne 'Started')" in script
    for word in ("WebAppPool", "W3SVC", "iisreset", "Restart-", "Exception.Message"):
        assert word not in script
    # Das Entfernen hängt nur an den Bindungen; der Neustart zählt nicht als Fehler dabei.
    assert "$failed++" not in script[places[1] : places[3]]
    assert script.rstrip().endswith("'RESULT done'")


@pytest.mark.parametrize("bad", ["", "abc", "g" * 40, NEW.lower(), NEW + "A"])
def test_script_refuses_anything_but_a_thumbprint(bad: str) -> None:
    with pytest.raises(ValueError, match="Fingerabdruck"):
        rollout_script("p", "w", bad, OLD, [], remove_old=False)
    with pytest.raises(ValueError, match="Fingerabdruck"):
        rollout_script("p", "w", NEW, bad, [], remove_old=False)


TWO = [Binding("A", "*:443:"), Binding("B", "*:8443:b")]


@pytest.mark.parametrize(
    ("lines", "ok", "text"),
    [
        (["BINDING 1 ok", "BINDING 2 ok", "RESULT done"], True, "2 von 2 Bindungen umgestellt."),
        (
            ["BINDING 1 ok", "BINDING 2 ok", "OLD removed", "RESULT done"],
            True,
            "Das alte Zertifikat ist entfernt.",
        ),
        (
            ["BINDING 1 ok", "BINDING 2 other", "OLD kept", "RESULT done"],
            False,
            "B *:8443:b: trägt inzwischen ein anderes Zertifikat",
        ),
        (["BINDING 1 missing", "BINDING 2 ok", "RESULT done"], False, "A *:443:: nicht mehr"),
        (
            ["BINDING 1 error COMException", "BINDING 2 ok", "RESULT done"],
            False,
            "Fehler (COMException)",
        ),
        (["BINDING 1 ok", "RESULT done"], False, "B *:8443:b: ohne Ergebnis"),
        (["RESULT import CryptographicException"], False, "Keine Bindung wurde geändert."),
        (["RESULT import ThumbprintMismatch"], False, "ein anderes Zertifikat importiert"),
        (["BINDING 1 ok", "irgendwas vom Server"], False, "kein Ergebnis"),
        ([], False, "kein Ergebnis"),
    ],
)
def test_output_becomes_outcome_without_raw_text(lines: list[str], ok: bool, text: str) -> None:
    done, message = parse_rollout(lines, TWO)
    assert done is ok
    assert text in message
    assert "irgendwas" not in message


@pytest.mark.parametrize(
    ("sites", "ok", "text"),
    [
        (["SITE 1 restarted", "SITE 2 restarted"], True, " Neu gestartet: „A“, „B“."),
        (
            ["SITE 1 restarted", "SITE 2 stopped"],
            True,
            " Neu gestartet: „A“. Schon vorher nicht gestartet und so belassen: „B“.",
        ),
        (
            ["SITE 1 unchanged", "SITE 2 restarted"],
            True,
            "Nicht neu gestartet, weil dort nichts umgestellt wurde: „A“.",
        ),
        (
            ["SITE 1 failed COMException", "SITE 2 restarted"],
            False,
            "Neustart gescheitert: Die Site „A“ ist gestoppt, der Start ist zweimal gescheitert"
            " (COMException). Bitte auf dem Server starten.",
        ),
        (
            ["SITE 1 restarted", "SITE 2 running Timeout"],
            False,
            "Die Site „B“ ließ sich nicht stoppen (Timeout) und läuft weiter.",
        ),
        (["SITE 1 unknown", "SITE 2 restarted"], False, "nicht lesbar war: „A“."),
        (["SITE 1 restarted"], False, "Ohne Ergebnis zum Neustart"),
        (["SITE 1 failed C:\\geheim", "SITE 2 restarted"], False, "(unbekannt)"),
    ],
)
def test_restart_is_reported_and_a_failed_one_fails_the_job(
    sites: list[str], ok: bool, text: str
) -> None:
    lines = ["BINDING 1 ok", "BINDING 2 ok", *sites, "OLD removed", "RESULT done"]
    done, message = parse_rollout(lines, TWO, restart_sites=True)
    assert done is ok
    assert text in message
    assert "geheim" not in message
    assert message.startswith("Importiert; 2 von 2 Bindungen umgestellt.")
    assert message.endswith(" Das alte Zertifikat ist entfernt.")
    assert ("Die oben gezählten Bindungen sind trotzdem umgestellt." in message) is not ok


def test_restart_lines_count_sites_not_bindings_and_only_when_asked() -> None:
    same = [Binding("A", "*:443:"), Binding("A", "*:8443:b")]
    lines = ["BINDING 1 ok", "BINDING 2 ok", "SITE 1 restarted", "RESULT done"]
    done, message = parse_rollout(lines, same, restart_sites=True)
    assert done
    assert message.endswith(" Neu gestartet: „A“.")
    # Ohne den Wunsch bleibt der Text, wie er war.
    assert parse_rollout(lines, same) == (True, "Importiert; 2 von 2 Bindungen umgestellt.")


# --- Kurzzeitspeicher ---------------------------------------------------------------------------


def held(fingerprint: str = "AB" * 32) -> HeldKey:
    return HeldKey(
        data=b"pfx",
        password=PFX_PASSWORD,
        fingerprint_sha256=fingerprint,
        thumbprint=NEW,
        common_name="app.firma.example",
        not_after=datetime(2027, 1, 1, tzinfo=UTC),
    )


def test_hold_is_per_user_expires_and_is_taken_once() -> None:
    hold = KeyHold()
    now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    hold.clock = lambda: now
    assert hold.put("Anna", held())
    # Schreibweise des Fingerabdrucks und des Namens ist egal, der Benutzer nicht.
    colons = ":".join(["AB"] * 32)
    assert hold.get("anna", colons) is not None
    assert hold.get("bert", colons) is None
    assert PFX_PASSWORD not in repr(hold.get("anna", colons))
    assert hold.take("anna", colons) is not None
    assert hold.take("anna", colons) is None
    assert hold.put("anna", held())
    now += TTL + timedelta(seconds=1)
    assert hold.get("anna", colons) is None


def test_hold_is_bounded_and_refuses_what_is_no_fingerprint() -> None:
    hold = KeyHold()
    for number in range(MAX_PER_USER):
        assert hold.put("anna", held(f"{number:02d}" * 32))
    assert not hold.put("anna", held("FF" * 32))
    assert hold.put("bert", held("FF" * 32))
    assert not hold.put("bert", held("kein-fingerabdruck"))
    assert fingerprint_key("ab" * 32) == "AB" * 32
    assert fingerprint_key("xyz") == ""


# --- Vom Hochladen bis zum Auftrag --------------------------------------------------------------


def test_upload_asks_and_the_rollout_rebinds_what_carries_the_old_certificate(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    old, new = make_bundle(serial=1), make_bundle(serial=2)
    servers(Database(settings.database_path), old)
    login(client)
    server = fake(client)
    assert 'name="rollout" value="1"' in client.get(f"{CERTS}/certificates/new").text
    caplog.set_level(logging.DEBUG)
    url = to_rollout(client, old, new)
    assert url.startswith(f"{URL}?cert={sha256(new).upper()}&certificate=")
    page = client.get(url)
    assert page.status_code == 200
    # Das abgelöste Zertifikat ist vorgewählt, seine drei Bindungen sind angekreuzt.
    assert f'<option value="{thumb(old)}" selected>' in page.text
    assert page.text.count('name="binding"') == 3
    assert page.text.count('name="binding" value="1.') == 2
    assert "Kunden&#39;s Portal" in page.text
    assert "Fremd" not in page.text
    assert thumb(new) in page.text
    assert PFX_PASSWORD not in page.text

    # Vorgabe: kein Neustart, und das steht beim Knopf.
    assert '<input type="checkbox" name="restart_sites" value="1"> Sites danach neu' in page.text
    assert "wird keine Site neu gestartet." in page.text.split('id="restart-note"', 1)[1]

    started = start(client, url, "1.0", "1.1", "2.0", remove_old="1")
    assert started.status_code == 303, started.text
    first = int(started.headers["location"].split("batch=")[1])
    installer = installer_of(client)
    installer.wait(first)

    # Je Server die Datei und ihr Passwort als zwei Dateien, danach wieder entfernt.
    assert [(host, name.rsplit(".", 1)[1]) for host, name, _ in server.copies] == [
        (WEB, "pfx"),
        (WEB, "txt"),
        (APP, "pfx"),
        (APP, "txt"),
    ]
    assert server.copies[0][2] == server.copies[2][2]
    assert server.copies[1][2] == PFX_PASSWORD.encode()
    assert len({name for _host, name, _ in server.copies}) == 4
    assert sorted(server.removed) == sorted((host, name) for host, name, _ in server.copies)
    assert server.closed == 2
    assert server.credentials == [
        (WEB, "FIRMA\\adm-test", SECRET),
        (APP, "FIRMA\\adm-test", SECRET),
    ]
    web_script = server.scripts[0][1]
    assert f"$new = '{thumb(new)}'" in web_script
    assert f"$old = '{thumb(old)}'" in web_script
    assert web_script.count("@{ Site = ") == 2
    assert "Binding = '*:9443:'" not in web_script
    assert "-DeleteKey" in web_script
    assert "Site = 'API'; Binding = '*:443:api.firma.example'" in server.scripts[1][1]

    jobs = installer.jobs.batch(first)
    assert [(job.system, job.state, job.kind) for job in jobs] == [
        (WEB, STATE_OK, KIND_CERT),
        (APP, STATE_OK, KIND_CERT),
    ]
    assert "2 von 2 Bindungen umgestellt. Das alte Zertifikat ist entfernt." in jobs[0].message
    assert jobs[0].file_name == "app.firma.example"
    shown = client.get(f"/software/jobs/{first}").text
    assert "Zertifikat app.firma.example auf web01.firma.example" in shown
    actor = name_person(installer.jobs._db.path, jobs[0].actor, "Muster, Kim")
    assert f"<dd>{actor} " in client.get(f"/software/jobs/{first}").text
    assert "wird entfernt, wenn es frei ist" in shown
    assert "<dt>Sites</dt><dd>kein Neustart</dd>" in shown
    assert not any("Stop-Website" in text for _host, text, _limit in server.scripts)

    # Die Datei ist mit dem Start aus dem Arbeitsspeicher verschwunden.
    assert HOLD.get("admin", sha256(new)) is None
    assert "keine Datei mit privatem Schlüssel" in client.get(url).text

    entries = audit(settings)
    assert entries[0][0] == "Zertifikat-Rollout starten"
    assert "3 Bindungen, altes Zertifikat entfernen (Konto FIRMA\\adm-test)" in entries[0][1]
    assert [entry[2] for entry in entries[1:]] == ["ok", "ok"]
    everything = caplog.text + shown + "".join(f"{a}{b}{c}" for a, b, c in entries)
    assert SECRET not in everything
    assert PFX_PASSWORD not in everything


def test_restart_of_the_sites_is_carried_into_job_and_audit(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    old, new = make_bundle(serial=1), make_bundle(serial=2)
    servers(Database(settings.database_path), old)
    login(client)
    server = fake(client)
    url = to_rollout(client, old, new)
    # Der Haken übersteht eine abgewiesene Eingabe.
    refused = start(client, url, "1.0", "1.1", restart_sites="1", password="")
    assert refused.status_code == 400
    assert 'name="restart_sites" value="1" checked' in refused.text
    started = start(client, url, "1.0", "1.1", restart_sites="1")
    assert started.status_code == 303, started.text
    job_id = int(started.headers["location"].rsplit("/", 1)[1])
    installer_of(client).wait(job_id)
    _host, script, limit = server.scripts[0]
    assert "$sites = @('Default Web Site', 'Kunden''s Portal')" in script
    assert "-DeleteKey" not in script
    assert limit == SCRIPT_TIMEOUT_SECONDS + 2 * RESTART_TIMEOUT_SECONDS
    shown = client.get(f"/software/jobs/{job_id}").text
    assert "Neu gestartet: „Default Web Site“, „Kunden&#39;s Portal“." in shown
    assert "werden nach dem Umstellen neu gestartet" in shown
    # Der Neustart allein heißt nicht, dass das alte Zertifikat verschwindet.
    assert "bleibt auf dem Server" in shown
    entries = audit(settings)
    assert "2 Bindungen, Sites neu starten (Konto FIRMA\\adm-test)" in entries[0][1]
    assert entries[1][2] == "ok"


def test_without_the_question_nothing_is_kept_and_the_flow_is_the_old_one(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    old, new = make_bundle(serial=1), make_bundle(serial=2)
    login(client)
    old_id = stored(client, old)
    review = replace(client, old_id, pfx(new), file_password=PFX_PASSWORD)
    assert review.status_code == 303
    assert HOLD.get("admin", sha256(new)) is None
    assert "Schlüssel und Passwort wurden verworfen" in client.get(review.headers["location"]).text
    saved = confirm(client, review.headers["location"])
    assert "/certificates/" in saved.headers["location"]
    assert "msg=replaced" in saved.headers["location"]


def test_rollout_needs_a_file_with_a_private_key(
    client: TestClient,  # noqa: F811
) -> None:
    login(client)
    refused = upload(client, pem(make_bundle()), "nur.pem", rollout="1")
    assert refused.status_code == 400
    assert "Für den Rollout braucht es eine .pfx/.p12-Datei mit privatem Schlüssel." in refused.text
    assert 'name="rollout" value="1" checked' in refused.text


def test_cancelling_the_upload_drops_the_file(
    client: TestClient,  # noqa: F811
) -> None:
    new = make_bundle()
    login(client)
    review = upload(client, pfx(new), "neu.pfx", file_password=PFX_PASSWORD, rollout="1")
    assert review.status_code == 303
    assert HOLD.get("admin", sha256(new)) is not None
    page = client.get(review.headers["location"])
    assert "Nach dem Speichern geht es weiter zum Rollout" in page.text
    client.post(
        review.headers["location"] + "/cancel",
        data={"csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert HOLD.get("admin", sha256(new)) is None


def test_a_stored_certificate_rolls_out_after_the_file_comes_again(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    mine, foreign = make_bundle(serial=1), make_bundle(serial=2)
    servers(Database(settings.database_path), foreign)
    login(client)
    certificate_id = stored(client, mine)
    detail = client.get(f"{CERTS}/certificates/{certificate_id}").text
    assert f'href="{CERTS}/certificates/{certificate_id}/rollout">Auf Server ausrollen' in detail
    form = client.get(f"{CERTS}/certificates/{certificate_id}/rollout")

    def send(content: bytes, password: str):
        return client.post(
            f"{CERTS}/certificates/{certificate_id}/rollout",
            data={"csrf_token": csrf_from(form.text), "file_password": password},
            files={"file": ("x.pfx", content, "application/x-pkcs12")},
            follow_redirects=False,
        )

    wrong = send(pfx(foreign), PFX_PASSWORD)
    assert wrong.status_code == 400
    assert "Die Datei enthält ein anderes Zertifikat als dieses." in wrong.text
    assert send(pem(mine), "").status_code == 400
    assert HOLD.get("admin", sha256(mine)) is None
    right = send(pfx(mine), PFX_PASSWORD)
    assert right.status_code == 303
    url = right.headers["location"]
    assert url == f"{URL}?cert={sha256(mine).upper()}&certificate={certificate_id}"
    page = client.get(url).text
    # Kein Vorgänger: Der Benutzer wählt selbst, was abgelöst wird.
    assert "Bitte oben das Zertifikat wählen, das abgelöst wird." in page
    assert f'<option value="{thumb(foreign)}">CN=app.firma.example' in page
    assert 'name="binding"' not in page
    chosen = client.get(f"{url}&old={thumb(foreign)}").text
    assert chosen.count('name="binding"') == 3


def test_start_refuses_foreign_bindings_missing_fields_and_a_rejected_login(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    old, new = make_bundle(serial=1), make_bundle(serial=2)
    servers(Database(settings.database_path), old)
    login(client)
    server = fake(client)
    url = to_rollout(client, old, new)
    # 1.2 ist die Bindung mit dem fremden Zertifikat, 9.9 gibt es nicht.
    for bindings in (["1.2"], ["9.9"], []):
        refused = start(client, url, *bindings)
        assert refused.status_code == 400
        assert "Bitte mindestens eine Bindung wählen." in refused.text
    assert start(client, url, "1.0", password="").status_code == 400
    assert start(client, url, "1.0", account="").status_code == 400
    assert not server.copies
    assert HOLD.get("admin", sha256(new)) is not None

    server.reject.add(WEB)
    started = start(client, url, "1.0", "2.0")
    assert started.status_code == 303
    first = int(started.headers["location"].split("batch=")[1])
    installer = installer_of(client)
    installer.wait(first)
    jobs = installer.jobs.batch(first)
    # Abgewiesene Anmeldung: der zweite Server startet nicht (Kontosperre).
    assert jobs[0].state == STATE_FAILED
    assert jobs[1].state != STATE_OK
    assert not server.scripts


def test_a_failed_binding_fails_the_job_and_says_which(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    old, new = make_bundle(serial=1), make_bundle(serial=2)
    servers(Database(settings.database_path), old)
    login(client)
    server = fake(client)
    server.answers[WEB] = ["BINDING 1 ok", "BINDING 2 other", "RESULT done"]
    url = to_rollout(client, old, new)
    started = start(client, url, "1.0", "1.1")
    job_id = int(started.headers["location"].rsplit("/", 1)[1])
    installer = installer_of(client)
    installer.wait(job_id)
    job = installer.jobs.get(job_id)
    assert job is not None
    assert job.state == STATE_FAILED
    assert "1 von 2 Bindungen umgestellt." in job.message
    assert "Kunden's Portal *:8443:app.firma.example: trägt inzwischen ein anderes" in job.message
    assert audit(settings)[-1][2] == "fehlgeschlagen"


def test_discard_drops_the_file(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    old, new = make_bundle(serial=1), make_bundle(serial=2)
    servers(Database(settings.database_path), old)
    login(client)
    url = to_rollout(client, old, new)
    page = client.get(url).text
    target = page.split('action="/software/iis-certificate/discard?', 1)[1].split('"', 1)[0]
    gone = client.post(
        f"{URL}/discard?{target.replace('&amp;', '&')}",
        data={"csrf_token": csrf_from(page)},
        follow_redirects=False,
    )
    assert gone.status_code == 303
    assert gone.headers["location"].startswith(f"{CERTS}/certificates/")
    assert HOLD.get("admin", sha256(new)) is None
