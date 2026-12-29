#!/usr/bin/env python3
"""Zustand von SAP-HANA-Datenbanken abfragen und an das Infrastruktur-Portal melden.

Für die Anwendung „SAP“. Das Portal erreicht die HANA-Server nicht selbst;
dieses Skript läuft dort, wo die Datenbanken erreichbar sind (auf dem HANA-Host oder auf einem
Rechner mit dem HANA-Client), per Zeitplan alle 5 Minuten. Es liest nur. Braucht Python 3.9 oder
neuer (docs/sap.md).

Zwei Wege zur Datenbank, je Datenbank automatisch gewählt (oder mit method festgelegt):

    hdbsql   Kommandozeilen-Client von SAP, liegt auf dem HANA-Server und im HANA-Client.
             Anmeldung nur mit einem Schlüssel aus dem hdbuserstore des Kontos, unter dem das
             Skript läuft. Ein Passwort kennt das Skript auf diesem Weg nicht.
    hdbcli   Python-Treiber von SAP (pip install hdbcli, eigene Lizenz von SAP; wird nicht
             mitgeliefert). Anmeldung mit demselben Schlüssel oder mit Benutzer und einer
             Passwortdatei, die nur das Konto lesen darf.

Schlüssel anlegen (als das Konto, unter dem das Skript läuft; Beispiel für eine System-DB):

    hdbuserstore SET PORTAL_H01_SYS hanahost:30013@SYSTEMDB PORTAL_MONITOR
    hdbuserstore SET PORTAL_H01_TEN hanahost:30013@H01 PORTAL_MONITOR

Der Datenbank-Benutzer braucht nur Leserechte auf die Systemsichten (SYS.M_DATABASE,
M_DATABASES, M_SERVICES, M_LICENSE, M_SERVICE_REPLICATION, M_BLOCKED_TRANSACTIONS, M_DISKS,
M_TABLE_LOCKS, M_BACKUP_CATALOG) und in der System-DB auf das Schema _SYS_STATISTICS. Der
Administration Guide von SAP nennt dafür das Systemrecht CATALOG READ und SELECT auf
_SYS_STATISTICS.

Dazu kommen, je Datenbank:

    certificates   eigene Zertifikate der HANA (SYS.PSE_CERTIFICATES, SYS.CERTIFICATES) mit
                   Ablauf. Ob ohne TRUST ADMIN alle Zeilen sichtbar sind, ist nicht belegt.
    security       Benutzer SYSTEM deaktiviert (SYS.USERS), global_auditing_state
                   (SYS.M_INIFILE_CONTENTS), aktive Audit-Policies (SYS.AUDIT_POLICIES),
                   Passwortrichtlinie (SYS.M_PASSWORD_POLICY)
    backup_sizes   Dauer und Größe der Voll-Backups der letzten 30 Tage
                   (SYS.M_BACKUP_CATALOG, SYS.M_BACKUP_CATALOG_FILES)

Und zum Speicherplatz, je Datenbank:

    disks          Größe und Belegung des Dateisystems für Data und Log (SYS.M_DISKS,
                   USAGE_TYPE DATA und LOG); daraus rechnet das Portal „voll in X Tagen“.
                   Die Spalten sind aus Beispielen von SAP Community und Herstellern von
                   Überwachung übernommen, gegen die Referenzseite von SAP sind sie
                   nicht geprüft. Scheitert die Abfrage, steht der Fehler im Portal; skip = disks
                   schaltet sie ab.

und mit schema = <Schema des ABAP-Systems> nur in diesem Abschnitt, Tabellen des SAP-Systems,
alle Mandanten (SELECT auf genau diese Tabellen):

    jobs           Hintergrundjobs je Mandant und Status: heute beendet oder aktiv (TBTCO)
    job_failures   abgebrochene Jobs seit gestern (TBTCO, Status A); ohne Joblog: Der liegt in
                   der TemSe, nicht lesbar per SQL
    shortdumps     Kurzdumps seit gestern je Mandant und Tag (SNAP_BEG); nur die Zahl
    updates        Verbuchungsaufträge je Mandant, davon älter als eine Stunde (VBHDR)
    trfc           tRFC-Aufrufe in Fehlerzuständen je Ziel (ARFCSSTATE)
    qrfc           Ausgangs-Queues je Mandant, Queue, Ziel und Zustand (TRFCQOUT)
    idocs          IDocs der letzten 7 Tage je Mandant, Richtung, Status, Nachrichtentyp (EDIDC)
    software       Komponenten mit Release und Support Package (CVERS). Dieses Recht kommt zu
                   den anderen hinzu: GRANT SELECT ON "<Schema>"."CVERS" TO <Benutzer>. Fehlt
                   es, meldet das Skript nur für diese Abfrage einen Fehler, alles andere läuft.

Einzelne Abfragen abschalten: skip = idocs, shortdumps (im Abschnitt der Datenbank).

Konfiguration (INI-Datei, Vorgabe hana-abfrage.ini neben dem Skript):

    [portal]
    url = https://portal.firma.example
    token_file = /etc/hana-abfrage/token      ; Datei mit dem API-Token, sonst nichts
    ; ca_file = /etc/hana-abfrage/ca.pem      ; Zertifikat der eigenen CA für HTTPS
    ; collector = verwaltung01.firma.example  ; Vorgabe: Name dieses Rechners
    ; timeout = 30                            ; Sekunden je Abfrage
    ; hdbsql = /usr/sap/H01/HDB00/exe/hdbsql  ; Vorgabe: hdbsql aus dem PATH
    ; hdbsql_options = -j                     ; Schalter vor -U

    [db:H01-System]
    sid = H01
    kind = system                             ; system oder tenant
    key = PORTAL_H01_SYS

    [db:H01-Tenant]
    sid = H01
    kind = tenant
    key = PORTAL_H01_TEN
    ; schema = SAPHANADB                      ; Schema des ABAP-Systems
    ; skip = idocs                            ; Abfragen, die nicht laufen sollen

    ; Ohne hdbuserstore, nur mit hdbcli:
    ; [db:H02-Tenant]
    ; sid = H02
    ; kind = tenant
    ; method = hdbcli
    ; host = hanahost2
    ; port = 30015
    ; user = PORTAL_MONITOR
    ; password_file = /etc/hana-abfrage/h02.pw
    ; encrypt = yes
    ; validate_certificate = yes

Mehrere SAP-Systeme auf einem Host sind mehrere Abschnitte. Fällt eine Datenbank aus, laufen
die anderen weiter; die ausgefallene wird als „nicht erreichbar“ gemeldet.

Aufruf:

    python3 hana-abfrage.py                      abfragen und melden
    python3 hana-abfrage.py --config /pfad.ini
    python3 hana-abfrage.py --dry-run            abfragen und den Bericht ausgeben, nicht senden
    python3 hana-abfrage.py --output bericht.json   abfragen und den Bericht in eine Datei
                                                 schreiben, nicht senden

--output ist für Rechner, die das Portal nicht erreichen: Den Bericht übergibt dann
portal-uebergabe.ps1 (-Pack hier, -Send auf einem Rechner mit Verbindung zum Portal). [portal]
braucht dafür weder url noch token_file.

Rückgabewert: 0 gemeldet (auch wenn Datenbanken nicht erreichbar waren), 1 Konfiguration
fehlerhaft, 2 das Portal hat den Bericht nicht angenommen.

Jede Abfrage liefert ihre Zeilen als eine einzige Spalte: die Werte hexadezimal, getrennt durch
„|“, mit der Marke „~R|“ davor. So hängt das Lesen nicht davon ab, wie hdbsql Tabellen
formatiert, und Zeilenumbrüche oder Anführungszeichen in Werten stören nicht.
"""

from __future__ import annotations

import argparse
import configparser
import contextlib
import json
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "4"
# Unverschlüsselt nur zum eigenen Rechner, etwa für einen Test.
URL_ERLAUBT = re.compile(r"https://|http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)")
MARK = "~R|"
MAX_FIELD = 2000
MAX_ROWS = 500
KIND_SYSTEM, KIND_TENANT = "system", "tenant"
METHOD_AUTO, METHOD_HDBSQL, METHOD_HDBCLI = "auto", "hdbsql", "hdbcli"
BOTH = (KIND_SYSTEM, KIND_TENANT)

_ALERTS = """
SELECT TO_VARCHAR(s.ALERT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS') AS C1, s.ALERT_HOST AS C2,
       r.ALERT_NAME AS C3, s.ALERT_DETAILS AS C4, TO_INTEGER(s.ALERT_RATING) AS C5,
       r.ALERT_USERACTION AS C6
FROM _SYS_STATISTICS.STATISTICS_ALERTS s
JOIN _SYS_STATISTICS.STATISTICS_ALERT_INFORMATION r ON r.ALERT_ID = s.ALERT_ID
JOIN _SYS_STATISTICS.STATISTICS_SCHEDULE schedule ON schedule.ID = s.ALERT_ID
JOIN (
    SELECT MAX(snapshot_id) AS max_snapshot_id, alert_id
    FROM _SYS_STATISTICS.STATISTICS_ALERTS alerts
    JOIN _SYS_STATISTICS.STATISTICS_SCHEDULE schedule ON schedule.ID = alerts.ALERT_ID
    WHERE schedule.ID != 999 AND alerts.ALERT_RATING != 0
      AND GREATEST(IFNULL(schedule.LATEST_START_SNAPSHOT_ID, '2000-01-01'),
                   IFNULL(LOCALTOUTC(schedule.LATEST_START_SERVERTIME_MANUAL), '2000-01-01'))
          <= alerts.snapshot_id
    GROUP BY alert_id
    UNION
    SELECT snapshot_id, alerts.ALERT_ID
    FROM _SYS_STATISTICS.STATISTICS_ALERTS alerts
    JOIN _SYS_STATISTICS.STATISTICS_SCHEDULE schedule ON schedule.ID = alerts.ALERT_ID
    WHERE schedule.ID = 999
      AND UTCTOLOCAL(alerts.snapshot_id) = schedule.LATEST_START_SERVERTIME_MANUAL
      AND ADD_SECONDS(schedule.LATEST_START_SERVERTIME_MANUAL, schedule.INTERVALLENGTH)
          > CURRENT_TIMESTAMP
) t ON s.ALERT_ID = t.ALERT_ID AND s.SNAPSHOT_ID = t.max_snapshot_id
WHERE schedule.STATUS != 'Inactive'
"""

# Name: (Arten der Datenbank, Zahl der Spalten, SQL mit den Spalten C1..Cn, Sortierung).
# Die Namen und Spalten kennt das Portal; eine Änderung hier braucht dort dieselbe.
QUERIES = {
    "identity": (
        BOTH,
        5,
        "SELECT SYSTEM_ID AS C1, DATABASE_NAME AS C2, HOST AS C3, VERSION AS C4,"
        " SECONDS_BETWEEN(START_TIME, CURRENT_TIMESTAMP) AS C5 FROM SYS.M_DATABASE",
        "",
    ),
    "databases": (
        BOTH,
        2,
        "SELECT DATABASE_NAME AS C1, ACTIVE_STATUS AS C2 FROM SYS.M_DATABASES",
        "C1",
    ),
    "replication": (
        BOTH,
        2,
        "SELECT REPLICATION_STATUS AS C1, COUNT(*) AS C2 FROM SYS.M_SERVICE_REPLICATION"
        " GROUP BY REPLICATION_STATUS",
        "C1",
    ),
    "blocked": (
        BOTH,
        1,
        "SELECT COUNT(*) AS C1 FROM SYS.M_BLOCKED_TRANSACTIONS"
        " WHERE SECONDS_BETWEEN(BLOCKED_TIME, CURRENT_TIMESTAMP) > 60",
        "",
    ),
    "locks": (
        BOTH,
        1,
        "SELECT COUNT(*) AS C1 FROM SYS.M_TABLE_LOCKS"
        " WHERE SECONDS_BETWEEN(ACQUIRED_TIME, CURRENT_TIMESTAMP) > 60",
        "",
    ),
    "backups": (
        BOTH,
        3,
        "SELECT ENTRY_TYPE_NAME AS C1,"
        " TO_VARCHAR(UTC_START_TIME, 'YYYY-MM-DD HH24:MI:SS') AS C2, STATE_NAME AS C3"
        " FROM SYS.M_BACKUP_CATALOG WHERE ENTRY_ID IN"
        " (SELECT MAX(ENTRY_ID) FROM SYS.M_BACKUP_CATALOG GROUP BY ENTRY_TYPE_NAME)",
        "C1",
    ),
    "alerts": ((KIND_SYSTEM,), 6, " ".join(_ALERTS.split()), "C1 DESC"),
    "services": (
        BOTH,
        4,
        "SELECT HOST AS C1, PORT AS C2, SERVICE_NAME AS C3, ACTIVE_STATUS AS C4"
        " FROM SYS.M_SERVICES",
        "C1, C2",
    ),
    "license": (
        BOTH,
        5,
        "SELECT PRODUCT_NAME AS C1,"
        " TO_VARCHAR(EXPIRATION_DATE, 'YYYY-MM-DD HH24:MI:SS') AS C2, PERMANENT AS C3,"
        " VALID AS C4, LOCKED_DOWN AS C5 FROM SYS.M_LICENSE",
        "C1",
    ),
    "backup_success": (
        BOTH,
        2,
        "SELECT ENTRY_TYPE_NAME AS C1,"
        " TO_VARCHAR(MAX(UTC_END_TIME), 'YYYY-MM-DD HH24:MI:SS') AS C2"
        " FROM SYS.M_BACKUP_CATALOG WHERE STATE_NAME = 'successful' GROUP BY ENTRY_TYPE_NAME",
        "C1",
    ),
    "replication_details": (
        BOTH,
        5,
        "SELECT DISTINCT SECONDARY_SITE_NAME AS C1, SECONDARY_HOST AS C2,"
        " REPLICATION_MODE AS C3, REPLICATION_STATUS AS C4, REPLICATION_STATUS_DETAILS AS C5"
        " FROM SYS.M_SERVICE_REPLICATION",
        "C1, C2",
    ),
    "checkers": (
        (KIND_SYSTEM,),
        2,
        "SELECT STATUS AS C1, COUNT(*) AS C2 FROM _SYS_STATISTICS.STATISTICS_SCHEDULE"
        " GROUP BY STATUS",
        "C1",
    ),
}
_ABAP = {
    "jobs": (
        3,
        "SELECT AUTHCKMAN AS C1, STATUS AS C2, COUNT(*) AS C3 FROM {schema}.TBTCO"
        " WHERE ENDDATE = TO_VARCHAR(CURRENT_DATE, 'YYYYMMDD') OR STATUS IN ('R', 'Y', 'Z')"
        " GROUP BY AUTHCKMAN, STATUS",
        "C1, C2",
    ),
    "job_failures": (
        5,
        "SELECT AUTHCKMAN AS C1, JOBNAME AS C2, JOBCOUNT AS C3, ENDDATE || ENDTIME AS C4,"
        " SDLUNAME AS C5 FROM {schema}.TBTCO WHERE STATUS = 'A'"
        " AND ENDDATE >= TO_VARCHAR(ADD_DAYS(CURRENT_DATE, -1), 'YYYYMMDD')",
        "C4 DESC",
    ),
    "shortdumps": (
        3,
        # Ein Kurzdump hat mehrere Zeilen (SEQNO); gezählt wird je Schlüssel ohne SEQNO.
        "SELECT MANDT AS C1, DATUM AS C2,"
        " COUNT(DISTINCT DATUM || UZEIT || AHOST || UNAME || TO_VARCHAR(MODNO)) AS C3"
        " FROM {schema}.SNAP_BEG"
        " WHERE DATUM >= TO_VARCHAR(ADD_DAYS(CURRENT_DATE, -1), 'YYYYMMDD')"
        " GROUP BY MANDT, DATUM",
        "C1, C2",
    ),
    "updates": (
        3,
        "SELECT VBMANDT AS C1, COUNT(*) AS C2, SUM(CASE WHEN VBDATE <"
        " TO_VARCHAR(ADD_SECONDS(CURRENT_TIMESTAMP, -3600), 'YYYYMMDDHH24MISS')"
        " THEN 1 ELSE 0 END) AS C3 FROM {schema}.VBHDR GROUP BY VBMANDT",
        "C1",
    ),
    "trfc": (
        4,
        "SELECT ARFCDEST AS C1, ARFCSTATE AS C2, COUNT(*) AS C3,"
        " MIN(ARFCDATUM || ARFCUZEIT) AS C4 FROM {schema}.ARFCSSTATE"
        " WHERE ARFCSTATE IN ('ANORETRY', 'ARETRY', 'CPICERR', 'RETRY', 'SYSFAIL', 'VBERROR')"
        " GROUP BY ARFCDEST, ARFCSTATE",
        "C1, C2",
    ),
    "qrfc": (
        6,
        "SELECT MANDT AS C1, QNAME AS C2, DEST AS C3, QSTATE AS C4, COUNT(*) AS C5,"
        " MIN(QRFCDATUM || QRFCUZEIT) AS C6 FROM {schema}.TRFCQOUT"
        " GROUP BY MANDT, QNAME, DEST, QSTATE",
        "C1, C2",
    ),
    "idocs": (
        5,
        "SELECT MANDT AS C1, DIRECT AS C2, STATUS AS C3, MESTYP AS C4, COUNT(*) AS C5"
        " FROM {schema}.EDIDC WHERE UPDDAT >= TO_VARCHAR(ADD_DAYS(CURRENT_DATE, -7), 'YYYYMMDD')"
        " GROUP BY MANDT, DIRECT, STATUS, MESTYP",
        "C1, C2, C3",
    ),
    "software": (
        3,
        'SELECT COMPONENT AS C1, "RELEASE" AS C2, EXTRELEASE AS C3 FROM {schema}.CVERS',
        "C1",
    ),
}
"""Seit Skript-Version 2: Tabellen des ABAP-Systems; laufen nur mit ``schema``."""
ABAP_QUERIES = tuple(_ABAP)
QUERIES.update(
    {
        "certificates": (
            BOTH,
            6,
            "SELECT p.PSE_NAME AS C1, c.SUBJECT_COMMON_NAME AS C2, c.ISSUER_COMMON_NAME AS C3,"
            " TO_VARCHAR(c.VALID_UNTIL, 'YYYY-MM-DD HH24:MI:SS') AS C4, c.SERIAL_NUMBER AS C5,"
            " c.FINGERPRINT AS C6 FROM SYS.PSE_CERTIFICATES p"
            " JOIN SYS.CERTIFICATES c ON c.CERTIFICATE_ID = p.CERTIFICATE_ID"
            " WHERE p.CERTIFICATE_USAGE = 'OWN'",
            "C4",
        ),
        "security": (
            BOTH,
            3,
            "SELECT 'system_deactivated' AS C1, TO_NVARCHAR(USER_DEACTIVATED) AS C2,"
            " TO_NVARCHAR('') AS C3 FROM SYS.USERS WHERE USER_NAME = 'SYSTEM'"
            " UNION ALL SELECT 'auditing', TO_NVARCHAR(VALUE), TO_NVARCHAR(LAYER_NAME)"
            " FROM SYS.M_INIFILE_CONTENTS WHERE FILE_NAME = 'global.ini'"
            " AND SECTION = 'auditing configuration' AND KEY = 'global_auditing_state'"
            " UNION ALL SELECT 'audit_policies', TO_NVARCHAR(COUNT(*)), TO_NVARCHAR('')"
            " FROM SYS.AUDIT_POLICIES WHERE IS_AUDIT_POLICY_ACTIVE = 'TRUE'"
            " UNION ALL SELECT 'pw:' || PROPERTY, TO_NVARCHAR(VALUE), TO_NVARCHAR('')"
            " FROM SYS.M_PASSWORD_POLICY",
            "C1, C3",
        ),
        "disks": (
            BOTH,
            5,
            "SELECT TO_NVARCHAR(DISK_ID) AS C1, USAGE_TYPE AS C2, PATH AS C3,"
            " TO_NVARCHAR(TOTAL_SIZE) AS C4, TO_NVARCHAR(USED_SIZE) AS C5 FROM SYS.M_DISKS"
            " WHERE USAGE_TYPE IN ('DATA', 'LOG')",
            "C2, C3",
        ),
        "backup_sizes": (
            BOTH,
            4,
            "SELECT TO_VARCHAR(c.UTC_START_TIME, 'YYYY-MM-DD HH24:MI:SS') AS C1,"
            " SECONDS_BETWEEN(c.SYS_START_TIME, c.SYS_END_TIME) AS C2,"
            " SUM(f.BACKUP_SIZE) AS C3, c.STATE_NAME AS C4 FROM SYS.M_BACKUP_CATALOG c"
            " JOIN SYS.M_BACKUP_CATALOG_FILES f ON f.BACKUP_ID = c.BACKUP_ID"
            " WHERE c.ENTRY_TYPE_NAME = 'complete data backup'"
            " AND c.UTC_START_TIME > ADD_DAYS(CURRENT_UTCTIMESTAMP, -30)"
            " GROUP BY c.BACKUP_ID, c.UTC_START_TIME, c.SYS_START_TIME, c.SYS_END_TIME,"
            " c.STATE_NAME",
            "C1 DESC",
        ),
    }
)
QUERIES.update({name: (BOTH, columns, sql, order) for name, (columns, sql, order) in _ABAP.items()})
FIRST = "identity"
"""Diese Abfrage liefert immer eine Zeile. Scheitert sie, gilt die Datenbank als nicht
erreichbar, und die übrigen Abfragen laufen nicht."""


class ConfigError(Exception):
    pass


class QueryError(Exception):
    """Text ohne Verbindungsdaten: Er geht an das Portal."""


_SCHEMA = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def statement(name: str, schema: str = "") -> str:
    """Die Abfrage so, dass jede Zeile eine Spalte ist: Marke, dann die Werte hexadezimal."""
    _kinds, columns, sql, order = QUERIES[name]
    if name in ABAP_QUERIES:
        if not _SCHEMA.fullmatch(schema):
            raise QueryError("schema fehlt oder ist kein Name")
        sql = sql.replace("{schema}", f'"{schema}"')
    parts = [
        f"IFNULL(BINTOHEX(TO_BINARY(LEFT(IFNULL(TO_NVARCHAR(C{n}), ''), {MAX_FIELD}))), '')"
        for n in range(1, columns + 1)
    ]
    line = f"'{MARK}' || " + " || '|' || ".join(parts)
    tail = f" ORDER BY {order}" if order else ""
    # Nur feste Texte aus QUERIES, nichts von außen.
    return f"SELECT {line} AS R FROM ({sql}){tail} LIMIT {MAX_ROWS}"  # noqa: S608


_ROW = re.compile(re.escape(MARK) + r"([0-9A-Fa-f|]*)")


def parse_rows(text: str, columns: int) -> list[list[str]]:
    """Zeilen aus der Ausgabe lesen, gleich in welcher Aufmachung sie steht."""
    rows = []
    for found in _ROW.finditer(text):
        fields = found.group(1).split("|")
        if len(fields) != columns:
            raise QueryError("Ausgabe nicht lesbar (Spaltenzahl)")
        try:
            rows.append([bytes.fromhex(field).decode("utf-8", "replace") for field in fields])
        except ValueError as exc:
            raise QueryError("Ausgabe nicht lesbar (kein Hex)") from exc
    return rows


_SQL_CODE = re.compile(r"\*\s*(-?\d+):")


def run_hdbsql(db: dict, name: str, portal: dict) -> list[list[str]]:
    sql = statement(name, db.get("schema", ""))
    command = [portal["hdbsql"], *portal["hdbsql_options"], "-U", db["key"], sql]
    try:
        done = subprocess.run(  # noqa: S603 - feste Befehlszeile, kein Shell
            command,
            capture_output=True,
            timeout=portal["timeout"],
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise QueryError(f"Zeitgrenze von {portal['timeout']} s überschritten") from exc
    except OSError as exc:
        raise QueryError(f"hdbsql nicht ausführbar ({type(exc).__name__})") from exc
    output = done.stdout.decode("utf-8", "replace")
    if done.returncode != 0:
        # Nur der Fehlercode: Der Text von hdbsql kann Verbindungsdaten enthalten.
        code = _SQL_CODE.search(output + done.stderr.decode("utf-8", "replace"))
        detail = f", SQL-Fehler {code.group(1)}" if code else ""
        raise QueryError(f"hdbsql Rückgabewert {done.returncode}{detail}")
    return parse_rows(output, QUERIES[name][1])


def _yes(value: str) -> bool:
    return value.strip().lower() in ("1", "yes", "ja", "true", "on")


def connect_hdbcli(db: dict):
    try:
        from hdbcli import dbapi
    except ImportError as exc:
        raise QueryError("hdbcli ist nicht installiert") from exc
    if db["key"]:
        options = {"userkey": db["key"]}
    else:
        try:
            password = Path(db["password_file"]).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise QueryError(f"Passwortdatei nicht lesbar ({type(exc).__name__})") from exc
        options = {
            "address": db["host"],
            "port": int(db["port"]),
            "user": db["user"],
            "password": password,
            "encrypt": _yes(db["encrypt"]),
            "sslValidateCertificate": _yes(db["validate_certificate"]),
        }
    try:
        return dbapi.connect(**options)
    except Exception as exc:
        raise QueryError(f"keine Verbindung ({_code(exc)})") from exc


def _code(exc: Exception) -> str:
    """Fehlercode des Treibers oder die Art des Fehlers; nie der Text."""
    code = getattr(exc, "errorcode", None)
    return f"SQL-Fehler {code}" if isinstance(code, int) else type(exc).__name__


def run_hdbcli(connection, name: str, schema: str = "") -> list[list[str]]:
    sql = statement(name, schema)
    try:
        cursor = connection.cursor()
        try:
            cursor.execute(sql)
            text = "\n".join(str(row[0]) for row in cursor.fetchall())
        finally:
            cursor.close()
    except Exception as exc:
        raise QueryError(_code(exc)) from exc
    return parse_rows(text, QUERIES[name][1])


def choose_method(db: dict, portal: dict) -> str:
    if db["method"] != METHOD_AUTO:
        return db["method"]
    if db["key"] and shutil.which(portal["hdbsql"]):
        return METHOD_HDBSQL
    return METHOD_HDBCLI


def query_database(db: dict, portal: dict) -> dict:
    """Alle Abfragen einer Datenbank; je Abfrage Zeilen oder ein Fehlertext."""
    started = time.monotonic()
    method = choose_method(db, portal)
    names = [
        name
        for name, spec in QUERIES.items()
        if db["kind"] in spec[0]
        and name not in db.get("skip", ())
        and (name not in ABAP_QUERIES or db.get("schema"))
    ]
    results: dict[str, dict] = {}
    connection = None
    try:
        if method == METHOD_HDBCLI:
            connection = connect_hdbcli(db)
        for name in names:
            try:
                if method == METHOD_HDBSQL:
                    rows = run_hdbsql(db, name, portal)
                else:
                    rows = run_hdbcli(connection, name, db.get("schema", ""))
                if name == FIRST and len(rows) != 1:
                    raise QueryError("keine Antwort auf die erste Abfrage")
                results[name] = {"rows": rows}
            except QueryError as exc:
                results[name] = {"error": str(exc)}
                if name == FIRST:
                    break
    except QueryError as exc:
        results[FIRST] = {"error": str(exc)}
    finally:
        if connection is not None:
            # Das Schließen darf den Lauf nicht stören.
            with contextlib.suppress(Exception):
                connection.close()
    return {
        "label": db["label"],
        "sid": db["sid"],
        "kind": db["kind"],
        "method": method,
        "duration_seconds": round(time.monotonic() - started, 2),
        "queries": results,
    }


_SID = re.compile(r"[A-Z][A-Z0-9]{2}")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}")


def read_config(path: Path) -> tuple[dict, list[dict]]:
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";",))
    try:
        with path.open(encoding="utf-8") as handle:
            parser.read_file(handle)
    except (OSError, configparser.Error) as exc:
        raise ConfigError(f"{path}: nicht lesbar ({type(exc).__name__})") from exc
    if not parser.has_section("portal"):
        raise ConfigError("Abschnitt [portal] fehlt")
    section = parser["portal"]
    try:
        timeout = int(section.get("timeout", "30"))
    except ValueError as exc:
        raise ConfigError("[portal] timeout: ganze Zahl erwartet") from exc
    if not 1 <= timeout <= 600:
        raise ConfigError("[portal] timeout: 1 bis 600 Sekunden")
    portal = {
        "url": section.get("url", "").strip().rstrip("/"),
        "token_file": section.get("token_file", "").strip(),
        "ca_file": section.get("ca_file", "").strip(),
        "collector": section.get("collector", "").strip() or socket.getfqdn(),
        "timeout": timeout,
        "hdbsql": section.get("hdbsql", "").strip() or "hdbsql",
        "hdbsql_options": section.get("hdbsql_options", "-j").split(),
    }
    databases = []
    for name in parser.sections():
        if not name.startswith("db:"):
            continue
        entry = parser[name]
        label = name[3:].strip()
        db = {
            "label": label,
            "sid": entry.get("sid", "").strip().upper(),
            "kind": entry.get("kind", "").strip().lower(),
            "method": entry.get("method", METHOD_AUTO).strip().lower(),
            "key": entry.get("key", "").strip(),
            "host": entry.get("host", "").strip(),
            "port": entry.get("port", "").strip(),
            "user": entry.get("user", "").strip(),
            "password_file": entry.get("password_file", "").strip(),
            "encrypt": entry.get("encrypt", "yes"),
            "validate_certificate": entry.get("validate_certificate", "yes"),
            "schema": entry.get("schema", "").strip(),
            "skip": tuple(
                part.strip().lower() for part in entry.get("skip", "").split(",") if part.strip()
            ),
        }
        where = f"[{name}]"
        if not _LABEL.fullmatch(label):
            raise ConfigError(f"{where}: Name nach „db:“ aus Buchstaben, Ziffern, . _ - (bis 64)")
        if not _SID.fullmatch(db["sid"]):
            raise ConfigError(f"{where} sid: drei Zeichen, zuerst ein Buchstabe")
        if db["kind"] not in BOTH:
            raise ConfigError(f"{where} kind: system oder tenant")
        if db["schema"] and not _SCHEMA.fullmatch(db["schema"]):
            raise ConfigError(f"{where} schema: Name aus Buchstaben, Ziffern und _")
        unknown = [name for name in db["skip"] if name not in QUERIES or name == FIRST]
        if unknown:
            raise ConfigError(f"{where} skip: unbekannt {', '.join(unknown)}")
        if db["method"] not in (METHOD_AUTO, METHOD_HDBSQL, METHOD_HDBCLI):
            raise ConfigError(f"{where} method: auto, hdbsql oder hdbcli")
        if db["method"] == METHOD_HDBSQL and not db["key"]:
            raise ConfigError(f"{where}: hdbsql braucht key (Schlüssel im hdbuserstore)")
        if not db["key"]:
            missing = [k for k in ("host", "port", "user", "password_file") if not db[k]]
            if missing:
                raise ConfigError(f"{where}: key fehlt, oder es fehlen {', '.join(missing)}")
            if not db["port"].isdigit():
                raise ConfigError(f"{where} port: Zahl erwartet")
        databases.append(db)
    if not databases:
        raise ConfigError("kein Abschnitt [db:…]")
    labels = [db["label"].lower() for db in databases]
    if len(set(labels)) != len(labels):
        raise ConfigError("zwei Abschnitte [db:…] mit demselben Namen")
    return portal, databases


def http_failure(exc: urllib.error.HTTPError) -> str:
    """„HTTP 401 (token_expired)“: Status und die Kennung ``code`` aus der
    Fehlerantwort (RFC 9457). Nur eine Kennung aus Kleinbuchstaben und _, nie ein anderer Teil
    der Antwort: Das Token steht in der Anfrage."""
    code = ""
    try:
        if exc.fp is not None:
            parsed = json.loads(exc.read(4096).decode("utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("code"), str):
                code = parsed["code"]
    except (OSError, ValueError):
        code = ""
    if re.fullmatch(r"[a-z][a-z_]{0,39}", code):
        return f"HTTP {exc.code} ({code})"
    return f"HTTP {exc.code}"


def build_report(portal: dict, databases: list[dict]) -> dict:
    return {
        "collector": portal["collector"],
        "script_version": VERSION,
        "databases": [query_database(db, portal) for db in databases],
    }


def send(report: dict, portal: dict) -> str:
    try:
        token = Path(portal["token_file"]).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"token_file nicht lesbar ({type(exc).__name__})") from exc
    context = ssl.create_default_context(cafile=portal["ca_file"] or None)
    request = urllib.request.Request(  # noqa: S310 - Adresse aus der eigenen Konfiguration
        portal["url"] + "/api/v1/sap/report",
        data=json.dumps(report).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60, context=context) as answer:  # noqa: S310
            body = json.loads(answer.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            raise RuntimeError(f"Portal antwortet mit {http_failure(exc)}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"Portal nicht erreichbar ({type(exc).__name__})") from exc
    return f"{body.get('stored', '?')} Datenbanken übernommen"


def summary(report: dict) -> list[str]:
    lines = []
    for db in report["databases"]:
        failed = [name for name, result in db["queries"].items() if "error" in result]
        state = "in Ordnung" if not failed else "Fehler bei " + ", ".join(failed)
        if FIRST in failed:
            state = "nicht erreichbar: " + db["queries"][FIRST]["error"]
        lines.append(f"{db['label']} ({db['method']}, {db['duration_seconds']} s): {state}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("hana-abfrage.ini"))
    parser.add_argument("--dry-run", action="store_true", help="Bericht ausgeben, nicht senden")
    parser.add_argument(
        "--output",
        type=Path,
        help="Bericht in diese Datei schreiben, nicht senden (für portal-uebergabe.ps1)",
    )
    args = parser.parse_args(argv)
    try:
        portal, databases = read_config(args.config)
        if not args.dry_run and args.output is None:
            if not portal["url"].startswith(("https://", "http://")):
                raise ConfigError("[portal] url fehlt")
            if not URL_ERLAUBT.match(portal["url"]):
                raise ConfigError(
                    "[portal] url muss mit https:// beginnen: Das Token geht in der Anfrage mit"
                )
            if not portal["token_file"]:
                raise ConfigError("[portal] token_file fehlt")
        report = build_report(portal, databases)
        if args.dry_run:
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 0
        for line in summary(report):
            print(line)
        if args.output is not None:
            # Erst vollständig schreiben, dann umbenennen: Wer liest, sieht nie eine halbe Datei.
            partial = args.output.with_name(args.output.name + ".neu")
            try:
                partial.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
                partial.replace(args.output)
            except OSError as exc:
                raise ConfigError(f"--output nicht schreibbar ({type(exc).__name__})") from exc
            print(f"Bericht geschrieben: {args.output}")
            return 0
        print(send(report, portal))
    except ConfigError as exc:
        print(f"Konfiguration: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
