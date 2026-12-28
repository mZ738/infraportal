"""Einmaliger Import: Produkte und Umgebung der Server aus einer CSV ergänzen (seit 3.35.0).

Die CSV hat je Zeile einen Server (mehrere Zeilen je Server sind erlaubt) und je eine Spalte für
Server, Produkt, Umgebung und Domäne. Die Server dürfen mit Kurznamen darin stehen, im Portal
steht der vollständige Name.

Die Vorgaben der Spaltennamen (:class:`Columns`) sind die Namen der Felder im Portal, wie sie
auch in dessen Exporten stehen; jede Quelle mit anderen Namen nennt sie über die Schalter des
Befehls.

Regeln:

- Es wird nur ergänzt: Ein Feld, in dem am Server schon etwas steht, bleibt.
- Kurzname: Trifft er genau einen Server (erster Teil des Namens, ohne Groß- und
  Kleinschreibung), gilt der. Bei mehreren entscheidet die Domäne aus der CSV (Kurzname + „.“ +
  Domäne); sonst wird der Server übersprungen und gemeldet.
- Mehrere Zeilen je Server: Produkte werden zu einer Liste ohne Doppelte. Nennen die Zeilen
  verschiedene Umgebungen, bleibt die Umgebung leer und wird gemeldet.
- Angelegt wird nichts: Was das Portal nicht kennt, steht im Bericht.

Der Befehl ``import-server-fields`` zeigt zuerst nur, was er täte; geschrieben wird mit ``--apply``.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .. import csvexport
from ..db import Database, to_db_timestamp, utc_now
from ..lists import normalize_list
from .validation import normalize_single_line

FIELD_PRODUCTS = "products"
FIELD_ENVIRONMENT = "environment"
FIELD_TITLES = {FIELD_PRODUCTS: "Produkte", FIELD_ENVIRONMENT: "Umgebung"}

ACTION_SET = "ergänzt"
ACTION_KEPT = "bleibt"
ACTION_EMPTY = "nichts in der CSV"
ACTION_CONFLICT = "übersprungen"
ACTION_UNKNOWN = "nicht gefunden"
ACTION_AMBIGUOUS = "mehrdeutig"
ACTION_NO_RECORD = "ohne Stammdaten"
ACTION_INVALID = "ungültig"

MAX_ROWS = 2_000_000
"""Obergrenze der Zeilen; ein Export mit einer Zeile je Fund ist groß, aber nicht beliebig."""


class CsvFormatError(ValueError):
    """Die CSV passt nicht; der Text sagt, was fehlt."""


@dataclass(frozen=True)
class Columns:
    server: str = "Server"
    products: str = "Produkte"
    environment: str = "Umgebung"
    domain: str = "Domäne"


@dataclass
class Source:
    """Was die CSV zu einem Server sagt, über alle seine Zeilen."""

    name: str
    rows: int = 0
    products: list[str] = field(default_factory=list)
    environments: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Decision:
    """Eine Zeile des Berichts: ein Feld eines Servers oder ein nicht zugeordneter Server."""

    source: str
    server: str
    field: str
    action: str
    value: str = ""
    reason: str = ""
    server_id: int | None = None

    @property
    def writes(self) -> bool:
        return self.action == ACTION_SET


def _add(values: list[str], value: str) -> None:
    cleaned = " ".join(value.split())
    if cleaned and cleaned.casefold() not in {known.casefold() for known in values}:
        values.append(cleaned)


def decode(raw: bytes) -> str:
    """UTF-8 (mit oder ohne BOM), sonst Windows-1252, wie Excel ohne Angabe speichert."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def read_sources(text: str, columns: Columns = Columns()) -> list[Source]:
    """Die CSV je Server zusammengefasst, in der Reihenfolge des ersten Vorkommens."""
    first = text.split("\n", 1)[0]
    delimiter = ";" if first.count(";") > first.count(",") else ","
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = [name.strip() for name in reader.fieldnames or []]
    missing = [
        name
        for name in (columns.server, columns.products, columns.environment)
        if name not in header
    ]
    if missing:
        raise CsvFormatError(
            f"Spalte fehlt: {', '.join(missing)}. Gefunden: {', '.join(header) or 'keine'}"
        )
    reader.fieldnames = header
    found: dict[str, Source] = {}
    for count, row in enumerate(reader, start=1):
        if count > MAX_ROWS:
            raise CsvFormatError(f"Mehr als {MAX_ROWS} Zeilen")
        name = (row.get(columns.server) or "").strip().rstrip(".")
        if not name:
            continue
        source = found.setdefault(name.casefold(), Source(name))
        source.rows += 1
        # Eine Zelle ist ein Eintrag; steht darin eine Liste, trennt normalize_list sie später.
        _add(source.products, row.get(columns.products) or "")
        _add(source.environments, row.get(columns.environment) or "")
        _add(source.domains, (row.get(columns.domain) or "").strip(". "))
    return list(found.values())


@dataclass(frozen=True)
class _Server:
    id: int
    name: str
    products: str
    environment: str


def _match(
    source: Source, servers: list[_Server], by_short: dict[str, list[_Server]]
) -> tuple[_Server | None, str]:
    """Der Server im Portal zu einem Namen der CSV; sonst ``None`` und der Grund."""
    wanted = source.name.casefold()
    exact = [server for server in servers if server.name.casefold() == wanted]
    if exact:
        return exact[0], ""
    candidates = by_short.get(wanted.split(".", 1)[0], []) if "." not in wanted else []
    if len(candidates) == 1:
        return candidates[0], ""
    if not candidates:
        return None, ""
    with_domain = [
        server
        for server in candidates
        if any(
            server.name.casefold() == f"{wanted}.{domain.casefold()}" for domain in source.domains
        )
    ]
    if len(with_domain) == 1:
        return with_domain[0], ""
    names = ", ".join(sorted(server.name for server in candidates))
    return None, f"Kurzname passt auf {len(candidates)} Server: {names}"


def _field_decision(source: Source, server: _Server, name: str) -> Decision:
    current = server.products if name == FIELD_PRODUCTS else server.environment
    base = {"source": source.name, "server": server.name, "field": name, "server_id": server.id}
    offered = source.products if name == FIELD_PRODUCTS else source.environments
    if current.strip():
        return Decision(**base, action=ACTION_KEPT, value=current, reason="schon gepflegt")
    if not offered:
        return Decision(**base, action=ACTION_EMPTY)
    try:
        if name == FIELD_PRODUCTS:
            value = normalize_list(", ".join(offered), FIELD_TITLES[name])
        elif len(offered) > 1:
            return Decision(
                **base,
                action=ACTION_CONFLICT,
                reason="verschiedene Werte in der CSV: " + " | ".join(offered),
            )
        else:
            value = normalize_single_line(offered[0], FIELD_TITLES[name])
    except ValueError as exc:
        return Decision(**base, action=ACTION_INVALID, reason=str(exc))
    return Decision(**base, action=ACTION_SET, value=value)


def plan(database: Database, sources: Iterable[Source]) -> list[Decision]:
    """Was der Import täte; liest nur."""
    with database.read_snapshot() as conn:
        servers = [
            _Server(row["id"], row["name"], row["products"], row["environment"])
            for row in conn.execute("SELECT id, name, products, environment FROM servers")
        ]
        system_names = [row["name"] for row in conn.execute("SELECT name FROM systems")]
    by_short: dict[str, list[_Server]] = {}
    for server in servers:
        by_short.setdefault(server.name.casefold().split(".", 1)[0], []).append(server)
    with_record = {server.name.casefold() for server in servers}
    # Systeme, die nur gemeldet haben, haben keine Stammdaten: weder Produkte noch Umgebung.
    bare_short: dict[str, list[str]] = {}
    for name in system_names:
        if name.casefold() not in with_record:
            bare_short.setdefault(name.casefold().split(".", 1)[0], []).append(name)
    decisions: list[Decision] = []
    for source in sources:
        server, reason = _match(source, servers, by_short)
        if server is not None:
            decisions.append(_field_decision(source, server, FIELD_PRODUCTS))
            decisions.append(_field_decision(source, server, FIELD_ENVIRONMENT))
            continue
        if reason:
            decisions.append(Decision(source.name, "", "", ACTION_AMBIGUOUS, reason=reason))
            continue
        bare = bare_short.get(source.name.casefold().split(".", 1)[0], [])
        if bare:
            decisions.append(
                Decision(
                    source.name,
                    ", ".join(sorted(bare)),
                    "",
                    ACTION_NO_RECORD,
                    reason="in Server / Systeme bekannt, aber noch ohne Stammdaten (Bearbeiten: "
                    "IP-Adresse eintragen); danach den Import wiederholen",
                )
            )
        else:
            decisions.append(Decision(source.name, "", "", ACTION_UNKNOWN))
    return decisions


def apply(database: Database, decisions: Iterable[Decision]) -> int:
    """Schreibt die Ergänzungen in einer Transaktion; liefert die Zahl der geänderten Server.

    Jede Änderung prüft noch einmal, dass das Feld leer ist: Was zwischen Vorschau und Schreiben
    jemand im Portal eingetragen hat, bleibt.
    """
    changed: set[int] = set()
    now = to_db_timestamp(utc_now())
    with database.transaction() as conn:
        for decision in decisions:
            if not decision.writes or decision.server_id is None:
                continue
            column = FIELD_PRODUCTS if decision.field == FIELD_PRODUCTS else FIELD_ENVIRONMENT
            cursor = conn.execute(
                f"UPDATE servers SET {column} = ?, updated_at = ?"  # noqa: S608 - feste Spalte
                f" WHERE id = ? AND TRIM({column}) = ''",
                (decision.value, now, decision.server_id),
            )
            if cursor.rowcount:
                changed.add(decision.server_id)
    return len(changed)


def summary(decisions: list[Decision]) -> list[str]:
    """Zahlen für die Ausgabe, je Feld und für die nicht zugeordneten Server."""
    lines = []
    matched = {d.server_id for d in decisions if d.server_id is not None}
    lines.append(f"Server in der CSV: {len({d.source.casefold() for d in decisions})}")
    lines.append(f"davon im Portal gefunden: {len(matched)}")
    for name, title in FIELD_TITLES.items():
        own = [d for d in decisions if d.field == name]
        counts = {
            action: sum(1 for d in own if d.action == action)
            for action in (ACTION_SET, ACTION_KEPT, ACTION_EMPTY, ACTION_CONFLICT, ACTION_INVALID)
        }
        lines.append(
            f"{title}: {counts[ACTION_SET]} ergänzen, {counts[ACTION_KEPT]} schon gepflegt, "
            f"{counts[ACTION_EMPTY]} ohne Wert in der CSV, {counts[ACTION_CONFLICT]} mit "
            f"verschiedenen Werten übersprungen, {counts[ACTION_INVALID]} ungültig"
        )
    for action, title in (
        (ACTION_UNKNOWN, "Nicht im Portal"),
        (ACTION_NO_RECORD, "Im Portal ohne Stammdaten"),
        (ACTION_AMBIGUOUS, "Kurzname mehrdeutig"),
    ):
        lines.append(f"{title}: {sum(1 for d in decisions if d.action == action)}")
    return lines


def distinct_values(decisions: list[Decision], name: str) -> list[tuple[str, int]]:
    """Werte, die ergänzt würden, mit der Zahl der Server: zum Prüfen der Schreibweisen."""
    counts: dict[str, int] = {}
    for decision in decisions:
        if decision.field == name and decision.writes:
            items = decision.value.split(", ") if name == FIELD_PRODUCTS else [decision.value]
            for item in items:
                counts[item] = counts.get(item, 0) + 1
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].casefold()))


def write_report(path: Path, decisions: list[Decision]) -> None:
    """Alle Entscheidungen als CSV für Excel (Semikolon, UTF-8 mit BOM).

    Über ``csvexport`` wie jeder Export des Portals: Die Werte stammen aus einer fremden CSV;
    was Excel als Formel läse, bekommt ein Apostroph voran (bis 4.11.0 nicht)."""
    text = csvexport.render(
        ["Server (CSV)", "Server (Portal)", "Feld", "Ergebnis", "Wert", "Grund"],
        (
            [d.source, d.server, FIELD_TITLES.get(d.field, ""), d.action, d.value, d.reason]
            for d in decisions
        ),
    )
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)
