"""SQLite-Zugriff und Schema-Migrationen."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from . import auditchain, teamscope

logger = logging.getLogger(__name__)

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Letzter in sqlite.org/cves.html genannter Fix: CVE-2026-11822, Version 3.53.2. Der WAL-Reset-
# Fehler (sqlite.org/wal.html) ist seit 3.51.3 behoben. Die Pakete bringen neuere Versionen mit.
MINIMUM_SQLITE = (3, 53, 2)


def sqlite_is_current(version_info: tuple[int, ...] = sqlite3.sqlite_version_info) -> bool:
    return version_info >= MINIMUM_SQLITE


def _load_migrations() -> tuple[str, ...]:
    """Je Schema-Version eine Datei ``migrations/NNNN.sql``; NNNN ist die Version danach.

    Seit 2026-12-06 als Dateien, vorher als Tupel in dieser Datei. Die Zeilen mit ``-- `` am
    Anfang einer Datei erklären die Migration und werden nicht ausgeführt. Danach trennt
    _split_statements die Anweisungen; nach ``sqlite3.complete_statement``, ein
    ``;`` in einem Literal, Kommentar oder Trigger-Rumpf zerreißt keine Anweisung mehr. Eine Lücke
    in der Nummerierung bricht den Start ab.

    Eine ausgelieferte Migration wird nie mehr geändert: ``tests/kern/test_migrationsdateien.py``
    hält ihre SHA-256-Summen fest.

    Umbau-Migrationen, die eine Tabelle mit ``DROP TABLE`` löschen und neu anlegen, laufen sonst
    bei eingeschalteten Fremdschlüsseln: DROP TABLE löscht dann über ON DELETE CASCADE die
    Kindzeilen (an ``firewall_rules`` hängt seit 0105 ``firewall_rule_checks``). Solche Umbauten
    gehören deshalb nur in eine Migration aus ``_WITHOUT_FOREIGN_KEYS``; _run_migrations prüft
    danach mit ``PRAGMA foreign_key_check``. Die älteren Umbauten 0005 und 0015 sichern die
    Kindzeilen stattdessen von Hand, 0027 und 0085 bauen Tabellen ohne Kindtabellen um; diese
    Muster nicht fortsetzen.
    """
    folder = resources.files("infraportal.migrations")
    names = sorted(item.name for item in folder.iterdir() if item.name.endswith(".sql"))
    expected = [f"{number:04d}.sql" for number in range(1, len(names) + 1)]
    if names != expected:
        raise RuntimeError(f"Migrationen nicht lückenlos nummeriert: {names}")
    scripts: list[str] = []
    for name in names:
        lines = folder.joinpath(name).read_text(encoding="utf-8").splitlines(keepends=True)
        start = 0
        while start < len(lines) and lines[start].startswith("-- "):
            start += 1
        scripts.append("".join(lines[start:]))
    return tuple(scripts)


_MIGRATIONS: tuple[str, ...] = _load_migrations()

# Seit 3.65.0: Tabellen, auf deren Einträge ein Verweis „#präfix/nummer“ zeigen kann
# (tasklinks.TARGETS). Ohne AUTOINCREMENT vergibt SQLite die Nummer des zuletzt angelegten
# Eintrags nach dessen Löschen neu, und ein alter Verweis zeigte still auf den neuen Eintrag.
LINKED_TABLES = (
    "systems",
    "certificates",
    "licenses",
    "license_pools",
    "credentials",
    "servers",
    "firewall_rules",
    "software_products",
    "tasks",
    "docs",
    "git_repos",
    "git_merge_requests",
    "sap_systems",
    "vuln_hosts",
)
_ID_COLUMN = re.compile(r"\bid(\s+)INTEGER(\s+)PRIMARY(\s+)KEY\b", re.IGNORECASE)
_TABLE_HEAD = re.compile(r"^(\s*CREATE\s+TABLE\s+)(\"?)(\w+)\2", re.IGNORECASE)


def _with_autoincrement(connection: sqlite3.Connection, tables: tuple[str, ...]) -> None:
    """Baut die Tabellen mit ``id INTEGER PRIMARY KEY AUTOINCREMENT`` neu auf.

    Verfahren nach sqlite.org/lang_altertable.html, Abschnitt 8 (neu anlegen, umkopieren, alte
    löschen, umbenennen, Indizes neu anlegen). Die Definition kommt aus sqlite_master, damit alle
    seit der ersten Migration ergänzten Spalten und Bedingungen gleich bleiben. Der Kurzweg über
    ``writable_schema`` ist dort für AUTOINCREMENT nicht vorgesehen. Die Fremdschlüssel sind dabei
    aus (_WITHOUT_FOREIGN_KEYS); sonst löschte DROP TABLE über ON DELETE CASCADE die Kindzeilen.
    """
    for table in tables:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Tabelle {table} fehlt")
        sql: str = row[0]
        if "AUTOINCREMENT" in sql.upper():
            continue
        sql, found = _ID_COLUMN.subn(r"id\1INTEGER\2PRIMARY\3KEY AUTOINCREMENT", sql, count=1)
        if found != 1:
            raise RuntimeError(f"Tabelle {table}: Spalte id nicht umbaubar")
        _rebuild(connection, table, sql, f"{table}_autoincrement")


def _rebuild(connection: sqlite3.Connection, table: str, sql: str, staging: str) -> None:
    """Legt ``table`` mit der Definition ``sql`` neu an und übernimmt Zeilen und Indizes.

    Die Spalten bleiben dieselben; ``sql`` trägt noch den alten Tabellennamen. Läuft nur in einer
    Migration aus ``_WITHOUT_FOREIGN_KEYS``. Hat die Tabelle AUTOINCREMENT, bleibt ihr Zähler in
    sqlite_sequence stehen: Sonst begänne er nach dem Umkopieren bei der größten vorhandenen
    Nummer, und eine vorher gelöschte Nummer würde neu vergeben (Migration 95 verhindert das).
    """
    sql, named = _TABLE_HEAD.subn(rf"\g<1>{staging}", sql, count=1)
    if named != 1:
        raise RuntimeError(f"Tabelle {table}: Definition nicht umbaubar")
    indexes = [
        index[0]
        for index in connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ?"
            " AND sql IS NOT NULL",
            (table,),
        )
    ]
    columns = ", ".join(
        f'"{column[1]}"' for column in connection.execute(f'PRAGMA table_info("{table}")')
    )
    counted = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone()
    sequence = (
        connection.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
        if counted
        else None
    )
    connection.execute(sql)
    # Namen aus Konstanten dieses Moduls und PRAGMA table_info, keine Eingabe.
    copy = f'INSERT INTO "{staging}" ({columns}) SELECT {columns} FROM "{table}"'  # noqa: S608
    connection.execute(copy)
    connection.execute(f'DROP TABLE "{table}"')
    connection.execute(f'ALTER TABLE "{staging}" RENAME TO "{table}"')
    if sequence is not None:
        # Ohne kopierte Zeile hat die neue Tabelle noch keinen Zähler.
        connection.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
        connection.execute(
            "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, sequence[0])
        )
    for index in indexes:
        connection.execute(index)


# Seit 3.72.0 (Migration 111): weitere Takte der Wiederholung (tasks/recurrence.py). Die
# Bedingung steht so in den Migrationen 72 (tasks) und 89 (task_templates).
_RECURRENCE_TABLES = ("tasks", "task_templates")
_RECURRENCE_CHECK_OLD = "CHECK (recurrence IN ('', 'taeglich', 'woechentlich', 'monatlich'))"
_RECURRENCE_CHECK_NEW = (
    "CHECK (recurrence IN ('', 'taeglich', 'werktags', 'woechentlich', 'zweiwoechentlich',"
    " 'monatlich', 'jaehrlich'))"
)
# Dazu vierteljährlich, halbjährlich und zwei Takte, die ihre Regel im Wert tragen
# (wochentag:2:1, patchday:3). Der Doppelpunkt gehört zum Muster.
_RECURRENCE_CHECK_RULES = (
    "CHECK (recurrence IN ('', 'taeglich', 'werktags', 'woechentlich', 'zweiwoechentlich',"
    " 'monatlich', 'vierteljaehrlich', 'halbjaehrlich', 'jaehrlich')"
    " OR recurrence GLOB 'wochentag:[1-5]:[0-6]' OR recurrence GLOB 'patchday:[0-9]'"
    " OR recurrence GLOB 'patchday:1[0-9]' OR recurrence GLOB 'patchday:2[0-7]')"
)


def _widen_recurrence(connection: sqlite3.Connection) -> None:
    """Migration 111: werktags, alle zwei Wochen und jährlich."""
    _replace_recurrence_check(connection, _RECURRENCE_CHECK_OLD, _RECURRENCE_CHECK_NEW)


def _add_recurrence_rules(connection: sqlite3.Connection) -> None:
    """Weitere Takte: vierteljährlich, halbjährlich, Wochentag im Monat und Patchday. Trägt eine
    Tabelle noch die Bedingung von vor Migration 111, kommt deren Schritt zuerst."""
    _widen_recurrence(connection)
    _replace_recurrence_check(connection, _RECURRENCE_CHECK_NEW, _RECURRENCE_CHECK_RULES)


def _replace_recurrence_check(connection: sqlite3.Connection, old: str, new: str) -> None:
    """Erlaubt in ``tasks.recurrence`` und ``task_templates.recurrence`` weitere Takte.

    SQLite kann eine CHECK-Bedingung nicht ändern; die Tabellen werden wie in Migration 95 neu
    aufgebaut (sqlite.org/lang_altertable.html, Abschnitt 8), mit der Definition aus
    sqlite_master, in der nur diese eine Bedingung ersetzt ist. Eine Tabelle, die die neue
    oder eine spätere Bedingung schon trägt, bleibt (wie in _with_autoincrement). Steht die alte
    dort nicht genau einmal, bricht die Migration ab, statt eine unbekannte Tabelle umzubauen.
    """
    for table in _RECURRENCE_TABLES:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Tabelle {table} fehlt")
        sql: str = row[0]
        if new in sql or _RECURRENCE_CHECK_RULES in sql:
            continue
        if sql.count(old) != 1:
            raise RuntimeError(f"Tabelle {table}: Bedingung der Wiederholung nicht gefunden")
        sql = sql.replace(old, new)
        _rebuild(connection, table, sql, f"{table}_umbau")


# Python-Schritte nach dem SQL einer Migration (Nummer = Version danach).
_STEPS: dict[int, Callable[[sqlite3.Connection], None]] = {
    95: lambda connection: _with_autoincrement(connection, LINKED_TABLES),
    # Seit 3.67.0: Hash-Kette des Änderungsprotokolls, Bestand versiegeln und Trigger.
    100: auditchain.migration_step,
    # Seit 3.72.0: Takte „werktags“, „alle zwei Wochen“ und „jährlich“.
    111: _widen_recurrence,
    # Weitere Takte der Aufgaben; baut wie 111 tasks und task_templates um.
    148: _add_recurrence_rules,
}
# Migrationen, die Elterntabellen neu aufbauen: ohne Fremdschlüssel, danach foreign_key_check.
_WITHOUT_FOREIGN_KEYS = frozenset({95, 111, 121, 128, 133, 143, 144, 148})


def inserted_id(cursor: sqlite3.Cursor) -> int:
    """ID der eben eingefügten Zeile; nach einem INSERT setzt SQLite sie immer."""
    if cursor.lastrowid is None:
        raise sqlite3.InterfaceError("Keine ID nach dem Einfügen")
    return cursor.lastrowid


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def to_db_timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("Zeitstempel muss zeitzonenbehaftet sein")
    return value.astimezone(UTC).strftime(_TIMESTAMP_FORMAT)


def from_db_timestamp(value: str) -> datetime:
    # Seit 2.5.1 ohne strptime: fromisoformat ist um ein Vielfaches schneller und liest
    # genau das gespeicherte Format (2026-11-16T06:00:00Z). Alles andere geht wie bisher
    # über strptime und scheitert dort mit derselben Meldung.
    if len(value) == 20 and value[10] == "T" and value[19] == "Z":
        return datetime.fromisoformat(value)
    return datetime.strptime(value, _TIMESTAMP_FORMAT).replace(tzinfo=UTC)


class Database:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._before_commit: list[Callable[[sqlite3.Connection], None]] = []

    def before_commit(self, hook: Callable[[sqlite3.Connection], None]) -> None:
        """Seit 3.71.0: ``hook(conn)`` läuft in jeder Schreibtransaktion dieser
        Instanz direkt vor dem COMMIT. Scheitert er, rollt die ganze Transaktion zurück."""
        if hook not in self._before_commit:
            self._before_commit.append(hook)

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self, *, scoped: str = "") -> sqlite3.Connection:
        """Neue Verbindung. ``scoped`` = read/write: mit der Sachgebiets-Einschränkung der
        laufenden Anfrage (teamscope.py, seit 3.45.0), leer = ohne (Migration)."""
        connection = sqlite3.connect(self._path, timeout=10.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        # Ausdrücklich gesetzt: FULL ist der Standard der Pakete, aber
        # ein anders übersetztes SQLite darf hier nicht still weniger sicher schreiben.
        connection.execute("PRAGMA synchronous = FULL")
        if scoped:
            try:
                teamscope.prepare(connection, write=scoped == "write")
            except BaseException:
                connection.close()
                raise
        return connection

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect(scoped="read")
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Schreibtransaktion; BEGIN IMMEDIATE verhindert Lost Updates zwischen Prozessen."""
        connection = self._connect(scoped="write")
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                for hook in self._before_commit:
                    hook(connection)
            except sqlite3.IntegrityError as exc:
                _rollback(connection)
                if teamscope.DENIED in str(exc):
                    raise teamscope.TeamDenied() from None
                raise
            except BaseException:
                _rollback(connection)
                raise
            connection.execute("COMMIT")
        finally:
            connection.close()

    @contextmanager
    def read_snapshot(self) -> Iterator[sqlite3.Connection]:
        """Lesetransaktion: mehrere Abfragen sehen denselben Datenstand."""
        connection = self._connect(scoped="read")
        try:
            connection.execute("BEGIN")
            try:
                yield connection
            finally:
                _rollback(connection)
        finally:
            connection.close()

    def schema_version(self) -> int:
        with self.connect() as connection:
            return connection.execute("PRAGMA user_version").fetchone()[0]

    def migrate(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Ohne Sachgebiets-Einschränkung: Die Migration braucht die echten Tabellen.
        with closing(self._connect()) as connection:
            mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                # Seit 2026-12-17: WAL braucht gemeinsamen Speicher und geht etwa auf einer
                # Netzfreigabe nicht; SQLite behält dann still den bisherigen Modus.
                logger.warning(
                    "Journal-Modus WAL nicht aktiv, SQLite meldet %r: Liegt %s auf einer "
                    "Netzfreigabe? WAL braucht ein lokales Dateisystem.",
                    mode,
                    self._path,
                )
            try:
                _run_migrations(connection)
            finally:
                connection.execute("PRAGMA foreign_keys = ON")
            _seal_audit(connection)


def _rollback(connection: sqlite3.Connection) -> None:
    """ROLLBACK nur bei offener Transaktion.

    Nach SQLITE_FULL, SQLITE_IOERR oder SQLITE_NOMEM rollt SQLite die Transaktion schon selbst
    zurück; ein weiteres ROLLBACK schlüge dann mit „no transaction is active“ fehl und verdeckte
    den eigentlichen Fehler.
    """
    if connection.in_transaction:
        connection.execute("ROLLBACK")


def _run_migrations(connection: sqlite3.Connection) -> None:
    keys_off = False
    while True:
        # Version erst innerhalb der Schreibsperre lesen, damit parallel startende Prozesse
        # dieselbe Migration nicht doppelt ausführen.
        connection.execute("BEGIN IMMEDIATE")
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > len(_MIGRATIONS):
                raise RuntimeError(
                    f"Datenbankschema v{version} ist neuer als diese Anwendung "
                    f"(v{len(_MIGRATIONS)})"
                )
            if version == len(_MIGRATIONS):
                connection.execute("ROLLBACK")
                return
            number = version + 1
            # PRAGMA foreign_keys wirkt innerhalb einer Transaktion nicht: erst zurück, dann
            # umschalten und dieselbe Version erneut unter der Sperre lesen.
            if (number in _WITHOUT_FOREIGN_KEYS) != keys_off:
                connection.execute("ROLLBACK")
                keys_off = not keys_off
                connection.execute(f"PRAGMA foreign_keys = {'OFF' if keys_off else 'ON'}")
                continue
            # Alte Verstöße (etwa aus Übernahmen) blockieren den Start nicht, nur neue.
            known = (
                set(map(tuple, connection.execute("PRAGMA foreign_key_check")))
                if keys_off
                else set()
            )
            for statement in _split_statements(_MIGRATIONS[version]):
                connection.execute(statement)
            step = _STEPS.get(number)
            if step is not None:
                step(connection)
            if keys_off:
                broken = [
                    row
                    for row in map(tuple, connection.execute("PRAGMA foreign_key_check"))
                    if row not in known
                ]
                if broken:
                    raise RuntimeError(
                        f"Migration {number}: {len(broken)} Fremdschlüssel verletzt, "
                        f"zuerst in Tabelle {broken[0][0]}"
                    )
            connection.execute(f"PRAGMA user_version = {number}")
        except BaseException:
            _rollback(connection)
            raise
        connection.execute("COMMIT")


def _seal_audit(connection: sqlite3.Connection) -> None:
    """Bei jedem Start: Einträge ohne Hash (etwa aus einer Migration in SQL) an die Kette hängen
    (seit 3.67.0). Ohne Tabelle ``audit_chain`` (ältere Teilstände in Tests) nichts."""
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_chain'"
    ).fetchone():
        connection.execute("BEGIN IMMEDIATE")
        try:
            auditchain.seal(connection)
        except BaseException:
            _rollback(connection)
            raise
        connection.execute("COMMIT")


def latest_schema_version() -> int:
    return len(_MIGRATIONS)


MIN_UPDATE_SCHEMA = 136
"""Ältester Stand, von dem ein Update direkt geht: Schema 136 der Versionen 4.12.0 bis 4.14.1."""


class UpdateBaseError(ValueError):
    """Die Datenbank stammt aus einer Version, von der ein direktes Update nicht mehr geht."""


def check_update_base(path: Path) -> None:
    """Lehnt eine zu alte Datenbank ab, bevor etwas an ihr geschieht.

    Das Schema ließe sich weiter anheben. Die Übernahmen aus früheren Versionen, die außerhalb der
    Migrationen liefen, gibt es aber nicht mehr: Einstellungen gingen dabei still verloren.
    """
    if not path.exists():
        return
    with closing(sqlite3.connect(path)) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
    if 0 < version < MIN_UPDATE_SCHEMA:
        raise UpdateBaseError(
            f"Die Datenbank ist für ein direktes Update zu alt (Schema {version}, nötig ist "
            f"mindestens {MIN_UPDATE_SCHEMA}). Bitte zuerst auf Version 5.0.0 aktualisieren und "
            "das Portal einmal starten, danach auf diese Version. Die Datenbank ist unverändert."
        )


def _split_statements(script: str) -> list[str]:
    """Teilt ein Skript in einzelne Anweisungen (je mit ``;`` am Ende).

    Seit 2026-12-17 an dem ``;``, mit dem ``sqlite3.complete_statement`` die Anweisung für
    vollständig hält: Ein Semikolon in einem Literal, Kommentar oder Trigger-Rumpf (BEGIN … END)
    trennt nicht mehr. Ein Rest ohne abschließendes ``;`` bleibt eine eigene Anweisung.
    """
    statements: list[str] = []
    start = 0
    end = script.find(";")
    while end != -1:
        candidate = script[start : end + 1]
        if sqlite3.complete_statement(candidate):
            if candidate[:-1].strip():
                statements.append(candidate.strip())
            start = end + 1
        end = script.find(";", end + 1)
    rest = script[start:].strip()
    if rest:
        statements.append(rest)
    return statements
