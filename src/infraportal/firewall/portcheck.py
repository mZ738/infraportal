"""Portprüfung der Firewall-Regeln (seit 3.68.0): lässt die Firewall die Regel wirklich durch?

Geprüft wird von der Quelle aus, nicht vom Portal: Das Portal meldet sich mit dem Konto der
Inventarisierung auf dem Quellserver an (WinRM bzw. SSH) und baut von dort eine TCP-Verbindung
zum Ziel auf. Das Konto braucht dafür keine weiteren Rechte; es öffnet nur eine Verbindung.

Geprüft wird nur, bis die Regel einmal als offen bestätigt ist. Die
Bestätigung gilt für Quelle, Ziel und Ports zum Zeitpunkt der Prüfung (``signature``); ändert
sich davon etwas, ist die Regel wieder unbestätigt und wird wieder geprüft. „Jetzt prüfen“ geht
immer; findet es die Regel geschlossen, ist die Bestätigung weg.

Prüfbar ist eine Regel nur mit
- Protokoll TCP (UDP hat keinen Verbindungsaufbau, den man ohne Dienst prüfen könnte),
- einer einzelnen Adresse als Ziel (kein Netz, kein Freitext),
- einer Quelle, die ein Server mit verknüpftem System auf Inventarisierung „automatisch“ ist.

Ergebnis je Port: offen (Verbindung aufgebaut), abgewiesen (Verbindung abgelehnt: Die Firewall
lässt durch, aber kein Dienst hört, oder die Firewall weist aktiv ab), keine Antwort (verworfen
oder nicht erreichbar). Bestätigt ist eine Regel nur, wenn alle geprüften Ports offen sind.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..integrations.net import resolve_host
from ..integrations.remote import clean
from ..integrations.ssh.client import SshQueryError, ssh_run
from ..jobs import JOB_FIREWALL_PORTS, record_job, run_periodic
from ..shared import keep
from ..systems.config import InventorySettings
from ..systems.control import ControlError, winrm_run
from ..systems.inventory import (
    METHOD_SSH,
    InventoryService,
    check_target,
)
from ..systems.models import INVENTORY_AUTO
from .models import RuleMatch, RuleRecord, ServerRecord
from .repository import Repository
from .validation import Protocol, ServerRole

logger = logging.getLogger(__name__)

MAX_PORTS = 8
"""Höchstens so viele Ports je Regel; bei Bereichen zählt der erste Port des Bereichs."""
CONNECT_TIMEOUT_SECONDS = 3
RECHECK_HOURS = 20
"""Abstand der automatischen Prüfung einer unbestätigten Regel (einmal je Nacht)."""
NIGHT_HOURS = range(1, 5)
"""Automatisch nur nachts (Ortszeit 01:00 bis 04:59), damit tagsüber keine Verbindungsversuche
in den Protokollen der Firewall auftauchen, die niemand ausgelöst hat."""
TICK_SECONDS = 15 * 60

RESULT_OPEN = "open"
RESULT_CLOSED = "closed"
RESULT_ERROR = "error"

PORT_OPEN = "open"
PORT_REFUSED = "refused"
PORT_TIMEOUT = "timeout"
PORT_ERROR = "error"
PORT_TITLES = {
    PORT_OPEN: "offen",
    PORT_REFUSED: "abgewiesen",
    PORT_TIMEOUT: "keine Antwort",
    PORT_ERROR: "Fehler",
}
_END = "DONE"


@dataclass(frozen=True)
class Plan:
    """Was für eine Regel geprüft wird: von ``host`` aus ``target`` auf ``ports``."""

    system_id: int
    host: str
    target: str
    ports: tuple[int, ...]
    truncated: bool = False
    """Die Regel hat mehr Ports als ``MAX_PORTS``; geprüft werden die ersten."""

    @property
    def signature(self) -> str:
        return f"{self.host.casefold()}|{self.target}|tcp|{','.join(map(str, self.ports))}"


@dataclass(frozen=True)
class CheckState:
    """Gespeichertes Ergebnis der letzten Prüfung einer Regel."""

    signature: str
    result: str
    detail: str
    checked_at: datetime
    confirmed_at: datetime | None


@dataclass(frozen=True)
class RuleCheck:
    """Stand einer Regel für die Anzeige: prüfbar (``plan``) oder warum nicht (``reason``)."""

    plan: Plan | None
    reason: str
    state: CheckState | None
    """Nur ein Ergebnis zur aktuellen Regel (gleiche ``signature``); ältere zählen nicht."""

    @property
    def testable(self) -> bool:
        return self.plan is not None

    @property
    def confirmed(self) -> bool:
        return self.state is not None and self.state.confirmed_at is not None

    @property
    def status(self) -> str:
        """confirmed, open, closed, error, unchecked oder untestable (CSS-Klasse und Filter)."""
        if self.plan is None:
            return "untestable"
        if self.state is None:
            return "unchecked"
        if self.confirmed:
            return "confirmed"
        return self.state.result

    @property
    def title(self) -> str:
        return STATUS_TITLES[self.status]


STATUS_TITLES = {
    "confirmed": "bestätigt offen",
    "open": "offen",
    "closed": "nicht offen",
    "error": "Prüfung gescheitert",
    "unchecked": "noch nicht geprüft",
    "untestable": "nicht prüfbar",
}


@dataclass(frozen=True)
class Source:
    """Ein Server, von dem aus geprüft werden kann: verknüpftes System, automatisch."""

    system_id: int
    name: str


def single_address(value: str) -> str | None:
    """Die Adresse, wenn ``value`` genau eine ist (auch /32 bzw. /128), sonst None."""
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return None
    if network.num_addresses != 1:
        return None
    return str(network.network_address)


def check_ports(rule: RuleRecord) -> tuple[tuple[int, ...], bool]:
    """Einzelne Ports und erste Ports der Bereiche, höchstens ``MAX_PORTS``."""
    ports = [low for low, _high in rule.port_ranges]
    return tuple(ports[:MAX_PORTS]), len(ports) > MAX_PORTS


def make_plan(
    server: ServerRecord, rule: RuleRecord, sources: Callable[[int | None, str], Source | None]
) -> Plan | str:
    """Plan der Prüfung oder der Grund, warum die Regel nicht prüfbar ist.

    ``sources(server_id, address)`` liefert die Quelle: über den Server der Regel (Server ist
    Quelle) bzw. über die Adresse des Gegenstücks (Server ist Ziel).
    """
    if rule.protocol is not Protocol.TCP:
        return "UDP lässt sich ohne Dienst nicht prüfen"
    if rule.server_role is ServerRole.SOURCE:
        target = single_address(rule.peer)
        if target is None:
            return "Ziel ist keine einzelne Adresse"
        if server.is_client_net:
            return "Quelle ist ein Client-Netz"
        source = sources(server.id, "")
    else:
        target = single_address(rule.server_ip or server.ip_address)
        if target is None:
            return "Ziel ist keine einzelne Adresse"
        peer = single_address(rule.peer)
        if peer is None:
            return "Quelle ist keine einzelne Adresse"
        source = sources(None, peer)
    if source is None:
        return "Quelle wird nicht vom Portal inventarisiert"
    ports, truncated = check_ports(rule)
    if not ports:
        return "Keine Ports"
    return Plan(source.system_id, source.name, target, ports, truncated)


def powershell_script(target: str, ports: Iterable[int], timeout: int) -> str:
    """Baut je Port eine TCP-Verbindung auf und gibt ``PORT <n> <ergebnis>`` aus."""
    family = "InterNetworkV6" if ":" in target else "InterNetwork"
    port_list = ", ".join(str(int(port)) for port in ports)
    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"foreach ($p in @({port_list})) {{\n"
        "  $c = New-Object System.Net.Sockets.TcpClient"
        f" ([System.Net.Sockets.AddressFamily]::{family})\n"
        "  try {\n"
        f"    $t = $c.ConnectAsync('{ipaddress.ip_address(target)}', $p)\n"
        f'    if ($t.Wait({int(timeout) * 1000})) {{ "PORT $p open" }}'
        ' else { "PORT $p timeout" }\n'
        "  } catch {\n"
        "    $e = $_.Exception.GetBaseException()\n"
        "    if ($e -is [System.Net.Sockets.SocketException]) {\n"
        "      $code = [string]$e.SocketErrorCode\n"
        "      if ($code -eq 'ConnectionRefused') { \"PORT $p refused\" }\n"
        "      elseif ($code -eq 'TimedOut') { \"PORT $p timeout\" }\n"
        '      else { "PORT $p error $code" }\n'
        '    } else { "PORT $p error " + $e.GetType().Name }\n'
        "  } finally { $c.Dispose() }\n"
        "}\n"
        f"'{_END}'\n"
    )


def shell_script(target: str, ports: Iterable[int], timeout: int) -> str:
    """Wie ``powershell_script`` für Linux: bash mit /dev/tcp, sonst nc.

    nc unterscheidet „abgewiesen“ und „keine Antwort“ nicht; beides heißt dann „abgewiesen“.
    """
    port_list = " ".join(str(int(port)) for port in ports)
    seconds = int(timeout)
    return (
        f"t='{ipaddress.ip_address(target)}'\n"
        f"for p in {port_list}; do\n"
        "  if command -v bash >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then\n"
        f'    timeout {seconds} bash -c \'exec 3<>"/dev/tcp/$0/$1"\' "$t" "$p"'
        " >/dev/null 2>&1\n"
        "    rc=$?\n"
        '    if [ "$rc" -eq 0 ]; then echo "PORT $p open"\n'
        '    elif [ "$rc" -eq 124 ]; then echo "PORT $p timeout"\n'
        '    else echo "PORT $p refused"; fi\n'
        "  elif command -v nc >/dev/null 2>&1; then\n"
        f'    if nc -z -w {seconds} "$t" "$p" >/dev/null 2>&1; then echo "PORT $p open"\n'
        '    else echo "PORT $p refused"; fi\n'
        '  else echo "PORT $p error ohne-bash-und-nc"; fi\n'
        "done\n"
        f"echo {_END}\n"
    )


def parse_output(output: str, ports: Iterable[int]) -> dict[int, str]:
    """Ergebnis je Port aus der Ausgabe; ein fehlender Port gilt als Fehler."""
    found: dict[int, str] = {}
    for line in output.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and parts[0] == "PORT" and parts[1].isdigit():
            value = parts[2] if parts[2] in PORT_TITLES else PORT_ERROR
            found[int(parts[1])] = value
    return {port: found.get(port, PORT_ERROR) for port in ports}


def summarize(results: dict[int, str]) -> tuple[str, str]:
    """(Ergebnis der Regel, Text je Port)."""
    detail = ", ".join(f"{port} {PORT_TITLES[value]}" for port, value in results.items())
    if results and all(value == PORT_OPEN for value in results.values()):
        return RESULT_OPEN, detail
    if any(value == PORT_ERROR for value in results.values()):
        return RESULT_ERROR, detail
    return RESULT_CLOSED, detail


Runner = Callable[[Plan, str], str]
"""Führt die Prüfung auf der Quelle aus: (Plan, Weg winrm/ssh) → Ausgabe; Fehler als
``PortCheckError`` mit zeigbarem Text."""


class PortCheckError(Exception):
    """Fehler mit einem Text, der gezeigt werden darf (ohne Zugangsdaten)."""


def _row_state(row: sqlite3.Row) -> CheckState:
    return CheckState(
        signature=row["signature"],
        result=row["result"],
        detail=row["detail"],
        checked_at=from_db_timestamp(row["checked_at"]),
        confirmed_at=from_db_timestamp(row["confirmed_at"]) if row["confirmed_at"] else None,
    )


class PortCheckService:
    """Prüft Regeln auf Knopfdruck und nachts, bis sie einmal als offen bestätigt sind."""

    def __init__(
        self,
        database: Database,
        repository: Repository,
        settings: InventorySettings,
        *,
        runner: Runner | None = None,
        resolve: Callable[[str, int], list[str]] = resolve_host,
        nightly: bool = False,
    ) -> None:
        self._db = database
        self._repository = repository
        self._settings = settings
        self._nightly = nightly
        self._inventory = InventoryService(database, settings)
        # Nur für den Lauf über alle fälligen Regeln; „Jetzt prüfen“ (check) braucht sie nicht.
        self._run_lock = keep(database.path, "firewall.portcheck.lock", threading.Lock)
        self.runner: Runner = runner or self._run
        self.resolve = resolve or resolve_host

    @property
    def enabled(self) -> bool:
        return self._settings.enabled and (self._settings.has_account or self._settings.has_ssh)

    @property
    def nightly(self) -> bool:
        """Nachts von selbst prüfen (FIREWALL_PORTCHECK_NIGHTLY, seit 3.71.0). „Jetzt prüfen“
        hängt nicht daran."""
        return self._nightly and self.enabled

    # --- Quellen und Pläne ----------------------------------------------------------------

    def _sources(self) -> tuple[dict[int, Source], dict[str, Source]]:
        """Prüfbare Quellen je Server und je Adresse (die erste nach Name, wenn mehrere)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.id AS server_id, a.ip_address, y.id AS system_id, y.name"
                " FROM servers s JOIN systems y ON y.id = s.system_id"
                " LEFT JOIN server_addresses a ON a.server_id = s.id"
                " WHERE y.inventory = ? ORDER BY y.name COLLATE NOCASE, s.id",
                (INVENTORY_AUTO,),
            ).fetchall()
        by_server: dict[int, Source] = {}
        by_address: dict[str, Source] = {}
        for row in rows:
            source = Source(row["system_id"], row["name"])
            by_server.setdefault(row["server_id"], source)
            if row["ip_address"]:
                by_address.setdefault(row["ip_address"], source)
        return by_server, by_address

    def _planner(self) -> Callable[[ServerRecord, RuleRecord], Plan | str]:
        by_server, by_address = self._sources()

        def lookup(server_id: int | None, address: str) -> Source | None:
            if server_id is not None:
                return by_server.get(server_id)
            return by_address.get(address)

        return lambda server, rule: make_plan(server, rule, lookup)

    def states(self, rule_ids: Iterable[int]) -> dict[int, CheckState]:
        wanted = sorted(set(rule_ids))
        if not wanted:
            return {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM firewall_rule_checks"
                " WHERE rule_id IN (SELECT value FROM json_each(?))",
                (json.dumps(wanted),),
            ).fetchall()
        return {row["rule_id"]: _row_state(row) for row in rows}

    def overview(self, matches: Iterable[RuleMatch]) -> dict[int, RuleCheck]:
        """Stand je Regel; ein Ergebnis zu einer inzwischen geänderten Regel zählt nicht."""
        items = list(matches)
        plan_for = self._planner()
        stored = self.states(match.rule.id for match in items)
        checks: dict[int, RuleCheck] = {}
        for match in items:
            plan = plan_for(match.server, match.rule)
            if isinstance(plan, str):
                checks[match.rule.id] = RuleCheck(None, plan, None)
                continue
            state = stored.get(match.rule.id)
            if state is not None and state.signature != plan.signature:
                state = None
            checks[match.rule.id] = RuleCheck(plan, "", state)
        return checks

    # --- Prüfen ---------------------------------------------------------------------------

    def _run(self, plan: Plan, method: str) -> str:
        settings = self._settings
        wait = CONNECT_TIMEOUT_SECONDS * len(plan.ports) + 10
        if method == METHOD_SSH:
            try:
                return ssh_run(
                    plan.host,
                    username=settings.ssh_user,
                    stored_key=settings.ssh_key,
                    port=settings.ssh_port,
                    timeout=max(settings.timeout_seconds, wait),
                    check_host_key=self._inventory.check_host_key,
                    script=shell_script(plan.target, plan.ports, CONNECT_TIMEOUT_SECONDS),
                    end_marker=_END,
                )
            except SshQueryError as exc:
                raise PortCheckError(clean(str(exc))) from None
        try:
            return winrm_run(
                plan.host,
                settings.username,
                settings.password,
                powershell_script(plan.target, plan.ports, CONNECT_TIMEOUT_SECONDS),
                settings,
                wait,
            )
        except ControlError as exc:
            raise PortCheckError(str(exc)) from None

    def check(
        self, server: ServerRecord, rule: RuleRecord, *, now: datetime | None = None
    ) -> RuleCheck:
        """Prüft eine Regel sofort und speichert das Ergebnis."""
        plan = self._planner()(server, rule)
        if isinstance(plan, str):
            return RuleCheck(None, plan, None)
        moment = now or utc_now()
        method = self._inventory.method(plan.system_id, plan.host)
        problem = check_target(plan.host, self._settings, self.resolve, method)
        if problem is not None:
            result, detail = RESULT_ERROR, problem.error
        else:
            try:
                output = self.runner(plan, method)
            except PortCheckError as exc:
                result, detail = RESULT_ERROR, str(exc)
            except Exception as exc:
                logger.warning("Portprüfung %s: %s", plan.host, type(exc).__name__)
                result, detail = RESULT_ERROR, f"Fehler ({type(exc).__name__})"
            else:
                result, detail = summarize(parse_output(output, plan.ports))
        if plan.truncated:
            detail += f" (nur die ersten {MAX_PORTS} Ports)"
        state = self._store(rule.id, plan, result, detail, moment)
        return RuleCheck(plan, "", state)

    def _store(
        self, rule_id: int, plan: Plan, result: str, detail: str, now: datetime
    ) -> CheckState | None:
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            # Die Regel kann inzwischen gelöscht sein.
            if conn.execute("SELECT 1 FROM firewall_rules WHERE id = ?", (rule_id,)).fetchone():
                conn.execute(
                    "INSERT INTO firewall_rule_checks"
                    " (rule_id, signature, result, detail, checked_at, confirmed_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (rule_id) DO UPDATE SET signature = excluded.signature,"
                    " result = excluded.result, detail = excluded.detail,"
                    " checked_at = excluded.checked_at, confirmed_at = excluded.confirmed_at",
                    (
                        rule_id,
                        plan.signature,
                        result,
                        clean(detail),
                        stamp,
                        stamp if result == RESULT_OPEN else None,
                    ),
                )
            else:
                return None
        return self.states([rule_id]).get(rule_id)

    def due(self, now: datetime) -> list[RuleMatch]:
        """Prüfbare, unbestätigte Regeln ohne Prüfung in den letzten ``RECHECK_HOURS``."""
        matches = self._repository.rule_matches()
        checks = self.overview(matches)
        limit = now - timedelta(hours=RECHECK_HOURS)
        due: list[RuleMatch] = []
        for match in matches:
            check = checks[match.rule.id]
            if not check.testable or check.confirmed:
                continue
            if check.state is None or check.state.checked_at <= limit:
                due.append(match)
        return due

    def run_once(self, *, now: datetime | None = None) -> tuple[int, int]:
        """Prüft alle fälligen Regeln; liefert (geprüft, bestätigt).

        Läuft im Prozess schon ein Lauf (nach dem Neuaufbau der Anwendung der des alten
        Dienstes), prüft dieser nichts: Fällig ist eine Regel, bis ihr Ergebnis gespeichert ist,
        und ein zweiter Lauf baute dieselben Verbindungen noch einmal auf."""
        if not self.enabled:
            return 0, 0
        if not self._run_lock.acquire(blocking=False):
            return 0, 0
        try:
            moment = now or utc_now()
            due = self.due(moment)
            confirmed = 0
            with ThreadPoolExecutor(max_workers=max(1, self._settings.parallel)) as pool:
                for check in pool.map(lambda m: self.check(m.server, m.rule, now=moment), due):
                    confirmed += int(check.confirmed)
            if due:
                record_job(
                    self._db,
                    JOB_FIREWALL_PORTS,
                    ok=True,
                    summary=f"{len(due)} geprüft, {confirmed} bestätigt",
                )
            return len(due), confirmed
        finally:
            self._run_lock.release()


async def run_portcheck_scheduler(service: PortCheckService, zone) -> None:
    """Alle 15 Minuten; geprüft wird nur nachts (``NIGHT_HOURS``, Ortszeit)."""

    def tick() -> None:
        if utc_now().astimezone(zone).hour in NIGHT_HOURS:
            service.run_once()

    await run_periodic(JOB_FIREWALL_PORTS, tick, interval=TICK_SECONDS, log=logger)
