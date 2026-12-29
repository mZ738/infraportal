"""Speicher der Anwendung „Schwachstellen“ (seit 3.5.0).

Gezählt wird überall je Fund: eine Schwachstelle auf drei Servern zählt drei.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp, utc_now
from ..hostnames import short_name
from .client import RawFinding
from .config import SEVERITY_CRITICAL, VulnerabilitySettings
from .rules import due_at, is_automatic

STATE_OPEN = "open"
STATE_FIXED = "fixed"
MATCH_FQDN, MATCH_SHORT, MATCH_IP, MATCH_AMBIGUOUS, MATCH_NONE = (
    "fqdn",
    "short",
    "ip",
    "ambiguous",
    "",
)
MATCH_TITLES = {
    MATCH_FQDN: "Name",
    MATCH_SHORT: "Kurzname",
    MATCH_IP: "IP-Adresse",
    MATCH_AMBIGUOUS: "mehrdeutig",
    MATCH_NONE: "nicht im Portal",
}
MAX_LIST = 5000
"""So viele Funde zeigt eine Liste höchstens; die Seite sagt, wenn es mehr gibt."""


@dataclass
class SystemIndex:
    """Namen und Adressen der Systeme des Portals, zum Zuordnen eines Rechners."""

    by_name: dict[str, int] = field(default_factory=dict)
    by_short: dict[str, set[int]] = field(default_factory=dict)
    by_ip: dict[str, set[int]] = field(default_factory=dict)

    def match(self, dns_name: str, netbios_name: str, ip: str) -> tuple[int | None, str]:
        """(System, Art des Treffers): FQDN, dann eindeutiger Kurzname, dann eindeutige Adresse.

        Mehrere Systeme mit demselben Kurznamen oder derselben Adresse werden nicht geraten.
        """
        if dns_name and dns_name.casefold() in self.by_name:
            return self.by_name[dns_name.casefold()], MATCH_FQDN
        ambiguous = False
        for name in (dns_name, netbios_name):
            if not name:
                continue
            found = self.by_short.get(short_name(name), set())
            if len(found) == 1:
                return next(iter(found)), MATCH_SHORT
            ambiguous = ambiguous or len(found) > 1
        found = self.by_ip.get(ip, set()) if ip else set()
        if len(found) == 1:
            return next(iter(found)), MATCH_IP
        ambiguous = ambiguous or len(found) > 1
        return None, MATCH_AMBIGUOUS if ambiguous else MATCH_NONE


@dataclass(frozen=True)
class Finding:
    id: int
    state: str
    severity: int
    plugin_id: int
    plugin_name: str
    family: str
    automatic: bool
    exploit: bool
    cve: str
    cvss: float | None
    vpr: float | None
    host_id: int
    host: str
    system_id: int | None
    external: bool
    products: str
    environment: str
    port: int
    protocol: str
    first_seen: datetime | None
    last_seen: datetime | None
    fixed_at: datetime | None
    due: datetime | None
    output: str = ""
    output_cut: bool = False
    synopsis: str = ""
    solution: str = ""

    def overdue(self, now: datetime) -> bool:
        return self.state == STATE_OPEN and self.due is not None and self.due < now


@dataclass(frozen=True)
class HostRow:
    id: int
    name: str
    ip: str
    os: str
    system_id: int | None
    match: str
    counts: dict[int, int]
    """Offene Funde je Schweregrad."""

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def match_title(self) -> str:
        return MATCH_TITLES.get(self.match, self.match)


@dataclass(frozen=True)
class PluginRow:
    plugin_id: int
    name: str
    family: str
    severity: int
    automatic: bool
    exploit: bool
    cve: str
    cvss: float | None
    vpr: float | None
    hosts: int
    """Offene Funde, also betroffene Rechner (und Ports)."""
    synopsis: str = ""
    solution: str = ""


@dataclass(frozen=True)
class Run:
    started_at: datetime
    finished_at: datetime
    ok: bool
    open_rows: int
    fixed_rows: int
    message: str


@dataclass(frozen=True)
class NewCritical:
    """Ein offener kritischer Fund, den der Stand vor dem Abruf nicht als kritisch führte."""

    host_id: int
    host: str
    plugin_id: int
    plugin_name: str
    port: int
    protocol: str
    automatic: bool
    team: str
    """Sachgebiet des zugeordneten Servers; leer ohne Zuordnung oder ohne Sachgebiet."""


@dataclass(frozen=True)
class Stored:
    """Was ein Abruf gespeichert hat."""

    open_rows: int
    fixed_rows: int
    new_critical: tuple[NewCritical, ...] = ()
    """Seit 3.72.0, für den Alarm „neuer kritischer Fund“; leer beim allerersten Abruf."""


def _stamp(value: datetime | None) -> str | None:
    return to_db_timestamp(value) if value else None


def _time(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


def _host_key(row: RawFinding) -> str:
    """Wiedererkennung eines Rechners über die Abrufe: UUID, sonst Name, sonst Adresse."""
    return row.host_uuid or row.dns_name or row.netbios_name or row.ip


def _host_name(row: RawFinding) -> str:
    return row.dns_name or row.netbios_name or row.ip or "unbekannt"


_FINDING_SQL = """
    SELECT f.id, f.state, f.severity, f.port, f.protocol, f.first_seen, f.last_seen, f.fixed_at,
           f.output, f.output_cut,
           p.plugin_id, p.name AS plugin_name, p.family, p.automatic, p.exploit, p.cve, p.cvss,
           p.cvss3, p.vpr, p.synopsis, p.solution,
           h.id AS host_id, h.name AS host, h.system_id,
           COALESCE(s.external, 0) AS external,
           COALESCE(v.products, '') AS products, COALESCE(v.environment, '') AS environment
      FROM vuln_findings f
      JOIN vuln_plugins p ON p.plugin_id = f.plugin_id
      JOIN vuln_hosts h ON h.id = f.host_id
      LEFT JOIN systems s ON s.id = h.system_id
      LEFT JOIN servers v ON v.system_id = h.system_id
"""


class VulnerabilityRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    # -- Zuordnung --

    def system_index(self) -> SystemIndex:
        index = SystemIndex()
        with self._db.connect() as conn:
            for row in conn.execute("SELECT id, name FROM systems"):
                index.by_name[row["name"].casefold()] = row["id"]
                index.by_short.setdefault(short_name(row["name"]), set()).add(row["id"])
            for sql in (
                "SELECT system_id, ip_address FROM system_addresses",
                "SELECT s.system_id, a.ip_address FROM server_addresses a"
                " JOIN servers s ON s.id = a.server_id WHERE s.system_id IS NOT NULL",
            ):
                for row in conn.execute(sql):
                    if row["ip_address"]:
                        index.by_ip.setdefault(row["ip_address"], set()).add(row["system_id"])
        return index

    # -- Schreiben --

    def store(
        self,
        open_rows: Iterable[RawFinding],
        fixed_rows: Iterable[RawFinding],
        settings: VulnerabilitySettings,
        *,
        now: datetime | None = None,
    ) -> Stored:
        """Ersetzt den Stand der offenen Funde, führt die behobenen fort.

        Alles in einer Transaktion: Scheitert der Abruf mittendrin, bleibt der alte Stand.
        Deshalb ist der Stand vor dem Abruf immer der des letzten gelungenen Abrufs; daran
        misst sich „neu“, auch für den Alarm „neuer kritischer Fund“ (seit 3.72.0).
        """
        moment = now or utc_now()
        index = self.system_index()
        counts = [0, 0]
        with self._db.transaction() as conn:
            # Stand vor dem Abruf, für „neu“ und „geschlossen“ (seit 3.7.0). Der allererste
            # Abruf ist der Ausgangsstand: Sonst gälte an dem Tag jeder Fund als neu.
            # Akzeptierte bleiben im Vergleich, zählen aber weder als neu noch als geschlossen.
            before: dict[tuple[str, int, int, str], tuple[int, bool]] = {
                (row["key"], row["plugin_id"], row["port"], row["protocol"]): (
                    row["severity"],
                    bool(row["accepted"]),
                )
                for row in conn.execute(
                    "SELECT h.key, f.plugin_id, f.port, f.protocol, f.severity, f.accepted"
                    " FROM vuln_findings f JOIN vuln_hosts h ON h.id = f.host_id"
                    " WHERE f.state = ?",
                    (STATE_OPEN,),
                )
            }
            first = not before and not any(
                conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()  # noqa: S608
                for table in ("vuln_findings", "vuln_changes")
            )
            after: dict[tuple[str, int, int, str], tuple[int, bool]] = {}
            conn.execute("DELETE FROM vuln_findings WHERE state = ?", (STATE_OPEN,))
            hosts: dict[str, int] = {
                row["key"]: row["id"] for row in conn.execute("SELECT id, key FROM vuln_hosts")
            }
            seen_plugins: set[int] = set()
            for position, rows in enumerate((open_rows, fixed_rows)):
                state = STATE_OPEN if position == 0 else STATE_FIXED
                for row in rows:
                    host_id = self._host(conn, hosts, index, row)
                    if row.plugin_id not in seen_plugins:
                        self._plugin(conn, row, settings)
                        seen_plugins.add(row.plugin_id)
                    cut = len(row.output) > settings.plugin_text_max
                    conn.execute(
                        "INSERT INTO vuln_findings (host_id, plugin_id, port, protocol, severity,"
                        " first_seen, last_seen, state, fixed_at, accepted, recast, output,"
                        " output_cut) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                        " ON CONFLICT (host_id, plugin_id, port, protocol, state) DO UPDATE SET"
                        " severity = excluded.severity, first_seen = excluded.first_seen,"
                        " last_seen = excluded.last_seen, fixed_at = excluded.fixed_at,"
                        " accepted = excluded.accepted, recast = excluded.recast,"
                        " output = excluded.output, output_cut = excluded.output_cut",
                        (
                            host_id,
                            row.plugin_id,
                            row.port,
                            row.protocol,
                            row.severity,
                            _stamp(row.first_seen),
                            _stamp(row.last_seen),
                            state,
                            # Annahme: Bei behobenen Funden ist die letzte Sichtung der Zeitpunkt,
                            # zu dem der Fund zuletzt bestand.
                            _stamp(row.last_seen) if state == STATE_FIXED else None,
                            int(row.accepted),
                            int(row.recast),
                            row.output[: settings.plugin_text_max],
                            int(cut),
                        ),
                    )
                    counts[position] += 1
                    if state == STATE_OPEN:
                        after[(_host_key(row), row.plugin_id, row.port, row.protocol)] = (
                            row.severity,
                            row.accepted,
                        )
            cutoff = to_db_timestamp(moment - timedelta(days=settings.keep_fixed_days))
            conn.execute(
                "DELETE FROM vuln_findings WHERE state = ? AND fixed_at IS NOT NULL"
                " AND fixed_at < ?",
                (STATE_FIXED, cutoff),
            )
            conn.execute(
                "DELETE FROM vuln_hosts WHERE id NOT IN (SELECT host_id FROM vuln_findings)"
            )
            conn.execute(
                "DELETE FROM vuln_plugins WHERE plugin_id NOT IN"
                " (SELECT plugin_id FROM vuln_findings)"
            )
            day = moment.date().isoformat()
            conn.execute("DELETE FROM vuln_daily WHERE day = ?", (day,))
            conn.execute(
                "INSERT INTO vuln_daily (day, severity, automatic, open_count)"
                " SELECT ?, f.severity, p.automatic, COUNT(*) FROM vuln_findings f"
                " JOIN vuln_plugins p ON p.plugin_id = f.plugin_id"
                " WHERE f.state = ? AND f.accepted = 0 GROUP BY f.severity, p.automatic",
                (day, STATE_OPEN),
            )
            changed = {level: [0, 0] for level in (1, 2, 3, 4)}
            if not first:
                for key, (level, accepted) in after.items():
                    if key not in before and not accepted:
                        changed.setdefault(level, [0, 0])[0] += 1
                for key, (level, accepted) in before.items():
                    if key not in after and not accepted:
                        changed.setdefault(level, [0, 0])[1] += 1
            # Mehrere Abrufe an einem Tag zählen zusammen; die Nullen halten fest, dass es an
            # dem Tag einen Abruf gab.
            for level, (new, closed) in changed.items():
                conn.execute(
                    "INSERT INTO vuln_changes (day, severity, new_count, closed_count)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (day, severity) DO UPDATE SET"
                    " new_count = new_count + excluded.new_count,"
                    " closed_count = closed_count + excluded.closed_count",
                    (day, level, new, closed),
                )
            conn.execute(
                "DELETE FROM vuln_changes WHERE day < ?",
                ((moment - timedelta(days=400)).date().isoformat(),),
            )
            # Seit 3.72.0: kritisch und im Stand davor nicht kritisch (neu, wieder da oder
            # hochgestuft). Der allererste Abruf ist auch hier nur der Ausgangsstand.
            fresh = (
                set()
                if first
                else {
                    key
                    for key, (level, accepted) in after.items()
                    if level == SEVERITY_CRITICAL
                    and not accepted
                    and before.get(key, (0, False))[0] != SEVERITY_CRITICAL
                }
            )
            new_critical = self._new_critical(conn, fresh) if fresh else ()
        return Stored(counts[0], counts[1], new_critical)

    @staticmethod
    def _new_critical(
        conn: sqlite3.Connection, fresh: set[tuple[str, int, int, str]]
    ) -> tuple[NewCritical, ...]:
        """Die neuen kritischen Funde mit Rechner, Schwachstelle und Sachgebiet des Servers."""
        rows = conn.execute(
            "SELECT h.key, h.id AS host_id, h.name AS host, f.plugin_id, f.port, f.protocol,"
            " p.name AS plugin_name, p.automatic, COALESCE(v.team, '') AS team"
            " FROM vuln_findings f"
            " JOIN vuln_hosts h ON h.id = f.host_id"
            " JOIN vuln_plugins p ON p.plugin_id = f.plugin_id"
            " LEFT JOIN servers v ON v.system_id = h.system_id"
            " WHERE f.state = ? AND f.severity = ?"
            " ORDER BY h.name COLLATE NOCASE, p.name COLLATE NOCASE, f.port",
            (STATE_OPEN, SEVERITY_CRITICAL),
        ).fetchall()
        return tuple(
            NewCritical(
                host_id=row["host_id"],
                host=row["host"],
                plugin_id=row["plugin_id"],
                plugin_name=row["plugin_name"],
                port=row["port"],
                protocol=row["protocol"],
                automatic=bool(row["automatic"]),
                team=row["team"],
            )
            for row in rows
            if (row["key"], row["plugin_id"], row["port"], row["protocol"]) in fresh
        )

    @staticmethod
    def _host(
        conn: sqlite3.Connection, hosts: dict[str, int], index: SystemIndex, row: RawFinding
    ) -> int:
        key = _host_key(row)
        system_id, match = index.match(row.dns_name, row.netbios_name, row.ip)
        values = (
            _host_name(row),
            row.dns_name,
            row.netbios_name,
            row.ip,
            row.os,
            row.repository,
            system_id,
            match,
        )
        if key in hosts:
            # Einmal je Abruf genügt nicht zu unterscheiden; die Angaben sind je Zeile gleich.
            conn.execute(
                "UPDATE vuln_hosts SET name = ?, dns_name = ?, netbios_name = ?, ip = ?, os = ?,"
                " repository = ?, system_id = ?, match = ? WHERE id = ?",
                (*values, hosts[key]),
            )
            return hosts[key]
        hosts[key] = inserted_id(
            conn.execute(
                "INSERT INTO vuln_hosts (key, name, dns_name, netbios_name, ip, os, repository,"
                " system_id, match) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (key, *values),
            )
        )
        return hosts[key]

    @staticmethod
    def _plugin(conn: sqlite3.Connection, row: RawFinding, settings: VulnerabilitySettings) -> None:
        conn.execute(
            "INSERT INTO vuln_plugins (plugin_id, name, family, severity, cve, cvss, cvss3, vpr,"
            " exploit, synopsis, solution, automatic) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (plugin_id) DO UPDATE SET name = excluded.name,"
            " family = excluded.family, severity = excluded.severity, cve = excluded.cve,"
            " cvss = excluded.cvss, cvss3 = excluded.cvss3, vpr = excluded.vpr,"
            " exploit = excluded.exploit, synopsis = excluded.synopsis,"
            " solution = excluded.solution, automatic = excluded.automatic",
            (
                row.plugin_id,
                row.plugin_name,
                row.family,
                row.severity,
                row.cve,
                row.cvss,
                row.cvss3,
                row.vpr,
                int(row.exploit),
                row.synopsis,
                row.solution,
                int(is_automatic(settings.auto_patterns, row.plugin_name, row.family)),
            ),
        )

    def reclassify(self, patterns: Sequence[str]) -> int:
        """Wendet eine geänderte Regelliste auf die gespeicherten Schwachstellen an."""
        changed = 0
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT plugin_id, name, family, automatic FROM vuln_plugins"
            ).fetchall()
            for row in rows:
                wanted = int(is_automatic(patterns, row["name"], row["family"]))
                if wanted != row["automatic"]:
                    conn.execute(
                        "UPDATE vuln_plugins SET automatic = ? WHERE plugin_id = ?",
                        (wanted, row["plugin_id"]),
                    )
                    changed += 1
        return changed

    def record_run(
        self,
        started_at: datetime,
        *,
        ok: bool,
        open_rows: int = 0,
        fixed_rows: int = 0,
        message: str = "",
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO vuln_runs (started_at, finished_at, ok, open_rows, fixed_rows,"
                " message) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    to_db_timestamp(started_at),
                    to_db_timestamp(utc_now()),
                    int(ok),
                    open_rows,
                    fixed_rows,
                    message[:300],
                ),
            )
            conn.execute(
                "DELETE FROM vuln_runs WHERE id NOT IN"
                " (SELECT id FROM vuln_runs ORDER BY id DESC LIMIT 100)"
            )

    # -- Lesen --

    def findings(
        self,
        settings: VulnerabilitySettings,
        *,
        state: str | None = None,
        automatic: bool | None = None,
        severity: int | None = None,
        host_id: int | None = None,
        plugin_id: int | None = None,
        system_id: int | None = None,
        text: str = "",
        with_output: bool = False,
        limit: int = MAX_LIST,
    ) -> list[Finding]:
        """Funde nach den Filtern, die dringendsten zuerst.

        ``text`` sucht in Name, CVE, Rechner und in der Ausgabe des Plugins (dort steht der Pfad).
        Offene, deren Risiko im Security Center akzeptiert ist, fehlen wie in jeder Zählung.
        """
        clauses: list[str] = ["NOT (f.state = 'open' AND f.accepted = 1)"]
        params: list[object] = []
        for column, value in (
            ("f.state", state),
            ("f.severity", severity),
            ("f.host_id", host_id),
            ("f.plugin_id", plugin_id),
            ("h.system_id", system_id),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if automatic is not None:
            clauses.append("p.automatic = ?")
            params.append(int(automatic))
        needle = text.strip()
        if needle:
            # LIKE ohne Platzhalter aus der Eingabe: %, _ und der Fluchtbuchstabe selbst sind Text.
            escaped = needle.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            clauses.append(
                "(p.name LIKE ? ESCAPE '!' OR p.cve LIKE ? ESCAPE '!' OR h.name LIKE ? ESCAPE '!'"
                " OR f.output LIKE ? ESCAPE '!')"
            )
            params.extend([f"%{escaped}%"] * 4)
        where = " WHERE " + " AND ".join(clauses)
        # where besteht nur aus den festen Texten oben.
        sql = (
            _FINDING_SQL
            + where
            + " ORDER BY f.severity DESC, f.first_seen, h.name COLLATE NOCASE, p.name LIMIT ?"
        )
        with self._db.connect() as conn:
            rows = conn.execute(sql, (*params, limit)).fetchall()
        return [self._finding(row, settings, with_output or bool(needle)) for row in rows]

    @staticmethod
    def _finding(row: sqlite3.Row, settings: VulnerabilitySettings, with_output: bool) -> Finding:
        first_seen = _time(row["first_seen"])
        exploit, external = bool(row["exploit"]), bool(row["external"])
        return Finding(
            id=row["id"],
            state=row["state"],
            severity=row["severity"],
            plugin_id=row["plugin_id"],
            plugin_name=row["plugin_name"],
            family=row["family"],
            automatic=bool(row["automatic"]),
            exploit=exploit,
            cve=row["cve"],
            cvss=row["cvss3"] if row["cvss3"] is not None else row["cvss"],
            vpr=row["vpr"],
            host_id=row["host_id"],
            host=row["host"],
            system_id=row["system_id"],
            external=external,
            products=row["products"],
            environment=row["environment"],
            port=row["port"],
            protocol=row["protocol"],
            first_seen=first_seen,
            last_seen=_time(row["last_seen"]),
            fixed_at=_time(row["fixed_at"]),
            due=due_at(settings, first_seen, row["severity"], exploit=exploit, external=external),
            output=row["output"] if with_output else "",
            output_cut=bool(row["output_cut"]),
            synopsis=row["synopsis"],
            solution=row["solution"],
        )

    def count(self, state: str = STATE_OPEN) -> int:
        with self._db.connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM vuln_findings WHERE state = ?"
                " AND NOT (state = 'open' AND accepted = 1)",
                (state,),
            ).fetchone()[0]

    def accepted_count(self) -> int:
        """Offene Funde, deren Risiko im Security Center akzeptiert ist; sonst nirgends gezählt."""
        with self._db.connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM vuln_findings WHERE state = 'open' AND accepted = 1"
            ).fetchone()[0]

    def hosts(self) -> list[HostRow]:
        with self._db.connect() as conn:
            counts: dict[int, dict[int, int]] = {}
            for row in conn.execute(
                "SELECT host_id, severity, COUNT(*) AS n FROM vuln_findings WHERE state = ?"
                " AND accepted = 0 GROUP BY host_id, severity",
                (STATE_OPEN,),
            ):
                counts.setdefault(row["host_id"], {})[row["severity"]] = row["n"]
            rows = conn.execute(
                "SELECT id, name, ip, os, system_id, match FROM vuln_hosts"
                " ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [
            HostRow(
                row["id"],
                row["name"],
                row["ip"],
                row["os"],
                row["system_id"],
                row["match"],
                counts.get(row["id"], {}),
            )
            for row in rows
        ]

    def host(self, host_id: int) -> HostRow | None:
        return next((item for item in self.hosts() if item.id == host_id), None)

    def plugins(self) -> list[PluginRow]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT p.*, (SELECT COUNT(*) FROM vuln_findings f WHERE f.plugin_id ="
                " p.plugin_id AND f.state = ? AND f.accepted = 0) AS hosts FROM vuln_plugins p"
                " ORDER BY p.severity DESC, hosts DESC, p.name COLLATE NOCASE",
                (STATE_OPEN,),
            ).fetchall()
        return [self._plugin_row(row) for row in rows]

    @staticmethod
    def _plugin_row(row: sqlite3.Row) -> PluginRow:
        return PluginRow(
            plugin_id=row["plugin_id"],
            name=row["name"],
            family=row["family"],
            severity=row["severity"],
            automatic=bool(row["automatic"]),
            exploit=bool(row["exploit"]),
            cve=row["cve"],
            cvss=row["cvss3"] if row["cvss3"] is not None else row["cvss"],
            vpr=row["vpr"],
            hosts=row["hosts"],
            synopsis=row["synopsis"],
            solution=row["solution"],
        )

    def plugin(self, plugin_id: int) -> PluginRow | None:
        return next((item for item in self.plugins() if item.plugin_id == plugin_id), None)

    def runs(self, limit: int = 20) -> list[Run]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vuln_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            Run(
                from_db_timestamp(row["started_at"]),
                from_db_timestamp(row["finished_at"]),
                bool(row["ok"]),
                row["open_rows"],
                row["fixed_rows"],
                row["message"],
            )
            for row in rows
        ]

    def last_success(self) -> datetime | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT finished_at FROM vuln_runs WHERE ok = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return from_db_timestamp(row["finished_at"]) if row else None

    def first_run(self) -> datetime | None:
        """Beginn des ältesten aufbewahrten Abrufs, auch eines gescheiterten (seit 3.8.0)."""
        with self._db.connect() as conn:
            row = conn.execute("SELECT MIN(started_at) AS at FROM vuln_runs").fetchone()
        return _time(row["at"]) if row and row["at"] else None

    def daily(self, days: int = 30) -> list[tuple[str, int, bool, int]]:
        """(Tag, Schweregrad, automatisch, offene Funde) der letzten Tage, ältester zuerst."""
        since = (utc_now() - timedelta(days=days)).date().isoformat()
        with self._db.connect() as conn:
            return [
                (row["day"], row["severity"], bool(row["automatic"]), row["open_count"])
                for row in conn.execute(
                    "SELECT day, severity, automatic, open_count FROM vuln_daily"
                    " WHERE day >= ? ORDER BY day, severity DESC, automatic",
                    (since,),
                )
            ]

    def changes(self, days: int = 30) -> dict[str, dict[int, tuple[int, int]]]:
        """Je Tag und Schweregrad (neu, geschlossen) aus den Abrufen (seit 3.7.0)."""
        since = (utc_now() - timedelta(days=days)).date().isoformat()
        found: dict[str, dict[int, tuple[int, int]]] = {}
        with self._db.connect() as conn:
            for row in conn.execute(
                "SELECT day, severity, new_count, closed_count FROM vuln_changes"
                " WHERE day >= ? ORDER BY day",
                (since,),
            ):
                found.setdefault(row["day"], {})[row["severity"]] = (
                    row["new_count"],
                    row["closed_count"],
                )
        return found

    def counts_by_system(self) -> dict[int, dict[int, int]]:
        """Offene Funde je System des Portals und Schweregrad. Ein zugeordnetes System ohne
        offene Funde steht mit leerem Eintrag da: geprüft und sauber, nicht unbekannt."""
        with self._db.connect() as conn:
            found: dict[int, dict[int, int]] = {
                row["system_id"]: {}
                for row in conn.execute(
                    "SELECT DISTINCT system_id FROM vuln_hosts WHERE system_id IS NOT NULL"
                )
            }
            for row in conn.execute(
                "SELECT h.system_id, f.severity, COUNT(*) AS n FROM vuln_findings f"
                " JOIN vuln_hosts h ON h.id = f.host_id"
                " WHERE f.state = ? AND f.accepted = 0 AND h.system_id IS NOT NULL"
                " GROUP BY h.system_id, f.severity",
                (STATE_OPEN,),
            ):
                found[row["system_id"]][row["severity"]] = row["n"]
        return found
