"""Aktive Prüfungen der Erreichbarkeit über den Blackbox Exporter (seit 3.9.0, Stufe 2).

Für Server mit Inventarisierung „automatisch“ prüft der Blackbox Exporter des Bündels jede Minute:

- **Heartbeat:** Verbindung zum Port der Abfrage (WinRM bzw. SSH). Entscheidet über „ausgefallen“.
- **Port:** frei wählbare TCP-Ports.
- **HTTP(S):** Statuscode, Antwortzeit, wahlweise ein Suchwort im Antworttext; seit 3.64.0
  auch erwartete Statuscodes, ein Text, der fehlen muss, ohne Weiterleitung und ohne Prüfung
  des Zertifikats (``HttpOptions``).
- **Ping:** nur ein Hinweis; ein gesperrtes ICMP meldet keinen Server als ausgefallen.

Das Portal bleibt die einzige Stelle für Ziele: Es schreibt sie als Datei für Prometheus
(``file_sd``) und die Module für den Blackbox Exporter. Eingetragen wird nur, was die erlaubten
Netze zulassen; sonst wäre der Blackbox Exporter ein Umweg um die Sperre der Abfrage.
"""

from __future__ import annotations

import ipaddress
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from .. import dnslookup
from ..db import Database, to_db_timestamp, utc_now
from ..integrations.net import allowed
from ..lists import label_list
from ..systems.models import INVENTORY_AUTO

KIND_TCP, KIND_HTTP, KIND_ICMP = "tcp", "http", "icmp"
KIND_TITLES = {KIND_TCP: "Port (TCP)", KIND_HTTP: "HTTP(S)", KIND_ICMP: "Ping"}
CHECK_HEARTBEAT, CHECK_PORT, CHECK_HTTP, CHECK_PING = "heartbeat", "port", "http", "ping"
CHECK_TITLES = {
    CHECK_HEARTBEAT: "Heartbeat",
    CHECK_PORT: "Port",
    CHECK_HTTP: "HTTP(S)",
    CHECK_PING: "Ping",
}
MODULE_TCP, MODULE_HTTP, MODULE_ICMP = "tcp_connect", "http_2xx", "icmp"
MAX_CHECKS_PER_SYSTEM = 20
MAX_URL_LENGTH = 300
MAX_KEYWORD_LENGTH = 100
MAX_STATUS_ENTRIES = 10
STATUS_DEFAULT = "2xx"
_STATUS_TOKEN = re.compile(r"[1-5](?:[0-9]{2}|xx)")
METHOD_SSH = "ssh"

Resolver = Callable[[str], list[str]]


class CheckError(ValueError):
    """Eingabe einer Prüfung passt nicht; der Text ist für die Seite gedacht."""


@dataclass(frozen=True)
class HttpOptions:
    """Weitere Bedingungen einer HTTP(S)-Prüfung (seit 3.64.0); die Vorgaben sind die von vorher."""

    status_codes: str = ""
    """Erwartete Statuscodes wie „200,401“ oder „2xx,301“; leer heißt 2xx."""
    absent: str = ""
    """Text, der nicht in der Antwort stehen darf."""
    follow_redirects: bool = True
    verify_tls: bool = True

    @property
    def default(self) -> bool:
        return self == HttpOptions()


@dataclass(frozen=True)
class Check:
    id: int
    system_id: int
    kind: str
    target: str
    """Port als Zahl (tcp), Adresse mit http:// oder https:// (http), leer (icmp)."""
    keyword: str = ""
    options: HttpOptions = HttpOptions()

    @property
    def custom(self) -> bool:
        """HTTP mit eigener Bedingung; braucht ein eigenes Modul des Blackbox Exporters."""
        return self.kind == KIND_HTTP and bool(self.keyword or not self.options.default)

    @property
    def conditions(self) -> list[str]:
        """Bedingungen einer HTTP-Prüfung in Worten, für Tabelle und Protokoll."""
        if self.kind != KIND_HTTP:
            return []
        codes = (self.options.status_codes or STATUS_DEFAULT).replace(",", ", ")
        parts = [f"Status {codes}"]
        if self.keyword:
            parts.append(f"enthält „{self.keyword}“")
        if self.options.absent:
            parts.append(f"ohne „{self.options.absent}“")
        if not self.options.follow_redirects:
            parts.append("folgt keiner Weiterleitung")
        if not self.options.verify_tls:
            parts.append("Zertifikat ungeprüft")
        return parts

    @property
    def title(self) -> str:
        if self.kind == KIND_TCP:
            return f"Port {self.target}"
        if self.kind == KIND_ICMP:
            return "Ping"
        return self.target + (f" ({'; '.join(self.conditions)})" if self.custom else "")


@dataclass(frozen=True)
class ProbeTarget:
    """Ein Ziel für Prometheus: was der Blackbox Exporter prüft, und die Labels dazu."""

    address: str
    module: str
    server: str
    server_id: int
    check: str
    name: str
    """Anzeige der Prüfung, z. B. „Port 443“; mit ``server`` und ``check`` eindeutig."""
    parent: str = ""
    team: str = ""
    """Sachgebiet des Servers (seit 3.44.0), als Label ``sachgebiet``."""
    tenants: str = ""
    """Mandanten des Servers als ``|A|B|`` (seit 3.44.0), als Label ``mandanten``."""


def _resolve(host: str) -> list[str]:
    # Über dnslookup: dieselbe Auflösung wie im übrigen Portal, in Tests ohne echtes DNS.
    return list(dnslookup._resolve(host))


def clean_check(kind: str, target: str, keyword: str) -> tuple[str, str, str]:
    """Eingabe prüfen und in die gespeicherte Form bringen."""
    kind = kind.strip().lower()
    target = target.strip()
    keyword = " ".join(keyword.split())
    if kind == KIND_ICMP:
        return kind, "", ""
    if kind == KIND_TCP:
        if not (target.isascii() and target.isdigit() and 1 <= int(target) <= 65535):
            raise CheckError("Port: eine Zahl von 1 bis 65535")
        return kind, str(int(target)), ""
    if kind == KIND_HTTP:
        if len(target) > MAX_URL_LENGTH:
            raise CheckError(f"Adresse: höchstens {MAX_URL_LENGTH} Zeichen")
        try:
            parts = urlsplit(target)
            port = parts.port
        except ValueError:
            raise CheckError("Adresse: nicht lesbar") from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise CheckError("Adresse: mit http:// oder https:// und einem Namen")
        if parts.username or parts.password:
            raise CheckError("Adresse: ohne Benutzer und Passwort")
        if any(ord(ch) < 33 for ch in target) or port == 0:
            raise CheckError("Adresse: ohne Leerzeichen und Steuerzeichen")
        if len(keyword) > MAX_KEYWORD_LENGTH:
            raise CheckError(f"Suchwort: höchstens {MAX_KEYWORD_LENGTH} Zeichen")
        return kind, target, keyword
    raise CheckError("Art: Port, HTTP(S) oder Ping")


def clean_status_codes(text: str) -> str:
    """Erwartete Statuscodes in gespeicherter Form: „200,401“; „2xx“ allein wird leer."""
    tokens = [token for token in re.split(r"[\s,;]+", text.strip().lower()) if token]
    if len(tokens) > MAX_STATUS_ENTRIES:
        raise CheckError(f"Statuscodes: höchstens {MAX_STATUS_ENTRIES}")
    found: list[str] = []
    for token in tokens:
        if not _STATUS_TOKEN.fullmatch(token):
            raise CheckError("Statuscodes: dreistellig wie 200 oder als Klasse wie 2xx")
        if token not in found:
            found.append(token)
    return "" if found in ([], [STATUS_DEFAULT]) else ",".join(found)


def expand_status_codes(codes: str) -> list[int]:
    """Alle Codes einzeln, wie der Blackbox Exporter sie erwartet (``valid_status_codes``)."""
    result: list[int] = []
    for token in (codes or STATUS_DEFAULT).split(","):
        if token.endswith("xx"):
            base = int(token[0]) * 100
            result.extend(range(base, base + 100))
        else:
            result.append(int(token))
    return sorted(set(result))


def status_matches(status: int, codes: str) -> bool:
    return status in expand_status_codes(codes)


def clean_options(kind: str, keyword: str, options: HttpOptions) -> HttpOptions:
    """Weitere Bedingungen prüfen; außer bei HTTP gibt es keine."""
    if kind.strip().lower() != KIND_HTTP:
        return HttpOptions()
    absent = " ".join(options.absent.split())
    if len(absent) > MAX_KEYWORD_LENGTH:
        raise CheckError(f"Text, der fehlen muss: höchstens {MAX_KEYWORD_LENGTH} Zeichen")
    if absent and absent == " ".join(keyword.split()):
        raise CheckError("Derselbe Text kann nicht zugleich vorkommen und fehlen müssen")
    return HttpOptions(
        clean_status_codes(options.status_codes),
        absent,
        options.follow_redirects,
        options.verify_tls,
    )


def host_allowed(host: str, networks: Iterable[str], resolve: Resolver = _resolve) -> bool:
    """Ob der Name (oder die Adresse) nur auf erlaubte Adressen zeigt."""
    networks = tuple(networks)
    try:
        ipaddress.ip_address(host.strip("[]"))
        addresses = [host.strip("[]")]
    except ValueError:
        try:
            addresses = resolve(host)
        except (OSError, UnicodeError):
            return False
    return bool(addresses) and all(allowed(address, networks) for address in addresses)


class ProbeRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    @staticmethod
    def _check(row: sqlite3.Row) -> Check:
        options = HttpOptions(
            row["status_codes"],
            row["absent"],
            not row["no_redirects"],
            not row["skip_tls"],
        )
        return Check(
            row["id"], row["system_id"], row["kind"], row["target"], row["keyword"], options
        )

    def get(self, system_id: int, check_id: int) -> Check | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM system_checks WHERE id = ? AND system_id = ?",
                (check_id, system_id),
            ).fetchone()
        return self._check(row) if row is not None else None

    def for_system(self, system_id: int) -> list[Check]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM system_checks WHERE system_id = ? ORDER BY kind, target",
                (system_id,),
            ).fetchall()
        return [self._check(row) for row in rows]

    def all(self) -> list[Check]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM system_checks ORDER BY system_id, id").fetchall()
        return [self._check(row) for row in rows]

    def add(
        self,
        system_id: int,
        kind: str,
        target: str,
        keyword: str = "",
        options: HttpOptions | None = None,
    ) -> Check:
        options = clean_options(kind, keyword, options or HttpOptions())
        kind, target, keyword = clean_check(kind, target, keyword)
        with self._db.transaction() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM system_checks WHERE system_id = ?", (system_id,)
            ).fetchone()[0]
            if count >= MAX_CHECKS_PER_SYSTEM:
                raise CheckError(f"Höchstens {MAX_CHECKS_PER_SYSTEM} Prüfungen je Server")
            try:
                cursor = conn.execute(
                    "INSERT INTO system_checks (system_id, kind, target, keyword, created_at,"
                    " status_codes, absent, no_redirects, skip_tls)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        system_id,
                        kind,
                        target,
                        keyword,
                        to_db_timestamp(utc_now()),
                        options.status_codes,
                        options.absent,
                        int(not options.follow_redirects),
                        int(not options.verify_tls),
                    ),
                )
            except sqlite3.IntegrityError:
                raise CheckError("Diese Prüfung gibt es an dem Server schon") from None
            return Check(int(cursor.lastrowid or 0), system_id, kind, target, keyword, options)

    def delete(self, system_id: int, check_id: int) -> Check | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM system_checks WHERE id = ? AND system_id = ?",
                (check_id, system_id),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM system_checks WHERE id = ?", (check_id,))
        return self._check(row)

    def methods(self) -> dict[int, str]:
        """Weg der letzten Abfrage je System (winrm, ssh); bestimmt den Port des Heartbeats."""
        with self._db.connect() as conn:
            return {
                row["id"]: row["inv_method"]
                for row in conn.execute("SELECT id, inv_method FROM systems WHERE inv_method <> ''")
            }

    def parents(self) -> dict[int, int]:
        """System -> System, von dem es abhängt (für die Unterdrückung)."""
        with self._db.connect() as conn:
            return {
                row["id"]: row["parent_id"]
                for row in conn.execute(
                    "SELECT id, parent_id FROM systems WHERE parent_id IS NOT NULL"
                )
            }

    def chain_names(self) -> dict[int, str]:
        """Seit 3.67.0: Namen aller Server, die in einer Abhängigkeit stehen."""
        with self._db.connect() as conn:
            return {
                row["id"]: row["name"]
                for row in conn.execute(
                    "SELECT id, name FROM systems WHERE parent_id IS NOT NULL"
                    " OR id IN (SELECT parent_id FROM systems WHERE parent_id IS NOT NULL)"
                )
            }

    def set_parent(self, system_id: int, parent_id: int | None) -> None:
        if parent_id == system_id:
            raise CheckError("Ein Server kann nicht von sich selbst abhängen")
        with self._db.transaction() as conn:
            if parent_id is not None:
                # Kein Kreis: Der gewählte Server darf nicht selbst (über andere) von diesem
                # abhängen.
                seen, current = {system_id}, parent_id
                while current is not None:
                    if current in seen:
                        raise CheckError("Die Abhängigkeit ergäbe einen Kreis")
                    seen.add(current)
                    row = conn.execute(
                        "SELECT parent_id FROM systems WHERE id = ?", (current,)
                    ).fetchone()
                    if row is None:
                        raise CheckError("Server nicht gefunden")
                    current = row["parent_id"]
            conn.execute("UPDATE systems SET parent_id = ? WHERE id = ?", (parent_id, system_id))


def module_name(check: Check) -> str:
    """Modul des Blackbox Exporters; HTTP mit eigener Bedingung bekommt ein eigenes."""
    if check.kind == KIND_TCP:
        return MODULE_TCP
    if check.kind == KIND_ICMP:
        return MODULE_ICMP
    # Name aus 3.9.0 beibehalten: Er steckt im Label module der Messreihen.
    return f"http_keyword_{check.id}" if check.custom else MODULE_HTTP


def blackbox_modules(checks: Sequence[Check]) -> dict[str, object]:
    """Inhalt von ``blackbox.yml``."""
    http = {"preferred_ip_protocol": "ip4", "ip_protocol_fallback": True}
    modules: dict[str, object] = {
        MODULE_TCP: {"prober": "tcp", "timeout": "5s", "tcp": dict(http)},
        MODULE_ICMP: {"prober": "icmp", "timeout": "5s", "icmp": dict(http)},
        MODULE_HTTP: {"prober": "http", "timeout": "10s", "http": dict(http)},
    }
    for check in checks:
        if not check.custom:
            continue
        options = check.options
        config: dict[str, object] = dict(http)
        # Texte wörtlich, nicht als Muster: Sonderzeichen sind maskiert.
        if check.keyword:
            config["fail_if_body_not_matches_regexp"] = [_literal(check.keyword)]
        if options.absent:
            config["fail_if_body_matches_regexp"] = [_literal(options.absent)]
        if options.status_codes:
            config["valid_status_codes"] = expand_status_codes(options.status_codes)
        if not options.follow_redirects:
            config["follow_redirects"] = False
        if not options.verify_tls:
            config["tls_config"] = {"insecure_skip_verify": True}
        modules[module_name(check)] = {"prober": "http", "timeout": "10s", "http": config}
    return {"modules": modules}


def _literal(text: str) -> str:
    special = set("\\.+*?()|[]{}^$")
    return "".join("\\" + ch if ch in special else ch for ch in text)


def probe_targets(
    systems: Sequence[object],
    checks: Sequence[Check],
    parents: dict[int, int],
    *,
    methods: dict[int, str],
    winrm_port: int,
    ssh_port: int,
    networks: Iterable[str],
    resolve: Resolver = _resolve,
    tags: Mapping[int, object] | None = None,
) -> list[ProbeTarget]:
    """Ziele aller Server mit „automatisch“: Heartbeat immer, dazu die eingetragenen Prüfungen.

    Ein Server, dessen gemeldete Adressen nicht alle erlaubt sind, bekommt keine Ziele; ohne
    gemeldete Adresse entscheidet die Namensauflösung. HTTP-Adressen prüft das Portal einzeln.
    """
    networks = tuple(networks)
    by_id = {system.id: system for system in systems}  # type: ignore[attr-defined]
    by_system: dict[int, list[Check]] = {}
    for check in checks:
        by_system.setdefault(check.system_id, []).append(check)
    hosts: dict[str, bool] = {}

    def host_ok(host: str) -> bool:
        if host not in hosts:
            hosts[host] = host_allowed(host, networks, resolve)
        return hosts[host]

    targets: list[ProbeTarget] = []
    for system in systems:
        if system.inventory != INVENTORY_AUTO:  # type: ignore[attr-defined]
            continue
        name: str = system.name  # type: ignore[attr-defined]
        known = [a.ip for a in system.addresses]  # type: ignore[attr-defined]
        reachable = all(allowed(ip, networks) for ip in known) if known else host_ok(name)
        if not reachable:
            continue
        parent = by_id.get(parents.get(system.id, 0))  # type: ignore[attr-defined]
        tag = (tags or {}).get(system.id)  # type: ignore[attr-defined]
        common = {
            "server": name,
            "server_id": system.id,  # type: ignore[attr-defined]
            "parent": parent.name if parent is not None else "",  # type: ignore[attr-defined]
            "team": getattr(tag, "team", ""),
            "tenants": label_list(getattr(tag, "tenants", ())),
        }
        method = methods.get(system.id, "")  # type: ignore[attr-defined]
        port = ssh_port if method == METHOD_SSH else winrm_port
        targets.append(
            ProbeTarget(
                f"{name}:{port}", MODULE_TCP, check=CHECK_HEARTBEAT, name=f"Port {port}", **common
            )
        )
        for check in by_system.get(system.id, []):  # type: ignore[attr-defined]
            if check.kind == KIND_TCP:
                targets.append(
                    ProbeTarget(
                        f"{name}:{check.target}",
                        MODULE_TCP,
                        check=CHECK_PORT,
                        name=f"Port {check.target}",
                        **common,
                    )
                )
            elif check.kind == KIND_ICMP:
                targets.append(
                    ProbeTarget(name, MODULE_ICMP, check=CHECK_PING, name="Ping", **common)
                )
            elif check.kind == KIND_HTTP:
                host = urlsplit(check.target).hostname or ""
                if host_ok(host):
                    targets.append(
                        ProbeTarget(
                            check.target,
                            module_name(check),
                            check=CHECK_HTTP,
                            name=check.target,
                            **common,
                        )
                    )
    return targets


def file_sd(targets: Sequence[ProbeTarget]) -> list[dict[str, object]]:
    """Inhalt der Zieldatei für Prometheus (``file_sd_configs``)."""
    entries: list[dict[str, object]] = []
    for target in targets:
        labels = {
            "module": target.module,
            "server": target.server,
            "server_id": str(target.server_id),
            "check": target.check,
            "probe": target.name,
        }
        if target.parent:
            labels["parent"] = target.parent
        if target.team:
            labels["sachgebiet"] = target.team
        if target.tenants:
            labels["mandanten"] = target.tenants
        entries.append({"targets": [target.address], "labels": labels})
    return entries
