"""Seit 3.35.0: Befehl ``import-server-fields``, Produkte und Umgebung der Server aus einer CSV.

Einmalig aus dem Export eines früheren Werkzeugs ergänzen, mit einer
Zeile je Fund und Kurznamen statt vollständiger Namen; was schon gepflegt ist, bleibt.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from infraportal.__main__ import main
from infraportal.db import Database
from infraportal.firewall import fieldimport
from infraportal.firewall.repository import Repository as Firewall
from infraportal.firewall.validation import ServerInput
from infraportal.repository import Repository
from infraportal.systems.repositories.systems import ensure_system

from ..kern.test_cli import portal_env, reset_logging  # noqa: F401 - Fixtures

HEADER = '"Server","Severity","Name","Produkte","Bezeichnung","Umgebung","Wartungsgruppe","Domäne"'
ROWS = [
    # Kurzname in Großbuchstaben, zwei Zeilen mit demselben Produkt, eine mit einem zweiten.
    '"APP01","High","Update A","Schnittstellen-Server","","Produktion","Montag","firma.example"',
    '"APP01","High","Update B","Schnittstellen-Server","","Produktion","Montag","firma.example"',
    '"APP01","High","Update C","Archiv, lang","","Produktion","Montag","firma.example"',
    # Schon gepflegt: bleibt.
    '"app02","High","Update A","Neues Produkt","","Test","Dienstag","firma.example"',
    # Verschiedene Umgebungen: Umgebung bleibt leer, Produkt kommt.
    '"app03","High","Update A","Datenbank","","Test","Dienstag","firma.example"',
    '"app03","High","Update B","Datenbank","","Produktion","Dienstag","firma.example"',
    # Kurzname in zwei Domänen: die Domäne der CSV entscheidet.
    '"web01","High","Update A","Webserver","","Entwicklung","Mittwoch","zweite.example"',
    # Kurzname in zwei Domänen, Domäne passt auf keine: mehrdeutig.
    '"web02","High","Update A","Webserver","","Entwicklung","Mittwoch","dritte.example"',
    # Unbekannt, nur als System bekannt, leere Werte, leerer Name.
    '"fremd01","High","Update A","Irgendwas","","Test","Montag","firma.example"',
    '"nur-system","High","Update A","Irgendwas","","Test","Montag","firma.example"',
    '"app04","High","Update A","","","","Montag","firma.example"',
    '"","High","Update A","Ohne Server","","Test","Montag","firma.example"',
]


@pytest.fixture
def database(portal_env: Path) -> Database:  # noqa: F811 - Fixture aus test_cli
    database = Database(portal_env)
    database.migrate()
    user = Repository(database).create_user("ops", "ein-langes-passwort")
    firewall = Firewall(database)

    def server(name: str, ip: str, **fields: str) -> None:
        firewall.create_server(ServerInput(name=name, ip_address=ip, **fields).validated(), user)

    server("app01.firma.example", "10.0.10.1")
    server("app02.firma.example", "10.0.10.2", products="Altes Produkt", environment="Produktion")
    server("app03.firma.example", "10.0.10.3")
    server("app04.firma.example", "10.0.10.4")
    server("web01.firma.example", "10.0.10.5")
    server("web01.zweite.example", "10.0.20.5")
    server("web02.firma.example", "10.0.10.6")
    server("web02.zweite.example", "10.0.20.6")
    with database.transaction() as conn:
        ensure_system(conn, "nur-system.firma.example", "report", "2026-11-30T08:00:00Z")
    return database


def write(tmp_path: Path, lines: list[str], encoding: str = "utf-8-sig") -> Path:
    path = tmp_path / "export.csv"
    path.write_bytes(("\r\n".join([HEADER, *lines]) + "\r\n").encode(encoding))
    return path


def state(database: Database) -> dict[str, tuple[str, str]]:
    with database.read_snapshot() as conn:
        return {
            row["name"]: (row["products"], row["environment"])
            for row in conn.execute("SELECT name, products, environment FROM servers")
        }


def test_preview_changes_nothing_and_apply_only_fills_empty_fields(
    database: Database, tmp_path: Path, capsys
) -> None:
    source = write(tmp_path, ROWS)
    report = tmp_path / "bericht.csv"
    before = state(database)

    assert main(["import-server-fields", "--csv", str(source), "--report", str(report)]) == 0
    out = capsys.readouterr().out
    assert "Server in der CSV: 8" in out
    assert "davon im Portal gefunden: 5" in out
    assert "Produkte: 3 ergänzen, 1 schon gepflegt, 1 ohne Wert in der CSV" in out
    assert "Umgebung: 2 ergänzen, 1 schon gepflegt, 1 ohne Wert in der CSV, 1 mit" in out
    assert "Nicht im Portal: 1" in out
    assert "Im Portal ohne Stammdaten: 1" in out
    assert "Kurzname mehrdeutig: 1" in out
    assert "Probelauf: nichts geändert" in out
    assert state(database) == before

    with report.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle, delimiter=";"))
    assert rows[0] == ["Server (CSV)", "Server (Portal)", "Feld", "Ergebnis", "Wert", "Grund"]
    by_key = {(row[0], row[2]): row for row in rows[1:]}
    assert by_key[("APP01", "Produkte")][3:5] == ["ergänzt", "Schnittstellen-Server, Archiv, lang"]
    assert by_key[("app02", "Umgebung")][3:6] == ["bleibt", "Produktion", "schon gepflegt"]
    assert by_key[("app03", "Umgebung")][3] == "übersprungen"
    assert "Test | Produktion" in by_key[("app03", "Umgebung")][5]
    assert by_key[("web01", "Produkte")][1] == "web01.zweite.example"
    assert by_key[("web02", "")][3] == "mehrdeutig"
    assert "web02.firma.example, web02.zweite.example" in by_key[("web02", "")][5]
    assert by_key[("fremd01", "")][3] == "nicht gefunden"
    assert by_key[("nur-system", "")][1:4] == ["nur-system.firma.example", "", "ohne Stammdaten"]

    assert main(["import-server-fields", "--csv", str(source), "--apply"]) == 0
    assert "Geschrieben: 3 Server geändert." in capsys.readouterr().out
    after = state(database)
    assert after["app01.firma.example"] == ("Schnittstellen-Server, Archiv, lang", "Produktion")
    assert after["app02.firma.example"] == ("Altes Produkt", "Produktion")  # nicht überschrieben
    assert after["app03.firma.example"] == ("Datenbank", "")
    assert after["app04.firma.example"] == ("", "")
    assert after["web01.zweite.example"] == ("Webserver", "Entwicklung")
    assert after["web01.firma.example"] == ("", "")
    assert after["web02.firma.example"] == after["web02.zweite.example"] == ("", "")
    with database.read_snapshot() as conn:
        entry = conn.execute(
            "SELECT actor, target FROM audit_log WHERE action = 'Server aus CSV ergänzen'"
        ).fetchone()
    assert (entry["actor"], entry["target"]) == ("System", "3 Server geändert, Datei export.csv")

    # Ein zweiter Lauf ändert nichts mehr.
    assert main(["import-server-fields", "--csv", str(source), "--apply"]) == 0
    assert "Geschrieben: 0 Server geändert." in capsys.readouterr().out
    assert state(database) == after


def test_a_value_entered_between_preview_and_apply_stays(database: Database) -> None:
    sources = fieldimport.read_sources("\n".join([HEADER, ROWS[0]]))
    decisions = fieldimport.plan(database, sources)
    with database.transaction() as conn:
        conn.execute("UPDATE servers SET environment = 'Test' WHERE name = 'app01.firma.example'")
    assert fieldimport.apply(database, decisions) == 1  # nur das Produkt
    assert state(database)["app01.firma.example"] == ("Schnittstellen-Server", "Test")


def test_other_layouts_are_read(database: Database, tmp_path: Path, capsys) -> None:
    """Semikolon, Windows-1252 und eigene Spaltennamen, wie Excel eine CSV speichert."""
    path = tmp_path / "excel.csv"
    text = "Rechner;Produkt;Stufe\r\napp01;Kundenportal;Qualitätssicherung\r\n"
    path.write_bytes(text.encode("cp1252"))
    args = ["import-server-fields", "--csv", str(path), "--apply"]
    names = ["--server-column", "Rechner", "--products-column", "Produkt"]
    assert main([*args, *names, "--environment-column", "Stufe"]) == 0
    assert state(database)["app01.firma.example"] == (
        "Kundenportal",
        "Qualitätssicherung",
    )
    capsys.readouterr()
    # Fehlt eine Spalte, nennt die Meldung sie und die gefundenen.
    assert main(args) == 2
    err = capsys.readouterr().err
    assert "Spalte fehlt: Server, Produkte, Umgebung" in err
    assert "Rechner, Produkt, Stufe" in err


def test_the_domain_column_can_be_named(database: Database, tmp_path: Path, capsys) -> None:
    """Die Spalte der Domäne heißt in jeder Quelle anders: Ohne den Schalter fehlt die Domäne,
    und der Kurzname bleibt mehrdeutig; mit ihm entscheidet sie."""
    path = tmp_path / "zone.csv"
    text = "Server,Produkte,Umgebung,Zone\nweb01,Webserver,Test,zweite.example\n"
    path.write_text(text, encoding="utf-8")
    args = ["import-server-fields", "--csv", str(path), "--apply"]
    assert main(args) == 0
    assert "Kurzname mehrdeutig: 1" in capsys.readouterr().out
    assert state(database)["web01.zweite.example"] == ("", "")
    assert main([*args, "--domain-column", "Zone"]) == 0
    capsys.readouterr()
    after = state(database)
    assert after["web01.zweite.example"] == ("Webserver", "Test")
    assert after["web01.firma.example"] == ("", "")


def test_a_full_name_in_the_csv_matches_only_itself(database: Database) -> None:
    lines = [
        HEADER,
        '"web01.firma.example","High","x","Webserver","","Test","Montag",""',
        '"web01.unbekannt.example","High","x","Webserver","","Test","Montag",""',
    ]
    decisions = fieldimport.plan(database, fieldimport.read_sources("\n".join(lines)))
    assert [(d.source, d.server, d.action) for d in decisions] == [
        ("web01.firma.example", "web01.firma.example", "ergänzt"),
        ("web01.firma.example", "web01.firma.example", "ergänzt"),
        ("web01.unbekannt.example", "", "nicht gefunden"),
    ]


def test_the_report_keeps_excel_from_reading_formulas(tmp_path: Path) -> None:
    """Die Werte stammen aus einer fremden CSV. Bis 4.11.0 schrieb der Bericht sie unverändert;
    jetzt über ``csvexport`` wie jeder Export, mit Apostroph vor allem, was eine Formel wäre."""
    decisions = [
        fieldimport.Decision(
            "=cmd|' /C calc'!A0",
            "app01.firma.example",
            fieldimport.FIELD_PRODUCTS,
            fieldimport.ACTION_SET,
            "+SUM(1)",
            "@grund",
        ),
        fieldimport.Decision("app02", "", "", fieldimport.ACTION_UNKNOWN, "Ärger; hier"),
    ]
    path = tmp_path / "bericht.csv"
    fieldimport.write_report(path, decisions)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert not raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")
    assert raw.count(b"\r\n") == 3
    assert raw.count(b"\n") == 3
    rows = list(csv.reader(raw.decode("utf-8-sig").splitlines(), delimiter=";"))
    assert rows[0] == ["Server (CSV)", "Server (Portal)", "Feld", "Ergebnis", "Wert", "Grund"]
    assert rows[1] == [
        "'=cmd|' /C calc'!A0",
        "app01.firma.example",
        fieldimport.FIELD_TITLES[fieldimport.FIELD_PRODUCTS],
        fieldimport.ACTION_SET,
        "'+SUM(1)",
        "'@grund",
    ]
    assert rows[2] == ["app02", "", "", fieldimport.ACTION_UNKNOWN, "Ärger; hier", ""]
