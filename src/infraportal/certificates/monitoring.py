"""Überwachung: welches Zertifikat liefert eine Adresse tatsächlich aus?

Die Ziele entstehen aus den DNS-Namen der Zertifikate (``Name:443``) oder werden von Hand
eingetragen. Geprüft wird per TLS-Verbindung ohne
Zertifikatsprüfung: Es geht nicht darum, ob der Server vertrauenswürdig ist, sondern welches
Zertifikat er vorzeigt.

Verbunden wird nur mit privaten Adressen und mit Netzen, die ein Admin freigegeben hat. So kann
niemand mit Schreibrechten das Portal Verbindungen zu beliebigen Adressen aufbauen lassen.
Ein Ziel, das über ``pause_after_days`` nie erreichbar war, wird pausiert und nur noch selten
neu versucht.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import ssl
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from .. import teamscope
from ..audit import AuditLog
from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp, utc_now
from ..jobs import JOB_MONITORING, JobRun, last_runs, record_job, run_periodic
from ..shared import keep
from .config import MonitorSettings

logger = logging.getLogger(__name__)

DEFAULT_PORT = 443
ACTOR_MONITOR = "Überwachung"
PAUSED_AUTOMATICALLY = "automatisch"
RESULT_OK = "ok"
RESULT_UNREACHABLE = "unreachable"
RESULT_BLOCKED = "blocked"
MAX_PARALLEL_PROBES = 8
SCHEDULER_TICK_SECONDS = 15 * 60
MAX_HOST_LENGTH = 253
MAX_TARGETS = 2000

_LABEL = re.compile(r"^(?!-)[a-z0-9_-]{1,63}(?<!-)$")


class TargetError(ValueError):
    """Ungültige Eingabe für ein Ziel; die Meldung ist für die Anzeige gedacht."""


def normalize_host(raw: str) -> str:
    """Hostname oder IP-Adresse, klein geschrieben; Wildcards und Pfade sind nicht erlaubt."""
    host = raw.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host:
        raise TargetError("Bitte einen Hostnamen oder eine IP-Adresse angeben.")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if len(host) > MAX_HOST_LENGTH or not all(_LABEL.match(label) for label in host.split(".")):
        raise TargetError(f"{raw.strip()[:60]!r} ist kein gültiger Hostname.")
    return host


def parse_port(raw: str | int | None) -> int:
    if raw is None or str(raw).strip() == "":
        return DEFAULT_PORT
    try:
        port = int(str(raw).strip())
    except ValueError as exc:
        raise TargetError("Der Port muss eine Zahl sein.") from exc
    if not 1 <= port <= 65535:
        raise TargetError("Der Port muss zwischen 1 und 65535 liegen.")
    return port


def host_matches(name: str, host: str) -> bool:
    """Passt ein DNS-Name eines Zertifikats (auch ``*.example.com``) auf einen Host?"""
    name = name.lower().rstrip(".")
    if name == host:
        return True
    if name.startswith("*."):
        suffix = name[1:]
        head, _, rest = host.partition(".")
        return bool(head) and "." + rest == suffix
    return False


def is_local_only(host: str) -> bool:
    """Name oder Adresse, die nur auf dem ausstellenden Gerät selbst gilt.

    Selbstsignierte Zertifikate von Geräten (Firewall, Controller, Hypervisor) tragen oft
    ``localhost``, ``127.0.0.1``, ``::1``, ``fe80::1`` oder ``<gerät>.localdomain`` im SAN. Vom
    Portal aus zeigen diese Namen nie auf das Gerät, als Ziel wären sie nur Rauschen. ``.local``
    bleibt bewusst prüfbar: Viele Active-Directory-Domänen heißen so und lösen im Firmennetz auf.
    """
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (
            host == "localhost"
            or host.endswith((".localhost", ".localdomain"))
            or host == "localdomain"
        )
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


def certificate_hosts(subject_alt_names: Iterable[str]) -> tuple[list[str], list[str]]:
    """(prüfbare Hosts, Wildcard-Namen) aus den SAN-Einträgen ``DNS:…``/``IP:…``.

    Nur lokal gültige Namen (siehe :func:`is_local_only`) werden übergangen.
    """
    hosts: list[str] = []
    wildcards: list[str] = []
    for entry in subject_alt_names:
        kind, _, value = entry.partition(":")
        if kind == "DNS":
            if value.startswith("*."):
                wildcards.append(value.lower())
                continue
            try:
                host = normalize_host(value)
            except TargetError:
                continue
        elif kind == "IP":
            try:
                host = str(ipaddress.ip_address(value))
            except ValueError:
                continue
        else:
            continue
        if is_local_only(host):
            continue
        if host not in hosts:
            hosts.append(host)
    return hosts, wildcards


def common_name_suggestion(subject_alt_names: Iterable[str], common_name: str | None) -> str:
    """Common Name als Vorschlag für ein Ziel von Hand, wenn das SAN keinen Host nennt.

    Kein automatisches Ziel (seit 1.25.0): Zertifikate nur mit CN, etwa aus SAP STRUST, laufen
    oft nicht auf Port 443, manche sind gar keine Server-Zertifikate. Vorgeschlagen wird nur ein
    Name mit Punkt oder eine IP-Adresse, nie ein lokal gültiger Name oder eine Wildcard.
    """
    if not common_name or any(e.startswith(("DNS:", "IP:")) for e in subject_alt_names):
        return ""
    cn = common_name.strip()
    try:
        host = str(ipaddress.ip_address(cn))
    except ValueError:
        if "." not in cn.strip(".") or cn.startswith("*."):
            return ""
        try:
            host = normalize_host(cn)
        except TargetError:
            return ""
    return "" if is_local_only(host) else host


# --- Prüfung ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProbeResult:
    result: str
    error: str = ""
    address: str = ""
    der: bytes | None = None


class AddressPolicy:
    """Erlaubt sind private Adressen und die freigegebenen Netze, nie Link-Local/Multicast.

    Loopback (``127.0.0.0/8``, ``::1``) zählt nicht als privat: Das wäre der Rechner des Portals
    selbst und damit dessen interne Dienste. Erlaubt nur, wenn ein Admin das Netz ausdrücklich in
    ``MONITOR_ALLOWED_NETWORKS`` freigibt (bis 1.12.0 war ``127.0.0.1`` erlaubt, ``::1`` nicht).
    """

    def __init__(self, extra_networks: Iterable[str] = ()) -> None:
        self._extra = tuple(ipaddress.ip_network(n, strict=False) for n in extra_networks)

    def allows(self, address: str) -> bool:
        ip = ipaddress.ip_address(address)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return False
        if any(ip in network for network in self._extra):
            return True
        if ip.is_loopback or ip.is_reserved:
            return False
        if any(ip.version == network.version and ip in network for network in _NOT_INTERNAL):
            return False
        return ip.is_private


_NOT_INTERNAL = tuple(
    ipaddress.ip_network(network)
    for network in (
        "0.0.0.0/8",
        "192.0.0.0/24",
        "198.18.0.0/15",
        "2001::/23",  # u. a. Teredo: führt zu einer öffentlichen IPv4-Adresse
        "2002::/16",  # 6to4: bettet eine öffentliche IPv4-Adresse ein
    )
)
"""Gilt für ``is_private`` als privat, ist aber kein internes Netz (seit 2.7.0 gesperrt)."""

Probe = Callable[[str, int, float, AddressPolicy], ProbeResult]


def tls_probe(host: str, port: int, timeout: float, policy: AddressPolicy) -> ProbeResult:
    """Verbindet sich mit der ersten erlaubten Adresse und holt das vorgezeigte Zertifikat."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return ProbeResult(RESULT_UNREACHABLE, "Name nicht auflösbar")
    addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    allowed = [a for a in addresses if policy.allows(a)]
    if not allowed:
        shown = ", ".join(addresses[:3])
        return ProbeResult(RESULT_BLOCKED, f"Adresse nicht erlaubt ({shown})", shown)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Bewusst ohne Prüfung: gefragt ist, welches Zertifikat vorgezeigt wird, nicht ob es gilt.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    is_literal = _is_ip(host)
    error = "keine Verbindung"
    for address in allowed:
        try:
            with (
                socket.create_connection((address, port), timeout=timeout) as raw,
                context.wrap_socket(raw, server_hostname=None if is_literal else host) as tls,
            ):
                der = tls.getpeercert(binary_form=True)
        except TimeoutError:
            error = "Zeitüberschreitung"
            continue
        except ConnectionRefusedError:
            error = "Verbindung abgelehnt"
            continue
        except ssl.SSLError:
            error = "TLS-Aushandlung fehlgeschlagen"
            continue
        except OSError:
            error = "keine Verbindung"
            continue
        if not der:
            return ProbeResult(RESULT_UNREACHABLE, "kein Zertifikat vorgezeigt", address)
        return ProbeResult(RESULT_OK, "", address, der)
    return ProbeResult(RESULT_UNREACHABLE, error, allowed[-1])


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def describe_der(der: bytes) -> tuple[str, str, datetime | None]:
    """Fingerabdruck (Format wie im Inventar), Subject und Ablauf des vorgezeigten Zertifikats."""
    try:
        cert = x509.load_der_x509_certificate(der)
    except ValueError:
        return "", "nicht lesbares Zertifikat", None
    fingerprint = cert.fingerprint(hashes.SHA256()).hex(":").upper()
    return fingerprint, cert.subject.rfc4514_string()[:300], cert.not_valid_after_utc


# --- Daten ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    id: int
    host: str
    port: int
    origin: str
    certificate_id: int | None
    created_at: datetime
    created_by: str
    result: str
    error: str
    address: str
    served_fingerprint: str
    served_subject: str
    served_not_after: datetime | None
    last_check_at: datetime | None
    last_success_at: datetime | None
    failing_since: datetime | None
    paused_at: datetime | None
    paused_by: str

    @property
    def endpoint(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"

    @property
    def paused(self) -> bool:
        return self.paused_at is not None


def _dt(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


def _row_to_target(row) -> Target:
    return Target(
        id=row["id"],
        host=row["host"],
        port=row["port"],
        origin=row["origin"],
        certificate_id=row["certificate_id"],
        created_at=from_db_timestamp(row["created_at"]),
        created_by=row["created_by"],
        result=row["result"],
        error=row["error"],
        address=row["address"],
        served_fingerprint=row["served_fingerprint"],
        served_subject=row["served_subject"],
        served_not_after=_dt(row["served_not_after"]),
        last_check_at=_dt(row["last_check_at"]),
        last_success_at=_dt(row["last_success_at"]),
        failing_since=_dt(row["failing_since"]),
        paused_at=_dt(row["paused_at"]),
        paused_by=row["paused_by"],
    )


@dataclass(frozen=True)
class WatchedCertificate:
    """Ein Zertifikat, das ausgeliefert werden sollte (nicht archiviert, ersetzt oder CA)."""

    id: int
    name: str
    fingerprint: str
    hosts: tuple[str, ...]
    wildcards: tuple[str, ...]
    team: str = ""

    def expects(self, host: str) -> bool:
        return host in self.hosts or any(host_matches(w, host) for w in self.wildcards)


@dataclass(frozen=True)
class TargetView:
    target: Target
    status: str
    """ok, other (anderes Inventar-Zertifikat), unknown (nicht im Inventar), unreachable,
    blocked, paused oder new."""
    label: str
    expected: tuple[WatchedCertificate, ...]
    served_id: int | None
    served_name: str
    team: str = ""
    """Sachgebiet (seit 3.45.0), abgeleitet: vom zugeordneten, sonst vom ausgelieferten, sonst
    vom ersten erwarteten Zertifikat mit Sachgebiet. Leer = „Sachgebiet fehlt“."""


@dataclass(frozen=True)
class RunSummary:
    checked: int
    ok: int
    unreachable: int
    blocked: int
    paused: tuple[str, ...]
    resumed: tuple[str, ...]

    def text(self) -> str:
        parts = [f"{self.checked} geprüft", f"{self.ok} erreichbar"]
        if self.unreachable:
            parts.append(f"{self.unreachable} nicht erreichbar")
        if self.blocked:
            parts.append(f"{self.blocked} nicht erlaubt")
        if self.paused:
            parts.append(f"{len(self.paused)} pausiert")
        if self.resumed:
            parts.append(f"{len(self.resumed)} wieder aktiv")
        return ", ".join(parts)


class MonitorService:
    def __init__(
        self,
        database: Database,
        settings: MonitorSettings,
        *,
        audit: AuditLog | None = None,
        probe: Probe = tls_probe,
    ) -> None:
        self._db = database
        self.settings = settings
        self._audit = audit
        self.probe = probe
        self._policy = AddressPolicy(settings.extra_networks)
        # Nur ein Lauf gleichzeitig: der Takt und „Jetzt prüfen“ teilen sich die Sperre.
        # Je Datenbank, nicht je Objekt (seit 2.10.0), siehe systems/inventory.py.
        self._run_lock = keep(database.path, "monitoring.lock", threading.Lock)
        self._background: threading.Thread | None = None

    # -- Lesen --

    def watched_certificates(self) -> list[WatchedCertificate]:
        skip = {s.casefold() for s in self.settings.skip_statuses}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, label, common_name, fingerprint_sha256, subject_alt_names_json, status,"
                " team FROM certificates"
                " WHERE archived = 0 AND is_ca = 0 AND replaced_by_id IS NULL"
            ).fetchall()
        watched: list[WatchedCertificate] = []
        for row in rows:
            if row["status"].casefold() in skip:
                continue
            hosts, wildcards = certificate_hosts(json.loads(row["subject_alt_names_json"]))
            if not hosts and not wildcards:
                continue
            watched.append(
                WatchedCertificate(
                    id=row["id"],
                    name=row["label"] or row["common_name"] or (hosts or wildcards)[0],
                    fingerprint=row["fingerprint_sha256"],
                    hosts=tuple(hosts),
                    wildcards=tuple(wildcards),
                    team=row["team"],
                )
            )
        return watched

    def targets(self) -> list[Target]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM monitor_targets ORDER BY host, port").fetchall()
        return [_row_to_target(row) for row in rows]

    def get(self, target_id: int) -> Target | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM monitor_targets WHERE id = ?", (target_id,)
            ).fetchone()
        return _row_to_target(row) if row else None

    def views(self) -> list[TargetView]:
        watched = self.watched_certificates()
        by_fingerprint = self._inventory_fingerprints()
        return [self._view(t, watched, by_fingerprint) for t in self.targets()]

    def views_for_certificate(self, certificate_id: int) -> list[TargetView]:
        return [
            v
            for v in self.views()
            if v.target.certificate_id == certificate_id
            or v.served_id == certificate_id
            or any(c.id == certificate_id for c in v.expected)
        ]

    def certificate_marks(self) -> dict[int, tuple[int, int]]:
        """Je Zertifikat: (Ziele, an denen es ausgeliefert wird; Ziele mit Abweichung)."""
        marks: dict[int, list[int]] = {}
        for view in self.views():
            if view.served_id is not None and view.status == "ok":
                marks.setdefault(view.served_id, [0, 0])[0] += 1
            if view.status in {"other", "unknown", "unreachable"}:
                for cert in view.expected:
                    marks.setdefault(cert.id, [0, 0])[1] += 1
        return {cid: (v[0], v[1]) for cid, v in marks.items()}

    def _inventory_fingerprints(self) -> dict[str, tuple[int, str, str]]:
        """Fingerabdruck → (Nummer, Name, Sachgebiet) der ausgelieferten Inventar-Zertifikate."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT c.id, c.label, c.common_name, c.fingerprint_sha256, c.team"
                " FROM certificates c"
                " JOIN monitor_targets t ON t.served_fingerprint = c.fingerprint_sha256"
            ).fetchall()
        return {
            row["fingerprint_sha256"]: (
                row["id"],
                row["label"] or row["common_name"] or "",
                row["team"],
            )
            for row in rows
        }

    def _view(
        self,
        target: Target,
        watched: list[WatchedCertificate],
        by_fingerprint: dict[str, tuple[int, str, str]],
    ) -> TargetView:
        expected = tuple(
            c for c in watched if c.expects(target.host) or c.id == target.certificate_id
        )
        served_id, served_name, served_team = by_fingerprint.get(
            target.served_fingerprint, (None, "", "")
        )
        assigned = next((c.team for c in expected if c.id == target.certificate_id), "")
        team = assigned or served_team or next((c.team for c in expected if c.team), "")
        if target.result == RESULT_OK and served_id is None:
            served_name = target.served_subject
        if target.paused:
            status, label = "paused", "pausiert"
        elif target.result == "":
            status, label = "new", "noch nicht geprüft"
        elif target.result == RESULT_BLOCKED:
            status, label = "blocked", "Adresse nicht erlaubt"
        elif target.result == RESULT_UNREACHABLE:
            status, label = "unreachable", "nicht erreichbar"
        elif served_id is None:
            status, label = "unknown", "Zertifikat nicht im Inventar"
        elif expected and not any(c.id == served_id for c in expected):
            status, label = "other", "anderes Zertifikat"
        else:
            status, label = "ok", "passt"
        return TargetView(target, status, label, expected, served_id, served_name, team)

    # -- Schreiben --

    def add_manual(
        self, host_raw: str, port_raw: str | int | None, *, actor: str, certificate_id: int | None
    ) -> Target:
        host = normalize_host(host_raw)
        port = parse_port(port_raw)
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            count = conn.execute("SELECT COUNT(*) FROM monitor_targets").fetchone()[0]
            existing = conn.execute(
                "SELECT id FROM monitor_targets WHERE host = ? AND port = ?", (host, port)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE monitor_targets SET origin = 'manual',"
                    " certificate_id = COALESCE(?, certificate_id) WHERE id = ?",
                    (certificate_id, existing["id"]),
                )
                target_id = existing["id"]
            else:
                if count >= MAX_TARGETS:
                    raise TargetError(f"Höchstens {MAX_TARGETS} Ziele.")
                target_id = inserted_id(
                    conn.execute(
                        "INSERT INTO monitor_targets (host, port, origin, certificate_id,"
                        " created_at, created_by) VALUES (?, ?, 'manual', ?, ?, ?)",
                        (host, port, certificate_id, now, actor),
                    )
                )
        target = self.get(target_id)
        if target is None:  # gleichzeitig gelöscht
            raise TargetError("Das Ziel wurde gerade gelöscht.")
        return target

    def set_paused(self, target_id: int, paused: bool, *, actor: str) -> bool:
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            if paused:
                cursor = conn.execute(
                    "UPDATE monitor_targets SET paused_at = ?, paused_by = ?"
                    " WHERE id = ? AND paused_at IS NULL",
                    (now, actor, target_id),
                )
            else:
                # Neu starten: die Frist bis zum Pausieren beginnt von vorn.
                cursor = conn.execute(
                    "UPDATE monitor_targets SET paused_at = NULL, paused_by = '',"
                    " failing_since = NULL, last_check_at = NULL WHERE id = ?",
                    (target_id,),
                )
        return cursor.rowcount > 0

    def delete_manual(self, target_id: int) -> bool:
        """Von Hand eingetragene Ziele löschen; automatische entstehen sonst gleich wieder."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM monitor_targets WHERE id = ? AND origin = 'manual'", (target_id,)
            )
        return cursor.rowcount > 0

    @teamscope.unrestricted()
    def sync_targets(self) -> tuple[int, int]:
        """Legt Ziele für die DNS-Namen an und entfernt automatische, die niemand mehr braucht."""
        wanted = {
            (host, DEFAULT_PORT) for cert in self.watched_certificates() for host in cert.hosts
        }
        now = to_db_timestamp(utc_now())
        added = removed = 0
        with self._db.transaction() as conn:
            existing = {
                (row["host"].lower(), row["port"]): (row["id"], row["origin"])
                for row in conn.execute("SELECT id, host, port, origin FROM monitor_targets")
            }
            count = len(existing)
            for host, _ in sorted(wanted - existing.keys()):
                if count >= MAX_TARGETS:
                    logger.warning("Überwachung: Höchstzahl von %d Zielen erreicht", MAX_TARGETS)
                    break
                conn.execute(
                    "INSERT INTO monitor_targets (host, port, origin, created_at)"
                    " VALUES (?, ?, 'auto', ?)",
                    (host, DEFAULT_PORT, now),
                )
                count += 1
                added += 1
            for key, (target_id, origin) in existing.items():
                if origin == "auto" and key not in wanted:
                    conn.execute("DELETE FROM monitor_targets WHERE id = ?", (target_id,))
                    removed += 1
        return added, removed

    def due_targets(self, now: datetime, *, force: bool = False) -> list[Target]:
        interval = timedelta(hours=self.settings.interval_hours)
        retry = timedelta(days=self.settings.retry_days)
        due: list[Target] = []
        for target in self.targets():
            last = target.last_check_at
            if target.paused:
                automatic = target.paused_by == PAUSED_AUTOMATICALLY
                if automatic and self.settings.retry_days and (last is None or last + retry <= now):
                    due.append(target)
                continue
            # Ein paar Minuten Spielraum, damit ein Ziel nicht genau einen Takt verpasst.
            if force or last is None or last + interval - timedelta(minutes=5) <= now:
                due.append(target)
        return due

    def last_run(self) -> JobRun | None:
        """Ende und Ergebnis des letzten abgeschlossenen Laufs, egal ob Takt oder von Hand."""
        return last_runs(self._db).get(JOB_MONITORING)

    @property
    def running(self) -> bool:
        """Läuft gerade eine Prüfung (Takt oder „Jetzt prüfen“)?"""
        return self._run_lock.locked()

    def run_once(self, *, force: bool = False) -> RunSummary:
        """Prüft synchron; wartet, falls gerade ein anderer Lauf aktiv ist."""
        with self._run_lock:
            return self._run_recorded(force=force)

    def start_background(self, *, force: bool = True, actor: str = "") -> bool:
        """Startet einen Lauf im Hintergrund; ``False``, wenn schon einer läuft.

        Die Seite wartet so nicht auf langsame Ziele: Jedes nicht erreichbare Ziel kostet bis zur
        Zeitüberschreitung, und ein Proxy davor bricht lange Anfragen ab.
        """
        if not self._run_lock.acquire(blocking=False):
            return False

        def work() -> None:
            try:
                summary = self._run_recorded(force=force)
                logger.info("Überwachung von Hand durch %s: %s", actor or "?", summary.text())
            except Exception:
                logger.exception("Überwachung: Lauf von Hand fehlgeschlagen")
            finally:
                self._run_lock.release()

        try:
            thread = threading.Thread(target=work, name="monitor-run", daemon=True)
            thread.start()
        except BaseException:
            self._run_lock.release()
            raise
        self._background = thread
        return True

    def wait(self, timeout: float | None = None) -> None:
        """Wartet auf den Hintergrundlauf (für Tests und das Herunterfahren)."""
        thread = self._background
        if thread is not None:
            thread.join(timeout)

    @teamscope.unrestricted()
    def _run_recorded(self, *, force: bool) -> RunSummary:
        try:
            summary = self._run(force=force)
        except Exception as exc:
            record_job(self._db, JOB_MONITORING, ok=False, summary=type(exc).__name__)
            raise
        # Zertifikatswechsel meldet seit 3.0.0 der Alertmanager (Regel über die Messwerte).
        record_job(self._db, JOB_MONITORING, ok=True, summary=summary.text())
        return summary

    def _run(self, *, force: bool) -> RunSummary:
        self.sync_targets()
        now = utc_now()
        due = self.due_targets(now, force=force)
        timeout = float(self.settings.timeout_seconds)
        results: dict[int, ProbeResult] = {}
        if due:
            with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_PROBES, len(due))) as pool:
                futures = {
                    t.id: pool.submit(self._safe_probe, t.host, t.port, timeout) for t in due
                }
                results = {tid: future.result() for tid, future in futures.items()}
        paused: list[str] = []
        resumed: list[str] = []
        counts = {RESULT_OK: 0, RESULT_UNREACHABLE: 0, RESULT_BLOCKED: 0}
        pause_after = timedelta(days=self.settings.pause_after_days)
        stamp = to_db_timestamp(now)
        with self._db.transaction() as conn:
            for target in due:
                result = results[target.id]
                counts[result.result] += 1
                if result.result == RESULT_OK:
                    fingerprint, subject, not_after = describe_der(result.der or b"")
                    conn.execute(
                        "UPDATE monitor_targets SET result = 'ok', error = '', address = ?,"
                        " served_fingerprint = ?, served_subject = ?, served_not_after = ?,"
                        " last_check_at = ?, last_success_at = ?, failing_since = NULL"
                        " WHERE id = ?",
                        (
                            result.address,
                            fingerprint,
                            subject,
                            to_db_timestamp(not_after) if not_after else None,
                            stamp,
                            stamp,
                            target.id,
                        ),
                    )
                    if target.paused and target.paused_by == PAUSED_AUTOMATICALLY:
                        conn.execute(
                            "UPDATE monitor_targets SET paused_at = NULL, paused_by = ''"
                            " WHERE id = ?",
                            (target.id,),
                        )
                        resumed.append(target.endpoint)
                    continue
                failing_since = target.failing_since
                if result.result == RESULT_UNREACHABLE:
                    failing_since = failing_since or now
                else:
                    # Nicht erlaubte Adresse ist eine Frage der Einstellung, kein Ausfall.
                    failing_since = None
                conn.execute(
                    "UPDATE monitor_targets SET result = ?, error = ?, address = ?,"
                    " last_check_at = ?, failing_since = ? WHERE id = ?",
                    (
                        result.result,
                        result.error[:200],
                        result.address[:200],
                        stamp,
                        to_db_timestamp(failing_since) if failing_since else None,
                        target.id,
                    ),
                )
                if (
                    not target.paused
                    and failing_since is not None
                    and failing_since + pause_after <= now
                ):
                    conn.execute(
                        "UPDATE monitor_targets SET paused_at = ?, paused_by = ? WHERE id = ?",
                        (stamp, PAUSED_AUTOMATICALLY, target.id),
                    )
                    paused.append(target.endpoint)
        for endpoint in paused:
            logger.info(
                "Überwachung: %s pausiert (seit %s Tagen nicht erreichbar)",
                endpoint,
                self.settings.pause_after_days,
            )
            self._record("Ziel pausiert", endpoint)
        for endpoint in resumed:
            logger.info("Überwachung: %s wieder erreichbar, Pause aufgehoben", endpoint)
            self._record("Ziel wieder aktiv", endpoint)
        return RunSummary(
            checked=len(due),
            ok=counts[RESULT_OK],
            unreachable=counts[RESULT_UNREACHABLE],
            blocked=counts[RESULT_BLOCKED],
            paused=tuple(paused),
            resumed=tuple(resumed),
        )

    def check(self, host: str, port: int, timeout: float) -> ProbeResult:
        """Eine Adresse einmal prüfen, ohne etwas zu speichern (Scan, seit 3.68.0)."""
        return self._safe_probe(host, port, min(timeout, float(self.settings.timeout_seconds)))

    def _safe_probe(self, host: str, port: int, timeout: float) -> ProbeResult:
        try:
            return self.probe(host, port, timeout, self._policy)
        except Exception as exc:  # eine Prüfung darf den Lauf nie abbrechen
            logger.warning(
                "Überwachung: Prüfung von %s:%d scheiterte: %s", host, port, type(exc).__name__
            )
            return ProbeResult(RESULT_UNREACHABLE, "Fehler bei der Prüfung")

    def _record(self, action: str, target: str) -> None:
        if self._audit is not None:
            self._audit.record(ACTOR_MONITOR, "", action, target=target)


async def run_monitor_scheduler(service: MonitorService) -> None:
    """Prüft alle 15 Minuten die fälligen Ziele; jedes Ziel selbst im eingestellten Abstand."""
    await run_periodic(
        JOB_MONITORING, service.run_once, interval=SCHEDULER_TICK_SECONDS, log=logger
    )
