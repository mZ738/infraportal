"""Seit 3.34.0: Übergabe über die Ausgabe eines Skripts (portal-uebergabe.ps1).

Anwendungsfall: Zwei Agenten eines Job-Schedulers, der erste erreicht Server und
HANA-Datenbanken, der zweite das Portal. Der Scheduler nimmt die Ausgabe des ersten Jobs in eine
Variable und gibt sie dem zweiten mit; eine Datei wandert nicht. Die Tests führen die Skripte
unter Windows PowerShell 5.1 aus (dort laufen sie) und sind ohne sie übersprungen.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import random
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from .test_hana_skript import SYSTEM, config, load

ROOT = Path(__file__).parent.parent.parent
SCRIPTS = ROOT / "deploy" / "skripte"
TRANSFER = SCRIPTS / "portal-uebergabe.ps1"
QUERY = SCRIPTS / "system-abfrage.ps1"
POWERSHELL = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
TOKEN = "t" * 40

pytestmark = pytest.mark.skipif(
    not POWERSHELL.is_file() or shutil.which(str(POWERSHELL)) is None,
    reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)",
)

# Was in Meldungen vorkommt und unterwegs nicht leiden darf: Umlaute, „&“ (in Automic das
# Zeichen für Variablen), Anführungszeichen, Backslash, Zeilenumbruch, leere Liste, Kommazahl.
REPORT = {
    "name": "app01.firma.example",
    "note": 'Müller & Söhne "GmbH" \\\\server\\share\nzweite Zeile, mit Komma',
    "software": [{"name": "Editor {x}", "version": "1.0"}, {"name": "Tool [y]", "version": ""}],
    "missing": [],
    "seconds": 0.25,
}


def _decode(raw: bytes) -> str:
    """Windows PowerShell 5.1 schreibt in der Codepage der Konsole: auf einem
    deutschen Windows OEM (850), auf dem CI-Runner UTF-8. Erst UTF-8, sonst OEM."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("oem")
    return text.replace("\r\n", "\n")  # wie zuvor text=True


def run(script: Path, *args: str, stdin: str | None = None, env: dict[str, str] | None = None):
    done = subprocess.run(  # noqa: S603 - fester Pfad, eigene Dateien
        [
            str(POWERSHELL),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *args,
        ],
        input=None if stdin is None else stdin.encode("oem"),
        capture_output=True,
        timeout=120,
        check=False,
        env={**os.environ, **(env or {})},
    )
    return subprocess.CompletedProcess(
        done.args, done.returncode, _decode(done.stdout), _decode(done.stderr)
    )


def lines_of(result) -> list[str]:
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


def decode(lines: list[str]) -> dict:
    """Liest das Übergabeformat unabhängig vom Skript; hält das Format im Test fest."""
    parts = {}
    for line in lines:
        marker, ident, position, data = line.split("|")
        number, count = position.split("/")
        assert marker == "PU1"
        parts[int(number)] = data
    assert sorted(parts) == list(range(1, int(count) + 1))
    data = "".join(parts[n] for n in sorted(parts))
    assert hashlib.sha256(data.encode("ascii")).hexdigest()[:16] == ident
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return json.loads(gzip.decompress(raw).decode("utf-8"))


@pytest.fixture
def reports(tmp_path: Path) -> Path:
    folder = tmp_path / "json"
    folder.mkdir()
    for index in range(3):
        text = json.dumps({**REPORT, "name": f"app0{index}.firma.example"}, ensure_ascii=False)
        (folder / f"app0{index}.json").write_text(text, encoding="utf-8")
    # Wie system-abfrage.ps1 unter 5.1 schreibt: mit BOM.
    (folder / "app03.json").write_text(json.dumps(REPORT), encoding="utf-8-sig")
    return folder


# Seit Portal 4.0.0 kommt jeder Fehler der API im Format nach RFC 9457; die Skripte nennen
# dessen Kennung code hinter dem Status.
CODES = {400: "bad_request", 401: "token_expired", 403: "token_kind", 422: "validation_error"}


def problem(status: int) -> dict:
    return {
        "type": "about:blank",
        "title": "Fehler",
        "status": status,
        "code": CODES.get(status, "internal_error"),
        "detail": "abgelehnt",
    }


class Portal:
    """Nachgebautes Portal: nimmt Meldungen an und liefert Prüfaufträge."""

    def __init__(self, status: int = 200, checks: dict | None = None) -> None:
        self.status = status
        self.checks = checks or {"servers": []}
        self.seen: list[tuple[str, str, dict | None]] = []
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, payload: dict) -> None:
                if portal.status >= 400:
                    payload = problem(portal.status)
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(portal.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                assert self.headers["Authorization"] == f"Bearer {TOKEN}"
                portal.seen.append(("GET", self.path, None))
                self.answer(portal.checks)

            def do_POST(self) -> None:
                assert self.headers["Authorization"] == f"Bearer {TOKEN}"
                body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
                portal.seen.append(("POST", self.path, json.loads(body)))
                self.answer({"stored": 1})

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def portal() -> Iterator[Portal]:
    found = Portal()
    yield found
    found.close()


@pytest.fixture
def token(tmp_path: Path) -> Path:
    path = tmp_path / "token.txt"
    path.write_text(TOKEN + "\n", encoding="utf-8")
    return path


def test_pack_writes_lines_without_special_characters(reports: Path) -> None:
    lines = lines_of(run(TRANSFER, "-Pack", "-Kind", "systems-report", "-Path", str(reports)))
    assert len(lines) > 1
    for line in lines:
        marker, ident, _, data = line.split("|")
        assert marker == "PU1"
        assert len(ident) == 16
        assert len(data) <= 200
        assert set(data) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    packed = decode(lines)
    assert packed["kind"] == "systems-report"
    assert [item["name"] for item in packed["items"]][:3] == [
        "app00.firma.example",
        "app01.firma.example",
        "app02.firma.example",
    ]
    assert packed["items"][3] == REPORT  # die Datei mit BOM, Inhalt unverändert

    one = lines_of(
        run(TRANSFER, "-Pack", "-Kind", "systems-report", "-Path", str(reports), "-Width", "0")
    )
    assert len(one) == 1
    assert decode(one)["items"] == packed["items"]
    narrow = lines_of(
        run(TRANSFER, "-Pack", "-Kind", "systems-report", "-Path", str(reports), "-Width", "40")
    )
    assert max(len(line.split("|")[3]) for line in narrow) == 40


def test_unpack_restores_every_report_from_a_job_log(reports: Path, tmp_path: Path) -> None:
    """Zeilen in beliebiger Reihenfolge, zwischen fremden Zeilen eines Job-Protokolls."""
    lines = lines_of(run(TRANSFER, "-Pack", "-Kind", "systems-state", "-Path", str(reports)))
    random.Random(7).shuffle(lines)  # noqa: S311 - nur die Reihenfolge im Test
    log = ["2026-11-30 10:00:00 - U00011000 Job gestartet", "", *lines, "Ende, RET=0   ", lines[0]]
    out = tmp_path / "an"
    done = run(TRANSFER, "-Unpack", "-OutDirectory", str(out), stdin="\r\n".join(log))
    assert done.returncode == 0, done.stderr
    files = sorted(out.glob("*.json"))
    assert [f.name for f in files] == [f"systems-state-00{n}.json" for n in range(1, 5)]
    assert not files[0].read_bytes().startswith(b"\xef\xbb\xbf")
    assert json.loads(files[3].read_text(encoding="utf-8")) == REPORT
    assert not list(out.glob("*.neu"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda lines: lines[:-1], "unvollständig"),
        (lambda lines: [lines[0][:-3] + "AAA", *lines[1:]], "Prüfsumme"),
        (lambda lines: [*lines, lines[1][:-1] + "x"], "zweimal"),
        (lambda lines: ["nur Text ohne Marke"], "keine Zeile"),
    ],
)
def test_a_damaged_transfer_is_refused(reports: Path, tmp_path: Path, change, message) -> None:
    lines = lines_of(run(TRANSFER, "-Pack", "-Kind", "systems-report", "-Path", str(reports)))
    out = tmp_path / "an"
    done = run(TRANSFER, "-Unpack", "-OutDirectory", str(out), stdin="\n".join(change(lines)))
    assert done.returncode == 1
    assert message in done.stderr
    assert not out.exists() or not list(out.iterdir())


def test_send_posts_each_report_to_the_portal(
    reports: Path, portal: Portal, token: Path, tmp_path: Path
) -> None:
    lines = lines_of(
        run(TRANSFER, "-Pack", "-Kind", "systems-report", "-Path", str(reports), "-Remove")
    )
    assert not list(reports.glob("*.json"))  # -Remove
    target = ["-PortalUrl", portal.url, "-TokenFile", str(token)]

    dry = run(TRANSFER, "-Send", "-DryRun", *target, stdin="\n".join(lines))
    assert dry.returncode == 0, dry.stderr
    assert "4 Meldung(en)" in dry.stdout
    assert "/api/v1/systems/report" in dry.stdout
    assert portal.seen == []

    # Aus einer Umgebungsvariablen, wie ein Scheduler den Wert mitgibt.
    done = run(TRANSFER, "-Send", "-TextEnv", "PORTAL_UEBERGABE", *target, env={
        "PORTAL_UEBERGABE": " ".join(lines)
    })  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert "Gesendet: 4, abgelehnt: 0, nicht erreichbar: 0" in done.stdout
    assert [(method, path) for method, path, _ in portal.seen] == [
        ("POST", "/api/v1/systems/report")
    ] * 4
    assert portal.seen[3][2] == REPORT
    assert TOKEN not in done.stdout + done.stderr

    # Aus einer Datei; ein abgelehnter Bericht ergibt 2, ein nicht erreichbares Portal 3.
    text = tmp_path / "zeilen.txt"
    text.write_text("\n".join(lines), encoding="utf-8")
    portal.status = 400
    refused = run(TRANSFER, "-Send", "-TextPath", str(text), *target)
    assert refused.returncode == 2
    assert "HTTP 400 (bad_request)" in refused.stderr
    assert TOKEN not in refused.stdout + refused.stderr
    portal.close()
    gone = run(TRANSFER, "-Send", "-TextPath", str(text), *target)
    assert gone.returncode == 3
    assert TOKEN not in gone.stdout + gone.stderr


@pytest.mark.parametrize(
    ("kind", "path"),
    [
        ("sap-report", "/api/v1/sap/report"),
        ("systems-state", "/api/v1/systems/state"),
        ("heartbeat", "/api/v1/systems/heartbeat"),
    ],
)
def test_each_kind_has_its_address(
    kind: str, path: str, portal: Portal, token: Path, tmp_path: Path
) -> None:
    source = tmp_path / "eins.json"
    source.write_text(json.dumps(REPORT), encoding="utf-8")
    lines = lines_of(run(TRANSFER, "-Pack", "-Kind", kind, "-Path", str(source)))
    done = run(
        TRANSFER,
        "-Send",
        "-PortalUrl",
        portal.url,
        "-TokenFile",
        str(token),
        stdin="\n".join(lines),
    )
    assert done.returncode == 0, done.stderr
    assert portal.seen == [("POST", path, REPORT)]


def test_wrong_calls_are_refused(reports: Path, token: Path, tmp_path: Path) -> None:
    assert run(TRANSFER, "-Pack", "-Send").returncode == 1
    assert run(TRANSFER, "-Pack", "-Path", str(reports)).returncode == 1  # ohne -Kind
    empty = tmp_path / "leer"
    empty.mkdir()
    assert run(TRANSFER, "-Pack", "-Kind", "sap-report", "-Path", str(empty)).returncode == 1
    lines = lines_of(run(TRANSFER, "-Pack", "-Kind", "checks", "-Path", str(reports)))
    text = "\n".join(lines)
    # Prüfaufträge werden nicht gesendet; ohne https geht das Token nur an den eigenen Rechner.
    target = ["-PortalUrl", "http://portal.firma.example", "-TokenFile", str(token)]
    refused = run(TRANSFER, "-Send", *target, stdin=text)
    assert refused.returncode == 1
    assert "nicht gesendet" in refused.stderr
    lines = lines_of(run(TRANSFER, "-Pack", "-Kind", "sap-report", "-Path", str(reports)))
    plain = run(TRANSFER, "-Send", *target, stdin="\n".join(lines))
    assert plain.returncode == 1
    assert "https://" in plain.stderr


def test_heartbeat_through_two_machines(portal: Portal, token: Path, tmp_path: Path) -> None:
    """Rechner 2 holt die Aufträge, Rechner 1 prüft ohne Portal, Rechner 2 meldet."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    open_port = listener.getsockname()[1]
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    closed.close()
    portal.checks = {
        "collector": "agent1.firma.example",
        "servers": [
            {
                "server": "müller01.firma.example",
                "jobs": [
                    {
                        "check": "heartbeat",
                        "kind": "tcp",
                        "target": f"127.0.0.1:{open_port}",
                        "probe": "Abfrage",
                        "keyword": "",
                    },
                    {
                        "check": "port",
                        "kind": "tcp",
                        "target": f"127.0.0.1:{closed_port}",
                        "probe": f"Port {closed_port}",
                        "keyword": "",
                    },
                ],
            }
        ],
    }
    target = ["-PortalUrl", portal.url, "-TokenFile", str(token)]
    try:
        fetched = run(TRANSFER, "-FetchChecks", "-Collector", "Agent1.Firma.Example", *target)
        orders = lines_of(fetched)
        assert portal.seen == [
            ("GET", "/api/v1/systems/checks?collector=agent1.firma.example", None)
        ]
        assert TOKEN not in fetched.stdout

        # Rechner 1: kein Portal, kein Token.
        folder = tmp_path / "auftraege"
        unpacked = run(TRANSFER, "-Unpack", "-OutDirectory", str(folder), stdin="\n".join(orders))
        assert unpacked.returncode == 0, unpacked.stderr
        checks = folder / "checks-001.json"
        assert json.loads(checks.read_text(encoding="utf-8")) == portal.checks
        result = tmp_path / "ergebnis" / "heartbeat.json"
        probed = run(
            QUERY,
            "-Heartbeat",
            "-ChecksFile",
            str(checks),
            "-ResultFile",
            str(result),
            "-Collector",
            "agent1.firma.example",
        )
        assert probed.returncode == 0, probed.stdout + probed.stderr
        assert "Geprüft: 2, davon nicht erreichbar: 1" in probed.stdout
        written = json.loads(result.read_text(encoding="utf-8"))
        assert written["collector"] == "agent1.firma.example"
        by_check = {item["check"]: item for item in written["results"]}
        assert by_check["heartbeat"]["success"] is True
        assert by_check["heartbeat"]["server"] == "müller01.firma.example"
        assert by_check["port"]["success"] is False
        packed = lines_of(run(TRANSFER, "-Pack", "-Kind", "heartbeat", "-Path", str(result)))

        # Rechner 2 meldet.
        sent = run(TRANSFER, "-Send", *target, stdin="\n".join(packed))
        assert sent.returncode == 0, sent.stderr
        assert portal.seen[-1] == ("POST", "/api/v1/systems/heartbeat", written)

        # Eine alte Auftragsdatei: nicht weiterprüfen, sondern auffallen.
        old = time.time() - 25 * 3600
        os.utime(checks, (old, old))
        stale = run(QUERY, "-Heartbeat", "-ChecksFile", str(checks), "-ResultFile", str(result))
        assert stale.returncode == 4
        assert "Stunden alt" in stale.stdout
        missing = run(
            QUERY,
            "-Heartbeat",
            "-ChecksFile",
            str(folder / "fehlt.json"),
            "-ResultFile",
            str(result),
        )
        assert missing.returncode == 4
    finally:
        listener.close()


def test_hana_report_goes_into_a_file(tmp_path: Path, capsys) -> None:
    """hana-abfrage.py --output: Bericht als Datei, ohne Adresse und Token des Portals."""
    script = load()
    fake = tmp_path / "fake_hdbsql.py"
    from .test_hana_skript import FAKE_HDBSQL

    fake.write_text(FAKE_HDBSQL, encoding="utf-8")
    path = config(tmp_path, fake, SYSTEM)
    path.write_text(
        "\n".join(
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.startswith(("url", "token_file"))
        ),
        encoding="utf-8",
    )
    output = tmp_path / "sap.json"
    assert script.main(["--config", str(path), "--output", str(output)]) == 0
    assert f"Bericht geschrieben: {output}" in capsys.readouterr().out
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["collector"] == "verwaltung01.firma.example"
    assert [db["label"] for db in report["databases"]] == ["H01-System"]
    assert not output.with_name("sap.json.neu").exists()

    lines = lines_of(run(TRANSFER, "-Pack", "-Kind", "sap-report", "-Path", str(output)))
    assert decode(lines) == {**decode(lines), "kind": "sap-report", "items": [report]}
    assert script.main(["--config", str(path), "--output", str(tmp_path / "fehlt" / "x.json")]) == 1
