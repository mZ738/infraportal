"""Seit 3.13.0: Skript hana-abfrage.py gegen nachgebaute hdbsql, hdbcli und ein nachgebautes
Portal. Eine echte HANA gibt es im Projekt nicht; geprüft ist hier das Lesen der Ausgabe, die
Wahl des Wegs, die Fehlerbehandlung und der Bericht."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from infraportal.sap import report as portal_report

SCRIPT = Path(__file__).parent.parent.parent / "deploy" / "skripte" / "hana-abfrage.py"
TOKEN = "t" * 40

# Nachbau von hdbsql: gibt je Abfrage Zeilen in der Aufmachung von hdbsql aus (Kopfzeile,
# Anführungszeichen, Schlusszeile). Die Werte stehen hexadezimal hinter der Marke, wie das SQL
# des Skripts sie bildet. Der Schlüssel „KAPUTT“ scheitert wie eine falsche Anmeldung.
FAKE_HDBSQL = r"""
import sys
args = sys.argv[1:]
key = args[args.index("-U") + 1]
sql = args[-1]
if key == "KAPUTT":
    sys.stderr.write("* -10709: Connection failed (RTE:[89006] System error: geheim@hanahost)\n")
    sys.exit(3)
def row(*values):
    return '"~R|' + "|".join(v.encode("utf-8").hex().upper() for v in values) + '"'
rows = []
if "FROM SYS.M_DATABASE)" in sql:
    rows = [row("H01", "SYSTEMDB", "hana01", "2.00.076.00", "3600")]
elif "FROM SYS.M_DATABASES)" in sql:
    rows = [row("SYSTEMDB", "YES"), row("H01", "YES")]
elif "M_BLOCKED_TRANSACTIONS" in sql:
    rows = [row("0")]
elif "M_TABLE_LOCKS" in sql:
    if key == "SPERRE":
        sys.stderr.write("* 258: insufficient privilege: Not authorized\n")
        sys.exit(1)
    rows = [row("1")]
elif "STATISTICS_ALERTS" in sql:
    text = "Zeile 1\n\"Zeile\" 2 | ä"
    rows = [row("2026-11-25 08:00:00", "hana01", "Plattenplatz", text, "4", "")]
elif "M_LICENSE" in sql:
    rows = [row("SAP-HANA", "", "TRUE", "TRUE", "FALSE")]
print("R")
for line in rows:
    print(line)
print(f"{len(rows)} rows selected (overall time 1234 usec; server time 567 usec)")
"""


def load():
    spec = importlib.util.spec_from_file_location("hana_abfrage_skript", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script():
    return load()


@pytest.fixture
def fake_hdbsql(tmp_path: Path) -> Path:
    path = tmp_path / "fake_hdbsql.py"
    path.write_text(FAKE_HDBSQL, encoding="utf-8")
    return path


class Portal:
    """Bei einem Fehler antwortet es wie das Portal seit 4.0.0 (RFC 9457)."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.seen: list[tuple[str, dict]] = []
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                assert self.headers["Authorization"] == f"Bearer {TOKEN}"
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                portal.seen.append((self.path, body))
                answer = {"stored": len(body["databases"]), "interval_minutes": 5}
                if portal.status >= 400:
                    answer = {"status": portal.status, "code": "validation_error", "detail": "x"}
                raw = json.dumps(answer).encode()
                self.send_response(portal.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def config(tmp_path: Path, fake: Path | None, databases: str, url: str = "") -> Path:
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n", encoding="utf-8")
    lines = [
        "[portal]",
        f"url = {url}",
        f"token_file = {token}",
        "collector = verwaltung01.firma.example",
        "timeout = 20",
    ]
    if fake is not None:
        # Der Nachbau ist ein Python-Skript: Python als hdbsql, das Skript als erster Schalter.
        lines += [f"hdbsql = {sys.executable}", f"hdbsql_options = {fake}"]
    path = tmp_path / "hana-abfrage.ini"
    path.write_text("\n".join(lines) + "\n" + databases, encoding="utf-8")
    return path


SYSTEM = "[db:H01-System]\nsid = h01\nkind = system\nkey = GUT\n"


# --- Abfragen und ihre Ausgabe ---------------------------------------------------------------


def test_queries_match_the_portal(script) -> None:
    assert {name: spec[1] for name, spec in script.QUERIES.items()} == portal_report.QUERIES
    assert script.FIRST == portal_report.Q_IDENTITY
    assert script.MAX_ROWS == portal_report.MAX_ROWS
    assert script.MAX_FIELD == portal_report.MAX_FIELD


def test_statement_wraps_every_column(script) -> None:
    sql = script.statement("databases")
    assert sql.startswith("SELECT '~R|' || IFNULL(BINTOHEX(TO_BINARY(LEFT(IFNULL(TO_NVARCHAR(C1)")
    assert sql.count("BINTOHEX") == 2
    assert sql.endswith("FROM SYS.M_DATABASES) ORDER BY C1 LIMIT 500")
    for name in script.QUERIES:
        text = script.statement(name, "SAPHANADB")
        assert ";" not in text, name
        assert "\n" not in text, name
    # Seit Skript-Version 2: ABAP-Tabellen nur mit gültigem Schema, in Anführungszeichen.
    assert 'FROM "SAPHANADB".TBTCO' in script.statement("jobs", "SAPHANADB")
    for bad in ("", "A;B", "x y", "1A"):
        with pytest.raises(script.QueryError, match="schema"):
            script.statement("jobs", bad)


@pytest.mark.parametrize(
    "output",
    [
        'R\n"~R|4831|594553"\n"~R|53595354454D4442|4E4F"\n2 rows selected\n',
        "| R              |\n| -------------- |\n| ~R|4831|594553 |\n"
        "| ~R|53595354454D4442|4E4F |\n",
        "~R|4831|594553\r\n~R|53595354454d4442|4e4f\r\n",
    ],
)
def test_rows_are_read_from_any_layout(script, output: str) -> None:
    assert script.parse_rows(output, 2) == [["H1", "YES"], ["SYSTEMDB", "NO"]]


def test_rows_with_empty_values_and_bad_output(script) -> None:
    assert script.parse_rows('"~R||41"\n', 2) == [["", "A"]]
    assert script.parse_rows("0 rows selected\n", 2) == []
    with pytest.raises(script.QueryError, match="Spaltenzahl"):
        script.parse_rows("~R|41\n", 2)
    with pytest.raises(script.QueryError, match="kein Hex"):
        script.parse_rows("~R|4|41\n", 2)


# --- Weg über hdbsql -------------------------------------------------------------------------


def test_hdbsql_run_builds_a_report(script, tmp_path: Path, fake_hdbsql: Path) -> None:
    portal, databases = script.read_config(config(tmp_path, fake_hdbsql, SYSTEM))
    report = script.build_report(portal, databases)
    assert report["collector"] == "verwaltung01.firma.example"
    found = report["databases"][0]
    assert (found["label"], found["sid"], found["kind"], found["method"]) == (
        "H01-System",
        "H01",
        "system",
        "hdbsql",
    )
    queries = found["queries"]
    assert queries["identity"] == {"rows": [["H01", "SYSTEMDB", "hana01", "2.00.076.00", "3600"]]}
    assert queries["databases"]["rows"] == [["SYSTEMDB", "YES"], ["H01", "YES"]]
    assert queries["locks"] == {"rows": [["1"]]}
    assert queries["replication"] == {"rows": []}
    # Zeilenumbruch, Anführungszeichen, Trennzeichen und Umlaut überstehen den Weg.
    assert queries["alerts"]["rows"][0][3] == 'Zeile 1\n"Zeile" 2 | ä'
    # Ohne schema laufen die Abfragen auf Tabellen des ABAP-Systems nicht.
    assert set(queries) == set(script.QUERIES) - set(script.ABAP_QUERIES)
    # Das Portal nimmt genau diesen Bericht an.
    parsed = portal_report.parse_report(report)
    assert parsed.databases[0].reachable


def test_tenant_skips_queries_of_the_system_database(
    script, tmp_path: Path, fake_hdbsql: Path
) -> None:
    text = "[db:H01-Tenant]\nsid = H01\nkind = tenant\nkey = GUT\n"
    portal, databases = script.read_config(config(tmp_path, fake_hdbsql, text))
    queries = script.build_report(portal, databases)["databases"][0]["queries"]
    assert "alerts" not in queries
    assert "checkers" not in queries
    assert "license" in queries


def test_failed_query_keeps_the_others_and_hides_the_text(
    script, tmp_path: Path, fake_hdbsql: Path
) -> None:
    text = SYSTEM.replace("GUT", "SPERRE")
    portal, databases = script.read_config(config(tmp_path, fake_hdbsql, text))
    queries = script.build_report(portal, databases)["databases"][0]["queries"]
    assert queries["locks"] == {"error": "hdbsql Rückgabewert 1, SQL-Fehler 258"}
    assert "rows" in queries["blocked"]
    assert "rows" in queries["license"]


def test_unreachable_database_stops_after_the_first_query(
    script, tmp_path: Path, fake_hdbsql: Path
) -> None:
    text = (
        SYSTEM.replace("GUT", "KAPUTT") + "[db:H01-Tenant]\nsid = H01\nkind = tenant\nkey = GUT\n"
    )
    portal, databases = script.read_config(config(tmp_path, fake_hdbsql, text))
    report = script.build_report(portal, databases)
    first, second = report["databases"]
    assert first["queries"] == {"identity": {"error": "hdbsql Rückgabewert 3, SQL-Fehler -10709"}}
    assert "geheim" not in json.dumps(report)
    assert "rows" in second["queries"]["identity"]
    lines = script.summary(report)
    assert lines[0].startswith("H01-System (hdbsql,")
    assert lines[0].endswith("nicht erreichbar: hdbsql Rückgabewert 3, SQL-Fehler -10709")
    assert lines[1].endswith("in Ordnung")
    assert not portal_report.parse_report(report).databases[0].reachable


def test_missing_hdbsql_and_timeout_are_reported(script, tmp_path: Path) -> None:
    text = SYSTEM + "method = hdbsql\n"
    portal, databases = script.read_config(config(tmp_path, None, text))
    portal["hdbsql"] = str(tmp_path / "gibt-es-nicht")
    queries = script.build_report(portal, databases)["databases"][0]["queries"]
    assert queries == {"identity": {"error": "hdbsql nicht ausführbar (FileNotFoundError)"}}
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    portal.update(hdbsql=sys.executable, hdbsql_options=[str(slow)], timeout=1)
    queries = script.build_report(portal, databases)["databases"][0]["queries"]
    assert queries == {"identity": {"error": "Zeitgrenze von 1 s überschritten"}}


# --- Weg über hdbcli -------------------------------------------------------------------------


class FakeError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__("Verbindung zu geheim@hanahost gescheitert")
        self.errorcode = code


def install_hdbcli(monkeypatch: pytest.MonkeyPatch, seen: list[dict], fail: int = 0) -> None:
    class Cursor:
        def execute(self, sql: str) -> None:
            self.sql = sql
            if "M_TABLE_LOCKS" in sql:
                raise FakeError(258)

        def fetchall(self):
            if "FROM SYS.M_DATABASE)" in self.sql:
                values = ("H02", "H02", "hana02", "2.00.076.00", "60")
                return [("~R|" + "|".join(v.encode().hex() for v in values),)]
            return []

        def close(self) -> None:
            pass

    class Connection:
        def cursor(self) -> Cursor:
            return Cursor()

        def close(self) -> None:
            seen.append({"closed": True})

    def connect(**options):
        seen.append(options)
        if fail:
            raise FakeError(fail)
        return Connection()

    package = types.ModuleType("hdbcli")
    package.dbapi = types.SimpleNamespace(connect=connect)
    monkeypatch.setitem(sys.modules, "hdbcli", package)


TENANT = (
    "[db:H02-Tenant]\nsid = H02\nkind = tenant\nhost = hana02\nport = 30015\n"
    "user = PORTAL_MONITOR\npassword_file = {pw}\nvalidate_certificate = no\n"
)


def test_hdbcli_with_password_file(script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict] = []
    install_hdbcli(monkeypatch, seen)
    secret = tmp_path / "h02.pw"
    secret.write_text("ein-passwort\n", encoding="utf-8")
    portal, databases = script.read_config(config(tmp_path, None, TENANT.format(pw=secret)))
    found = script.build_report(portal, databases)["databases"][0]
    assert found["method"] == "hdbcli"
    assert seen[0] == {
        "address": "hana02",
        "port": 30015,
        "user": "PORTAL_MONITOR",
        "password": "ein-passwort",
        "encrypt": True,
        "sslValidateCertificate": False,
    }
    assert seen[-1] == {"closed": True}
    assert found["queries"]["identity"]["rows"][0][2] == "hana02"
    assert found["queries"]["locks"] == {"error": "SQL-Fehler 258"}
    assert "ein-passwort" not in json.dumps(found)


def test_hdbcli_with_key_when_hdbsql_is_missing(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict] = []
    install_hdbcli(monkeypatch, seen)
    portal, databases = script.read_config(config(tmp_path, None, SYSTEM))
    portal["hdbsql"] = "hdbsql-gibt-es-hier-nicht"
    found = script.build_report(portal, databases)["databases"][0]
    assert found["method"] == "hdbcli"
    assert seen[0] == {"userkey": "GUT"}


def test_hdbcli_connection_failure_hides_the_text(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_hdbcli(monkeypatch, [], fail=-10709)
    secret = tmp_path / "h02.pw"
    secret.write_text("x", encoding="utf-8")
    portal, databases = script.read_config(config(tmp_path, None, TENANT.format(pw=secret)))
    queries = script.build_report(portal, databases)["databases"][0]["queries"]
    assert queries == {"identity": {"error": "keine Verbindung (SQL-Fehler -10709)"}}


def test_hdbcli_missing_is_reported(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "hdbcli", None)
    portal, databases = script.read_config(config(tmp_path, None, SYSTEM + "method = hdbcli\n"))
    queries = script.build_report(portal, databases)["databases"][0]["queries"]
    assert queries == {"identity": {"error": "hdbcli ist nicht installiert"}}


# --- Konfiguration und Senden ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "kein Abschnitt"),
        ("[db:A]\nsid = H0\nkind = system\nkey = K\n", "sid"),
        ("[db:A]\nsid = H01\nkind = db\nkey = K\n", "kind"),
        ("[db:A]\nsid = H01\nkind = system\nmethod = odbc\nkey = K\n", "method"),
        ("[db:A]\nsid = H01\nkind = system\nmethod = hdbsql\n", "braucht key"),
        ("[db:A]\nsid = H01\nkind = system\nhost = h\n", "port, user, password_file"),
        (
            "[db:A]\nsid = H01\nkind = system\nhost = h\nport = x\nuser = u\npassword_file = p\n",
            "port",
        ),
        ("[db:A/B]\nsid = H01\nkind = system\nkey = K\n", "Name nach"),
        (
            "[db:A]\nsid = H01\nkind = system\nkey = K\n"
            "[db:a]\nsid = H01\nkind = tenant\nkey = K\n",
            "demselben Namen",
        ),
    ],
)
def test_config_errors_name_the_field(script, tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(script.ConfigError, match=message):
        script.read_config(config(tmp_path, None, text))


def test_config_needs_the_portal_section(script, tmp_path: Path) -> None:
    path = tmp_path / "leer.ini"
    path.write_text(SYSTEM, encoding="utf-8")
    with pytest.raises(script.ConfigError, match="portal"):
        script.read_config(path)
    with pytest.raises(script.ConfigError, match="nicht lesbar"):
        script.read_config(tmp_path / "fehlt.ini")


def test_main_sends_the_report(script, tmp_path: Path, fake_hdbsql: Path, capsys) -> None:
    portal = Portal()
    try:
        path = config(tmp_path, fake_hdbsql, SYSTEM, url=portal.url)
        assert script.main(["--config", str(path)]) == 0
    finally:
        portal.close()
    ((where, body),) = portal.seen
    assert where == "/api/v1/sap/report"
    assert body["script_version"] == script.VERSION
    out = capsys.readouterr().out
    assert "H01-System (hdbsql" in out
    assert "1 Datenbanken übernommen" in out


@pytest.mark.parametrize(
    "url", ["http://portal.firma.example", "http://localhost.firma.example", "http://127.0.0.10"]
)
def test_main_refuses_to_send_the_token_unencrypted(
    script, tmp_path: Path, fake_hdbsql: Path, capsys, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(script, "send", lambda *_: pytest.fail("darf nicht senden"))
    path = config(tmp_path, fake_hdbsql, SYSTEM, url=url)
    assert script.main(["--config", str(path)]) == 1
    assert "https://" in capsys.readouterr().err


def test_main_exit_codes(script, tmp_path: Path, fake_hdbsql: Path, capsys) -> None:
    portal = Portal(status=422)
    try:
        path = config(tmp_path, fake_hdbsql, SYSTEM, url=portal.url)
        assert script.main(["--config", str(path)]) == 2
    finally:
        portal.close()
    assert "HTTP 422 (validation_error)" in capsys.readouterr().err
    without = config(tmp_path, fake_hdbsql, SYSTEM, url="")
    assert script.main(["--config", str(without)]) == 1
    assert "url fehlt" in capsys.readouterr().err
    # Ohne Portal: Der Bericht geht auf die Standardausgabe.
    assert script.main(["--config", str(without), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["databases"][0]["sid"] == "H01"
