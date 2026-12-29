"""Erzeugt die Grafana-Dashboards des Portals (portal-*.json).

Seit 3.38.0 liegen sie im Paket unter src/infraportal/monitoring/dashboards: Das Portal legt sie
selbst in den Ordner, den das mitgelieferte Grafana beobachtet, und liefert sie so mit jedem
Update aus. Das Windows-Paket bringt sie zusätzlich im Ordner grafana mit.

Aufruf: python deploy/grafana/erzeugen.py            schreibt die Dateien neu
        python deploy/grafana/erzeugen.py --check    prüft nur, ob sie zum Skript passen

Seit 3.4.0 lesen die Dashboards das Prometheus des Portals (Datenquelle „Prometheus“), nicht
mehr die API über das Plugin Infinity. Alle Angaben, auch die der Tabellen, kommen aus den
Reihen ``portal_*`` und ``ALERTS``. In der Datenquelle stehen Adresse und Anmeldung; die
Dashboards nennen nur Abfragen und passen deshalb zu jedem Portal. Einrichtung: README.md.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "src" / "infraportal" / "monitoring" / "dashboards"
DATASOURCE = {"type": "prometheus", "uid": "${datasource}"}
DATASOURCE_UID = "infrastruktur-portal"
DATASOURCE_NAME = "Infrastruktur-Portal"
"""Datenquelle aus datenquelle.yaml; die Auswahl „Portal“ steht zuerst auf ihr (seit 3.38.0)."""
TAG = "infrastruktur-portal"

GREEN, YELLOW, ORANGE, RED, BLUE, NEUTRAL = "green", "yellow", "orange", "red", "blue", "text"
ZERO_GOOD = [(None, GREEN), (1, RED)]
ZERO_GOOD_WARN = [(None, GREEN), (1, ORANGE)]
PLAIN = [(None, NEUTRAL)]
DAY = 86400

SERVERS = 'server=~"$server"'
"""Filter der Auswahl „Server“ oben im Dashboard."""
FIRING = 'ALERTS{alertstate="firing",source="portal",alertname!="Watchdog"}'
"""Alarme, die das Portal als Regel angelegt hat und die gerade anstehen. Ohne „Watchdog“: Der
steht immer an und zeigt nur, dass die Regeln laufen (eigene Kachel im Dashboard „Alarme“)."""
HIDE = ("Time", "__name__", "instance", "job", "source", "alertstate")
"""Spalten, die Prometheus mitliefert und die in keiner Tabelle etwas sagen."""


def steps(pairs: list[tuple[float | None, str]]) -> dict:
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in pairs]}


def instant(expr: str, ref: str = "A") -> dict:
    """Abfrage auf den aktuellen Wert, als Tabelle (eine Zeile je Reihe, Labels als Spalten)."""
    return {
        "refId": ref,
        "datasource": DATASOURCE,
        "editorMode": "code",
        "expr": expr,
        "instant": True,
        "range": False,
        "format": "table",
        "legendFormat": "__auto",
    }


def ranged(expr: str, legend: str, ref: str = "A") -> dict:
    """Abfrage über den Zeitraum des Dashboards, für Verläufe."""
    return {
        "refId": ref,
        "datasource": DATASOURCE,
        "editorMode": "code",
        "expr": expr,
        "instant": False,
        "range": True,
        "format": "time_series",
        "legendFormat": legend,
    }


def panel(kind: str, title: str, grid: tuple[int, int, int, int], **extra: object) -> dict:
    x, y, w, h = grid
    return {
        "type": kind,
        "title": title,
        "datasource": DATASOURCE,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        **extra,
    }


def row(title: str, y: int) -> dict:
    return {
        "type": "row",
        "title": title,
        "collapsed": False,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
        "panels": [],
    }


def stat(
    title: str,
    expr: str,
    grid: tuple[int, int, int, int],
    thresholds: list[tuple[float | None, str]],
    description: str,
    unit: str = "none",
    decimals: int | None = None,
) -> dict:
    """Eine Kennzahl. ``or vector(0)`` in der Abfrage macht aus „keine Reihe“ eine Null.
    ``decimals`` legt die Nachkommastellen fest; ohne Angabe wählt Grafana sie selbst."""
    target = instant(expr)
    target["format"] = "time_series"
    defaults: dict[str, object] = {"thresholds": steps(thresholds), "noValue": "-", "unit": unit}
    if decimals is not None:
        defaults["decimals"] = decimals
    return panel(
        "stat",
        title,
        grid,
        description=description,
        targets=[target],
        fieldConfig={"defaults": defaults, "overrides": []},
        options={
            "colorMode": "value",
            "graphMode": "none",
            "justifyMode": "center",
            "textMode": "value",
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
        },
    )


def count(expr: str) -> str:
    return f"count({expr}) or vector(0)"


def total(expr: str) -> str:
    return f"sum({expr}) or vector(0)"


def override(name: str, **properties: object) -> dict:
    """Eigenschaften einer Spalte. ``custom={…}`` wird zu ``custom.<Name>`` je Eintrag: So
    verlangt es Grafana; als ein Wert ``custom`` blieb die Angabe ohne Wirkung
    (Hilfsspalten sichtbar, Zellen ohne Farbe)."""
    flat: dict[str, object] = {}
    for key, value in properties.items():
        if key == "custom" and isinstance(value, dict):
            flat.update({f"custom.{inner}": content for inner, content in value.items()})
        else:
            flat[key] = value
    return {
        "matcher": {"id": "byName", "options": name},
        "properties": [{"id": key, "value": value} for key, value in flat.items()],
    }


def mapping(values: dict[str, tuple[str, str]]) -> list[dict]:
    """Wert → (Anzeige, Farbe)."""
    return [
        {
            "type": "value",
            "options": {
                key: {"text": text, "color": color, "index": i}
                for i, (key, (text, color)) in enumerate(values.items())
            },
        }
    ]


COLOR_CELL = {"type": "color-text"}
YES_NO = mapping({"0": ("nein", GREEN), "1": ("ja", ORANGE)})
MATURITY_LEVEL = mapping({"1": ("schwach", RED), "2": ("mittel", ORANGE), "3": ("gut", GREEN)})
SERVER_LINK = [
    {
        "title": "Im Portal öffnen",
        "url": "${portal}/systems/systems/${__data.fields.server_id}",
        "targetBlank": True,
    }
]


def table(
    title: str,
    grid: tuple[int, int, int, int],
    targets: list[dict],
    columns: list[tuple[str, str]],
    description: str,
    overrides: list[dict] | None = None,
    sort: tuple[str, bool] | None = None,
) -> dict:
    """Tabelle aus einer oder mehreren Abfragen auf den aktuellen Wert.

    ``columns`` nennt (Feld, Überschrift) in der Reihenfolge der Anzeige; alle anderen Felder
    sind ausgeblendet. Mehrere Abfragen werden über ihre gemeinsamen Labels zu einer Zeile
    zusammengeführt; ihre Werte heißen dann ``Value #A``, ``Value #B`` …, bei einer Abfrage
    ``Value``.
    """
    shown = [field for field, _ in columns]
    transformations: list[dict] = []
    if len(targets) > 1:
        transformations.append({"id": "merge", "options": {}})
    transformations.append(
        {
            "id": "organize",
            "options": {
                "excludeByName": {name: True for name in HIDE if name not in shown},
                "includeByName": {},
                "indexByName": {field: index for index, field in enumerate(shown)},
                "renameByName": {field: heading for field, heading in columns if field != heading},
            },
        }
    )
    # Nur die genannten Spalten: Was eine Abfrage sonst an Labels mitbringt, bleibt weg.
    transformations.append(
        {
            "id": "filterFieldsByName",
            "options": {"include": {"names": [heading for _, heading in columns]}},
        }
    )
    options: dict[str, object] = {"showHeader": True, "cellHeight": "sm"}
    if sort:
        options["sortBy"] = [{"displayName": sort[0], "desc": sort[1]}]
    return panel(
        "table",
        title,
        grid,
        description=description,
        targets=targets,
        transformations=transformations,
        fieldConfig={
            "defaults": {
                "custom": {"align": "auto", "filterable": True},
                "thresholds": steps(PLAIN),
                "noValue": "-",
            },
            "overrides": overrides or [],
        },
        options=options,
    )


def series(
    title: str,
    grid: tuple[int, int, int, int],
    targets: list[dict],
    description: str,
    unit: str = "none",
    stacked: bool = False,
    minimum: float | None = 0,
) -> dict:
    custom: dict[str, object] = {
        "drawStyle": "line",
        "lineWidth": 1,
        "fillOpacity": 20 if stacked else 0,
        "showPoints": "never",
        "spanNulls": 3600000,
    }
    if stacked:
        custom["stacking"] = {"mode": "normal", "group": "A"}
    defaults: dict[str, object] = {"custom": custom, "unit": unit, "decimals": 0}
    if minimum is not None:
        defaults["min"] = minimum
    return panel(
        "timeseries",
        title,
        grid,
        description=description,
        targets=targets,
        fieldConfig={"defaults": defaults, "overrides": []},
        options={
            "legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull"]},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    )


def dashboard(
    uid: str,
    title: str,
    description: str,
    panels: list[dict],
    *,
    server: bool = False,
    time: str = "now-30d",
    server_metric: str = "portal_system_info",
) -> dict:
    for number, item in enumerate(panels, 1):
        item["id"] = number
    variables: list[dict] = [
        {
            "name": "datasource",
            "label": "Portal",
            "description": "Prometheus des Portals (Datenquelle vom Typ Prometheus)",
            "type": "datasource",
            "query": "prometheus",
            # Ohne Filter auf den Namen (seit 3.4.2): Die Auswahl zeigt jede
            # Prometheus-Datenquelle von Grafana; die Datenquelle darf heißen, wie sie will.
            "regex": "",
            # Seit 3.38.0 vorgewählt: die Datenquelle aus datenquelle.yaml (uid
            # infrastruktur-portal). Gibt es sie nicht, wählt Grafana die Standard-Datenquelle.
            "current": {"text": DATASOURCE_NAME, "value": DATASOURCE_UID},
            "hide": 0,
            "includeAll": False,
            "multi": False,
            "refresh": 1,
        },
        {
            # Adresse des Portals für die Links in den Tabellen; aus BASE_URL, sonst leer.
            "name": "portal",
            "label": "Adresse des Portals",
            "type": "query",
            "datasource": DATASOURCE,
            "query": {"query": "label_values(portal_build_info, base_url)", "refId": "portal"},
            "definition": "label_values(portal_build_info, base_url)",
            "current": {},
            "hide": 2,
            "includeAll": False,
            "multi": False,
            "refresh": 1,
            "sort": 0,
        },
    ]
    if server:
        variables.append(
            {
                "name": "server",
                "label": "Server",
                "type": "query",
                "datasource": DATASOURCE,
                # Die Reihe, aus der die Namen kommen: sonst alle Server des Portals, im
                # Dashboard „Schwachstellen“ die Rechner aus dem Security Center.
                "query": {"query": f"label_values({server_metric}, server)", "refId": "server"},
                "definition": f"label_values({server_metric}, server)",
                "current": {"selected": True, "text": "All", "value": "$__all"},
                "hide": 0,
                "includeAll": True,
                "allValue": ".*",
                "multi": True,
                "refresh": 2,
                "sort": 1,
            }
        )
    return {
        "uid": uid,
        "title": title,
        "description": description,
        "tags": [TAG],
        "schemaVersion": 39,
        "version": 1,
        "editable": True,
        "graphTooltip": 1,
        "timezone": "browser",
        "refresh": "1m",
        "time": {"from": time, "to": "now"},
        "templating": {"list": variables},
        "annotations": {"list": []},
        "links": [
            {
                "type": "dashboards",
                "title": "Portal",
                "tags": [TAG],
                "asDropdown": False,
                "includeVars": True,
                "keepTime": True,
                "icon": "external link",
                "targetBlank": False,
            }
        ],
        "panels": panels,
    }


# --- Bausteine, die mehrere Dashboards nutzen ---------------------------------------------------

DAYS_LEFT = f"(portal_certificate_expiry_timestamp_seconds - time()) / {DAY}"
SEVERITY = mapping({"critical": ("kritisch", RED), "warning": ("Warnung", ORANGE)})


def alert_table(grid: tuple[int, int, int, int]) -> dict:
    return table(
        "Anstehende Alarme",
        grid,
        [instant(FIRING)],
        [
            ("severity", "Stufe"),
            ("alertname", "Alarm"),
            ("server", "Server"),
            ("task", "Aufgabe"),
            ("disk", "Laufwerk"),
            ("certificate", "Zertifikat"),
            ("endpoint", "Adresse"),
        ],
        "Alarme des Portals, die gerade anstehen. Quittieren und Wartung: Anwendung Monitoring.",
        overrides=[
            override("Stufe", mappings=SEVERITY, custom={"cellOptions": COLOR_CELL, "width": 110}),
        ],
        sort=("Stufe", False),
    )


# --- Übersicht ----------------------------------------------------------------------------------


def overview() -> dict:
    w = 4
    panels = [
        row("Was braucht Aufmerksamkeit", 0),
        stat(
            "Alarme kritisch",
            count(FIRING.replace("}", ',severity="critical"}')),
            (0, 1, w, 4),
            ZERO_GOOD,
            "Anstehende Alarme der Stufe kritisch.",
        ),
        stat(
            "Alarme Warnung",
            count(FIRING.replace("}", ',severity="warning"}')),
            (4, 1, w, 4),
            ZERO_GOOD_WARN,
            "Anstehende Alarme der Stufe Warnung.",
        ),
        stat(
            "Zertifikate abgelaufen",
            count("portal_certificate_expiry_timestamp_seconds < time()"),
            (8, 1, w, 4),
            ZERO_GOOD,
            "Aktive Zertifikate des Inventars, deren Ablauf vorbei ist.",
        ),
        stat(
            "Zertifikate: Ablauf in 30 Tagen",
            count(f"({DAYS_LEFT} >= 0) and ({DAYS_LEFT} <= 30)"),
            (12, 1, w, 4),
            ZERO_GOOD_WARN,
            "Aktive Zertifikate des Inventars, die in höchstens 30 Tagen ablaufen.",
        ),
        stat(
            "Adressen mit anderem Zertifikat",
            total("portal_endpoint_certificate_mismatch"),
            (16, 1, w, 4),
            ZERO_GOOD,
            "Überwachte Adressen, die ein anderes oder ein unbekanntes Zertifikat ausliefern.",
        ),
        stat(
            "Server",
            count("portal_system_info"),
            (20, 1, w, 4),
            PLAIN,
            "Server im Portal, auch solche ohne Inventarisierung.",
        ),
        stat(
            "Patchday fehlt",
            total("portal_system_patch_missing"),
            (0, 5, w, 4),
            ZERO_GOOD_WARN,
            "Server, denen der letzte Patchday fehlt.",
        ),
        stat(
            "Neustart ausstehend",
            total("portal_system_reboot_pending"),
            (4, 5, w, 4),
            ZERO_GOOD_WARN,
            "Server, die einen Neustart brauchen.",
        ),
        stat(
            "Laufwerke unter 10 % frei",
            count("portal_system_disk_free_ratio < 0.10"),
            (8, 5, w, 4),
            ZERO_GOOD,
            "Laufwerke mit weniger als 10 % freiem Platz.",
        ),
        stat(
            "Abfrage gescheitert",
            total("portal_system_inventory_failed"),
            (12, 5, w, 4),
            ZERO_GOOD_WARN,
            "Server auf „automatisch“, die das Portal zuletzt nicht abfragen konnte.",
        ),
        stat(
            "Meldung veraltet",
            total("portal_system_report_stale"),
            (16, 5, w, 4),
            ZERO_GOOD_WARN,
            "Server ohne Meldung oder Abfrage seit 7 Tagen.",
        ),
        stat(
            "Software-Updates",
            count("portal_software_update_available"),
            (20, 5, w, 4),
            PLAIN,
            "Funde: Auf einem Server ist eine ältere Version installiert als verfügbar.",
        ),
        row("Alarme", 9),
        alert_table((0, 10, 24, 9)),
        series(
            "Anstehende Alarme im Verlauf",
            (0, 19, 12, 8),
            [ranged(f"count by (severity) ({FIRING})", "{{severity}}")],
            "Zahl der anstehenden Alarme je Stufe.",
            stacked=True,
        ),
        series(
            "Befunde je Prüfung",
            (12, 19, 12, 8),
            [ranged("count by (check) (portal_system_finding)", "{{check}}")],
            "Server je Prüfung, die anschlägt (Dienst, Aufgabe, Defender, Zertifikat, Neustart).",
            stacked=True,
        ),
    ]
    return dashboard(
        "portal-uebersicht",
        "Portal: Übersicht",
        "Was im Infrastruktur-Portal Aufmerksamkeit braucht. Liest das Prometheus des Portals.",
        panels,
    )


# --- Zertifikate --------------------------------------------------------------------------------


def certificates() -> dict:
    by_cert = "certificate, certificate_id, status, team, systems, ticket"
    panels = [
        row("Inventar", 0),
        stat(
            "Abgelaufen",
            count("portal_certificate_expiry_timestamp_seconds < time()"),
            (0, 1, 6, 4),
            ZERO_GOOD,
            "Aktive Zertifikate, deren Ablauf vorbei ist.",
        ),
        stat(
            "Ablauf in 7 Tagen",
            count(f"({DAYS_LEFT} >= 0) and ({DAYS_LEFT} <= 7)"),
            (6, 1, 6, 4),
            ZERO_GOOD,
            "Aktive Zertifikate, die in höchstens 7 Tagen ablaufen.",
        ),
        stat(
            "Ablauf in 30 Tagen",
            count(f"({DAYS_LEFT} >= 0) and ({DAYS_LEFT} <= 30)"),
            (12, 1, 6, 4),
            ZERO_GOOD_WARN,
            "Aktive Zertifikate, die in höchstens 30 Tagen ablaufen.",
        ),
        stat(
            "Zertifikate",
            count("portal_certificate_expiry_timestamp_seconds"),
            (18, 1, 6, 4),
            PLAIN,
            "Aktive Zertifikate im Inventar (ohne archivierte und ausgenommene).",
        ),
        table(
            "Zertifikate nach Ablauf",
            (0, 5, 24, 12),
            [
                instant(f"max by ({by_cert}) ({DAYS_LEFT})", "A"),
                instant(
                    f"max by ({by_cert}) (portal_certificate_expiry_timestamp_seconds * 1000)", "B"
                ),
            ],
            [
                ("certificate", "Zertifikat"),
                ("Value #A", "Tage"),
                ("Value #B", "Ablauf"),
                ("status", "Status"),
                ("team", "Team"),
                ("systems", "Server / System"),
                ("ticket", "Ticket"),
                ("certificate_id", "certificate_id"),
            ],
            "Alle aktiven Zertifikate des Inventars, das nächste Ablaufdatum zuerst.",
            overrides=[
                override(
                    "Tage",
                    unit="none",
                    decimals=0,
                    thresholds=steps([(None, RED), (0, ORANGE), (30, GREEN)]),
                    custom={"cellOptions": COLOR_CELL, "width": 90},
                ),
                override("Ablauf", unit="dateTimeAsLocal", custom={"width": 190}),
                override(
                    "Zertifikat",
                    links=[
                        {
                            "title": "Im Portal öffnen",
                            "url": "${portal}/certmanager/certificates/"
                            "${__data.fields.certificate_id}",
                            "targetBlank": True,
                        }
                    ],
                ),
                override("certificate_id", custom={"hidden": True}),
            ],
            sort=("Tage", False),
        ),
        row("Überwachung der Adressen", 17),
        stat(
            "Anderes oder unbekanntes Zertifikat",
            total("portal_endpoint_certificate_mismatch"),
            (0, 18, 8, 4),
            ZERO_GOOD,
            "Adressen, die nicht das Zertifikat aus dem Inventar ausliefern.",
        ),
        stat(
            "Nicht erreichbar",
            count('portal_endpoint_info{status="unreachable"}'),
            (8, 18, 8, 4),
            ZERO_GOOD_WARN,
            "Adressen, die bei der letzten Prüfung nicht geantwortet haben.",
        ),
        stat(
            "Überwachte Adressen",
            count("portal_endpoint_info"),
            (16, 18, 8, 4),
            PLAIN,
            "Alle Ziele der Überwachung.",
        ),
        table(
            "Adressen",
            (0, 22, 24, 10),
            [
                instant("max by (endpoint, status, origin) (portal_endpoint_info)", "A"),
                instant(
                    "max by (endpoint) (portal_endpoint_served_expiry_timestamp_seconds * 1000)",
                    "B",
                ),
                instant(
                    "max by (endpoint) (portal_endpoint_last_check_timestamp_seconds * 1000)", "C"
                ),
            ],
            [
                ("endpoint", "Adresse"),
                ("status", "Status"),
                ("Value #B", "Ablauf des ausgelieferten Zertifikats"),
                ("Value #C", "Letzte Prüfung"),
                ("origin", "Herkunft"),
            ],
            "Was jede überwachte Adresse zuletzt ausgeliefert hat.",
            overrides=[
                override(
                    "Status",
                    mappings=mapping(
                        {
                            "ok": ("passt", GREEN),
                            "other": ("anderes Zertifikat", RED),
                            "unknown": ("nicht im Inventar", RED),
                            "unreachable": ("nicht erreichbar", ORANGE),
                            "blocked": ("Adresse nicht erlaubt", ORANGE),
                            "paused": ("pausiert", NEUTRAL),
                            "new": ("noch nicht geprüft", NEUTRAL),
                        }
                    ),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override("Ablauf des ausgelieferten Zertifikats", unit="dateTimeAsLocal"),
                override("Letzte Prüfung", unit="dateTimeAsLocal"),
                override(
                    "Herkunft",
                    mappings=mapping(
                        {"auto": ("aus DNS-Namen", NEUTRAL), "manual": ("von Hand", NEUTRAL)}
                    ),
                ),
            ],
            sort=("Status", False),
        ),
    ]
    return dashboard(
        "portal-zertifikate",
        "Portal: Zertifikate",
        "Was läuft wann ab, und liefern die Adressen das richtige Zertifikat aus?",
        panels,
    )


# --- Server -------------------------------------------------------------------------------------


def servers() -> dict:
    by_server = "server, server_id"
    by_disk = "server, server_id, disk"
    by_folder = "server, server_id, path"
    info = "server, server_id, os, build, patch, last_update, inventory"
    panels = [
        row("Server", 0),
        table(
            "Server",
            (0, 1, 24, 10),
            [
                instant(f"max by ({info}) (portal_system_info{{{SERVERS}}})", "A"),
                instant(
                    f"max by ({by_server}) ((time() - "
                    f"portal_system_boot_timestamp_seconds{{{SERVERS}}}) / {DAY})",
                    "B",
                ),
                instant(
                    f"max by ({by_server}) ((time() - "
                    f"portal_system_last_report_timestamp_seconds{{{SERVERS}}}) / {DAY})",
                    "C",
                ),
                instant(
                    f"min by ({by_server}) (portal_system_disk_free_ratio{{{SERVERS}}} * 100)", "D"
                ),
                instant(f"max by ({by_server}) (portal_system_patch_missing{{{SERVERS}}})", "E"),
                instant(f"max by ({by_server}) (portal_system_reboot_pending{{{SERVERS}}})", "F"),
            ],
            [
                ("server", "Server"),
                ("os", "Betriebssystem"),
                ("build", "Build"),
                ("patch", "Patch-Stand"),
                ("last_update", "Letztes Update"),
                ("Value #E", "Patch fehlt"),
                ("Value #F", "Neustart"),
                ("Value #B", "Läuft (Tage)"),
                ("Value #D", "Min. frei"),
                ("Value #C", "Meldung (Tage)"),
                ("inventory", "Inventarisierung"),
                ("server_id", "server_id"),
            ],
            "Zustand je Server. Ein Klick auf den Namen öffnet den Server im Portal.",
            overrides=[
                override("Server", links=SERVER_LINK),
                override("server_id", custom={"hidden": True}),
                # Feste, schmale Breiten für die Zahlenspalten: Sonst reicht der Platz nicht
                # für zwölf Spalten, und die letzte ist abgeschnitten.
                override(
                    "Patch fehlt",
                    mappings=YES_NO,
                    custom={"cellOptions": COLOR_CELL, "width": 110},
                ),
                override(
                    "Neustart", mappings=YES_NO, custom={"cellOptions": COLOR_CELL, "width": 100}
                ),
                override("Läuft (Tage)", decimals=0, custom={"width": 115}),
                override("Meldung (Tage)", decimals=1, custom={"width": 135}),
                override("Letztes Update", custom={"width": 130}),
                override("Build", custom={"width": 150}),
                override(
                    "Min. frei",
                    unit="percent",
                    decimals=0,
                    thresholds=steps([(None, RED), (5, ORANGE), (10, GREEN)]),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override(
                    "Inventarisierung",
                    mappings=mapping(
                        {
                            "auto": ("automatisch", NEUTRAL),
                            "extern": ("extern", NEUTRAL),
                            "none": ("keine", NEUTRAL),
                        }
                    ),
                ),
            ],
            sort=("Server", False),
        ),
        row("Speicherplatz", 11),
        table(
            "Laufwerke",
            (0, 12, 24, 9),
            [
                instant(
                    f"max by ({by_disk}) (portal_system_disk_free_ratio{{{SERVERS}}} * 100)", "A"
                ),
                instant(f"max by ({by_disk}) (portal_system_disk_free_bytes{{{SERVERS}}})", "B"),
                instant(f"max by ({by_disk}) (portal_system_disk_size_bytes{{{SERVERS}}})", "C"),
                instant(f"min by ({by_disk}) (portal_system_disk_forecast_days{{{SERVERS}}})", "D"),
                instant(
                    f"max by ({by_disk}) (portal_system_disk_growth_bytes_per_day{{{SERVERS}}})",
                    "E",
                ),
            ],
            [
                ("server", "Server"),
                ("disk", "Laufwerk"),
                ("Value #A", "Frei"),
                ("Value #B", "Frei (Größe)"),
                ("Value #C", "Größe"),
                ("Value #D", "Voll in (Tagen)"),
                ("Value #E", "Wachstum je Tag"),
                ("server_id", "server_id"),
            ],
            "Laufwerke aller gewählten Server. „Voll in“ fehlt, solange das Portal keine "
            "Prognose rechnen kann.",
            overrides=[
                override("Server", links=SERVER_LINK),
                override("server_id", custom={"hidden": True}),
                override(
                    "Frei",
                    unit="percent",
                    decimals=0,
                    thresholds=steps([(None, RED), (5, ORANGE), (10, GREEN)]),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override("Frei (Größe)", unit="bytes"),
                override("Größe", unit="bytes"),
                override("Voll in (Tagen)", decimals=0),
                override("Wachstum je Tag", unit="bytes"),
            ],
            sort=("Frei", False),
        ),
        series(
            "Freier Platz im Verlauf",
            (0, 21, 24, 9),
            [ranged(f"portal_system_disk_free_ratio{{{SERVERS}}} * 100", "{{server}} {{disk}}")],
            "Freier Anteil je Laufwerk über den gewählten Zeitraum.",
            unit="percent",
        ),
        row("Ordnergrößen", 30),
        table(
            "Ordner",
            (0, 31, 12, 9),
            [
                instant(
                    f"max by ({by_folder}) (portal_system_folder_size_bytes{{{SERVERS}}})", "A"
                ),
                instant(f"max by ({by_folder}) (portal_system_folder_files{{{SERVERS}}})", "B"),
                instant(f"max by ({by_folder}) (portal_system_folder_complete{{{SERVERS}}})", "C"),
            ],
            [
                ("server", "Server"),
                ("path", "Ordner"),
                ("Value #A", "Größe"),
                ("Value #B", "Dateien"),
                ("Value #C", "Vollständig"),
            ],
            "Gemessene Ordner je Server. „Mindestwert“: Die Zeit reichte nicht, oder ein "
            "Unterordner war nicht lesbar.",
            overrides=[
                override("Größe", unit="bytes"),
                override("Dateien", decimals=0),
                override(
                    "Vollständig",
                    mappings=mapping({"1": ("ja", GREEN), "0": ("Mindestwert", ORANGE)}),
                    custom={"cellOptions": COLOR_CELL},
                ),
            ],
            sort=("Größe", True),
        ),
        series(
            "Ordnergrößen im Verlauf",
            (12, 31, 12, 9),
            [ranged(f"portal_system_folder_size_bytes{{{SERVERS}}}", "{{server}} {{path}}")],
            "Größe der gemessenen Ordner über den gewählten Zeitraum.",
            unit="bytes",
        ),
        row("Befunde", 40),
        table(
            "Fehlgeschlagene geplante Aufgaben",
            (0, 41, 12, 8),
            [instant(f"portal_system_task_failed{{{SERVERS}}} * 1000")],
            [
                ("server", "Server"),
                ("task", "Aufgabe"),
                ("result", "Ergebnis"),
                ("result_text", "Bedeutung"),
                ("Value", "Letzte Ausführung"),
            ],
            "Aufgaben, deren letzte Ausführung mit einem Fehler endete.",
            overrides=[
                override(
                    "Letzte Ausführung",
                    unit="dateTimeAsLocal",
                    mappings=mapping({"1000": ("unbekannt", NEUTRAL)}),
                ),
            ],
            sort=("Server", False),
        ),
        table(
            "Dienste, die stehen",
            (12, 41, 12, 8),
            [instant(f"portal_system_service_stopped{{{SERVERS}}}")],
            [("server", "Server"), ("service", "Dienst")],
            "Dienste mit Start „automatisch“, die nicht laufen (ohne Windows-eigene).",
            sort=("Server", False),
        ),
        table(
            "Verfügbare Software-Updates",
            (0, 49, 24, 8),
            [instant(f"portal_software_update_available{{{SERVERS}}}")],
            [
                ("server", "Server"),
                ("product", "Produkt"),
                ("installed", "Installiert"),
                ("available", "Verfügbar"),
            ],
            "Server, auf denen eine ältere Version installiert ist als im Ordner des Produkts.",
            sort=("Server", False),
        ),
        # Seit 3.60.0: Auslastung aus dem kurzen Lauf, am Ende, damit die übrigen Felder bleiben.
        row("Auslastung", 57),
        series(
            "CPU-Auslastung",
            (0, 58, 12, 9),
            [ranged(f"portal_system_cpu_usage_ratio{{{SERVERS}}} * 100", "{{server}}")],
            "Mittlere CPU-Auslastung je Server zwischen zwei Läufen (kurzer Lauf oder volle "
            "Abfrage). Lücken: Neustart oder länger als eine Stunde kein Lauf.",
            unit="percent",
        ),
        series(
            "Arbeitsspeicher verfügbar",
            (12, 58, 12, 9),
            [ranged(f"portal_system_memory_available_ratio{{{SERVERS}}} * 100", "{{server}}")],
            "Verfügbarer Anteil des Arbeitsspeichers je Server beim letzten Lauf (unter Linux "
            "MemAvailable, der Cache zählt als verfügbar).",
            unit="percent",
        ),
    ]
    return dashboard(
        "portal-server",
        "Portal: Server",
        "Patch-Stand, Speicherplatz mit Prognose und Verlauf, Ordnergrößen, Befunde, Updates, "
        "Auslastung.",
        panels,
        server=True,
    )


# --- Alarme (neu seit 3.4.0) --------------------------------------------------------------------


def alerts() -> dict:
    panels = [
        row("Jetzt", 0),
        stat(
            "Kritisch",
            count(FIRING.replace("}", ',severity="critical"}')),
            (0, 1, 6, 4),
            ZERO_GOOD,
            "Anstehende Alarme der Stufe kritisch.",
        ),
        stat(
            "Warnung",
            count(FIRING.replace("}", ',severity="warning"}')),
            (6, 1, 6, 4),
            ZERO_GOOD_WARN,
            "Anstehende Alarme der Stufe Warnung.",
        ),
        stat(
            "Betroffene Server",
            f"count(count by (server) ({FIRING.replace('}', ',server!=""}')})) or vector(0)",
            (12, 1, 6, 4),
            ZERO_GOOD_WARN,
            "Server mit mindestens einem anstehenden Alarm.",
        ),
        stat(
            "Überwachung läuft",
            'count(ALERTS{alertname="Watchdog",alertstate="firing"}) or vector(0)',
            (18, 1, 6, 4),
            [(None, RED), (1, GREEN)],
            "1 = Die Regeln werden ausgewertet (der Dauer-Alarm „Watchdog“ steht an).",
        ),
        alert_table((0, 5, 24, 10)),
        row("Verlauf", 15),
        series(
            "Anstehende Alarme je Alarm",
            (0, 16, 12, 9),
            [ranged(f"count by (alertname) ({FIRING})", "{{alertname}}")],
            "Wie viele Alarme je Regel anstanden.",
            stacked=True,
        ),
        series(
            "Anstehende Alarme je Server",
            (12, 16, 12, 9),
            [ranged(f"count by (server) ({FIRING.replace('}', ',server!=""}')})", "{{server}}")],
            "Wie viele Alarme je Server anstanden.",
            stacked=True,
        ),
        series(
            "Alarme je Stufe",
            (0, 25, 24, 8),
            [ranged(f"count by (severity) ({FIRING})", "{{severity}}")],
            "Anstehende Alarme je Stufe über den gewählten Zeitraum.",
            stacked=True,
        ),
    ]
    return dashboard(
        "portal-alarme",
        "Portal: Alarme",
        "Was gerade ansteht und wie es sich entwickelt hat. Quittiert wird im Portal.",
        panels,
        time="now-7d",
    )


# --- Betrieb (neu seit 3.4.0) -------------------------------------------------------------------


def operation() -> dict:
    panels = [
        row("Abfrage des Portals durch Prometheus", 0),
        stat(
            "Portal abfragbar",
            'min(up{job="portal"}) or vector(0)',
            (0, 1, 6, 4),
            [(None, RED), (1, GREEN)],
            "1 = Prometheus bekommt die Messwerte des Portals.",
        ),
        stat(
            "Dauer der Abfrage",
            'max(scrape_duration_seconds{job="portal"})',
            (6, 1, 6, 4),
            [(None, GREEN), (10, ORANGE), (25, RED)],
            "So lange braucht das Portal für seine Messwerte (Grenze 30 s).",
            unit="s",
        ),
        stat(
            "Reihen je Abfrage",
            'max(scrape_samples_scraped{job="portal"})',
            (12, 1, 6, 4),
            PLAIN,
            "Zahl der Messwerte, die das Portal liefert.",
        ),
        stat(
            "Älteste Meldung (Tage)",
            f"round(max((time() - portal_system_last_report_timestamp_seconds) / {DAY}), 0.1)",
            (18, 1, 6, 4),
            [(None, GREEN), (2, ORANGE), (7, RED)],
            "Tage seit der ältesten vollen Abfrage oder Meldung eines Servers.",
        ),
        series(
            "Dauer der Abfrage im Verlauf",
            (0, 5, 12, 8),
            [ranged('scrape_duration_seconds{job="portal"}', "Dauer")],
            "Wächst die Dauer, wächst die Auswertung im Portal (mehr Server, mehr Software).",
            unit="s",
        ),
        series(
            "Reihen im Verlauf",
            (12, 5, 12, 8),
            [ranged('scrape_samples_scraped{job="portal"}', "Reihen")],
            "Zahl der Messwerte je Abfrage.",
        ),
        row("Bestand", 13),
        table(
            "Version des Portals",
            (0, 14, 8, 6),
            [instant("max by (version, base_url) (portal_build_info)")],
            [("version", "Version"), ("base_url", "Adresse")],
            "Welche Version die Messwerte liefert.",
        ),
        table(
            "Server je Inventarisierung",
            (8, 14, 8, 6),
            [instant("count by (inventory) (portal_system_info)")],
            [("inventory", "Inventarisierung"), ("Value", "Server")],
            "automatisch: Das Portal fragt ab. extern: Ein Skript meldet. keine: niemand prüft.",
            overrides=[
                override(
                    "Inventarisierung",
                    mappings=mapping(
                        {
                            "auto": ("automatisch", NEUTRAL),
                            "extern": ("extern", NEUTRAL),
                            "none": ("keine", NEUTRAL),
                        }
                    ),
                ),
            ],
        ),
        table(
            "Server je Betriebssystem",
            (16, 14, 8, 6),
            [instant('count by (os) (portal_system_info{os!=""})')],
            [("os", "Betriebssystem"), ("Value", "Server")],
            "Bestand nach Betriebssystem.",
            sort=("Server", True),
        ),
        series(
            "Server im Verlauf",
            (0, 20, 24, 8),
            [ranged("count by (inventory) (portal_system_info)", "{{inventory}}")],
            "Zahl der Server je Inventarisierung.",
            stacked=True,
        ),
    ]
    return dashboard(
        "portal-betrieb",
        "Portal: Betrieb",
        "Läuft die Abfrage des Portals, und was umfasst der Bestand?",
        panels,
        time="now-7d",
    )


# --- Schwachstellen (seit 3.6.0) ----------------------------------------------------------------

VULN = "portal_system_vulnerabilities"
VULN_SEVERITIES = (
    ("critical", "Kritisch", RED),
    ("high", "Hoch", ORANGE),
    ("medium", "Mittel", YELLOW),
    ("low", "Niedrig", BLUE),
)
VULN_SEVERITY = mapping({key: (title, color) for key, title, color in VULN_SEVERITIES})
VULN_FLAG = mapping({"0": ("nein", NEUTRAL), "1": ("ja", RED)})
HOST_LINK = [
    {
        "title": "Im Portal öffnen",
        "url": "${portal}/vulnerabilities/hosts/${__data.fields.host_id}",
        "targetBlank": True,
    }
]
PLUGIN_LINK = [
    {
        "title": "Schwachstelle im Portal öffnen",
        "url": "${portal}/vulnerabilities/plugins/${__data.fields.plugin_id}",
        "targetBlank": True,
    }
]


def named(item: dict, names: dict[str, tuple[str, str]]) -> dict:
    """Gibt den Reihen eines Verlaufs deutsche Namen und feste Farben; zeigt einzelne Punkte."""
    item["fieldConfig"]["overrides"] = [
        override(key, displayName=title, color={"mode": "fixed", "fixedColor": color})
        for key, (title, color) in names.items()
    ]
    item["fieldConfig"]["defaults"]["custom"]["showPoints"] = "auto"
    return item


def day_bars(title: str, grid: tuple[int, int, int, int], change: str, description: str) -> dict:
    """Balken je Tag, gestapelt nach Schweregrad (seit 3.7.0).

    Das Portal meldet den Stand des laufenden Tages; der Balken eines Tages ist der höchste
    Wert, den die Reihe an dem Tag hatte. ``offset -1d`` legt ihn auf den Beginn des Tages und
    zeigt auch den laufenden Tag. Tage rechnet Prometheus in UTC.
    """
    targets = []
    overrides = []
    for (key, name, color), ref in zip(VULN_SEVERITIES, "ABCD", strict=True):
        selector = f'portal_vulnerabilities_today{{change="{change}",severity="{key}"}}'
        target = ranged(f"max_over_time(sum({selector})[1d:5m] offset -1d)", name, ref)
        target["interval"] = "1d"
        targets.append(target)
        overrides.append(override(name, color={"mode": "fixed", "fixedColor": color}))
    return panel(
        "timeseries",
        title,
        grid,
        description=description,
        targets=targets,
        interval="1d",
        fieldConfig={
            "defaults": {
                "custom": {
                    "drawStyle": "bars",
                    "barAlignment": 0,
                    "barWidthFactor": 0.7,
                    "fillOpacity": 80,
                    "lineWidth": 0,
                    "showPoints": "never",
                    "stacking": {"mode": "normal", "group": "A"},
                },
                "unit": "none",
                "decimals": 0,
                "min": 0,
            },
            "overrides": overrides,
        },
        options={
            "legend": {"displayMode": "list", "placement": "bottom", "calcs": []},
            "tooltip": {"mode": "multi", "sort": "none"},
        },
    )


def finding_table(title: str, y: int, expr: str, when: str, description: str, late: bool) -> dict:
    """Liste einzelner Funde; ``when`` ist die Überschrift der Zeitspalte."""
    by = "server, host_id, plugin, plugin_id, severity, exploit, external, first_seen"
    overrides = [
        override("Schwachstelle", links=PLUGIN_LINK, custom={"minWidth": 320}),
        override("Server", links=HOST_LINK),
        override("host_id", custom={"hidden": True}),
        override("plugin_id", custom={"hidden": True}),
        override(
            "Schweregrad",
            mappings=VULN_SEVERITY,
            custom={"cellOptions": COLOR_CELL, "width": 120},
        ),
        override("Exploit", mappings=VULN_FLAG, custom={"cellOptions": COLOR_CELL, "width": 90}),
        override("Extern", mappings=VULN_FLAG, custom={"cellOptions": COLOR_CELL, "width": 90}),
        override("Erste Sichtung", custom={"width": 130}),
        override(when, unit="dateTimeAsLocal", custom={"width": 190}),
    ]
    targets = [instant(f"max by ({by}) ({expr} * 1000)", "A")]
    columns = [
        ("plugin", "Schwachstelle"),
        ("server", "Server"),
        ("severity", "Schweregrad"),
        ("exploit", "Exploit"),
        ("external", "Extern"),
        ("first_seen", "Erste Sichtung"),
        ("Value", when),
    ]
    if late:
        # Tage bis zur Frist; negativ = überfällig.
        targets.append(instant(f"max by ({by}) (({expr} - time()) / {DAY})", "B"))
        columns = [*columns[:-1], ("Value #A", when), ("Value #B", "Tage bis zur Frist")]
        overrides.append(
            override(
                "Tage bis zur Frist",
                decimals=0,
                thresholds=steps([(None, RED), (0, ORANGE), (7, GREEN)]),
                custom={"cellOptions": COLOR_CELL, "width": 180},
            )
        )
    columns += [("host_id", "host_id"), ("plugin_id", "plugin_id")]
    return table(
        title,
        (0, y, 24, 11),
        targets,
        columns,
        description,
        overrides=overrides,
        sort=("Tage bis zur Frist", False) if late else (when, True),
    )


def vulnerabilities() -> dict:
    servers_filter = SERVERS
    count_all = f"{VULN}{{{servers_filter}}}"
    due = f"portal_vulnerability_due_timestamp_seconds{{{servers_filter}}}"
    done = f"portal_vulnerability_fixed_timestamp_seconds{{{servers_filter}}}"
    age = f"(time() - portal_vulnerabilities_last_success_timestamp_seconds) / {DAY}"
    panels = [
        row("Stand", 0),
        stat(
            "Offen: manuelle Behebung",
            total(count_all.replace("}", ',remediation="manual"}')),
            (0, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Offene Funde, die einen Eingriff brauchen. Jeder Fund zählt einzeln: eine"
            " Schwachstelle auf einem Server.",
        ),
        stat(
            "Offen: automatische Behebung",
            total(count_all.replace("}", ',remediation="auto"}')),
            (4, 1, 4, 4),
            PLAIN,
            "Offene Funde, die der regelmäßige Patchlauf erledigt (Regelliste im Portal).",
        ),
        stat(
            "Überfällig",
            total(f"portal_system_vulnerabilities_overdue{{{servers_filter}}}"),
            (8, 1, 4, 4),
            ZERO_GOOD,
            "Offene Funde nach Ablauf ihrer Frist.",
        ),
        stat(
            "Behoben",
            total("portal_vulnerabilities_fixed"),
            (12, 1, 4, 4),
            PLAIN,
            "Behobene Funde im Zeitraum, den das Portal aufbewahrt (Vorgabe 90 Tage). Gilt für"
            " alle Server, die Auswahl „Server“ wirkt hier nicht.",
        ),
        stat(
            "Server mit offenen Funden",
            f"count(sum by (server) ({count_all}) > 0) or vector(0)",
            (16, 1, 4, 4),
            PLAIN,
            "Rechner aus dem Security Center mit mindestens einem offenen Fund.",
        ),
        stat(
            "Letzter Abruf vor (Tagen)",
            f"round({age}, 0.1)",
            (20, 1, 4, 4),
            [(None, GREEN), (1.5, ORANGE), (3, RED)],
            "Alter des letzten erfolgreichen Abrufs aus dem Security Center. Leer: noch keiner.",
        ),
        row("Erster und letzter Tag des Zeitraums", 5),
    ]
    for index, (key, title, color) in enumerate(VULN_SEVERITIES):
        selector = count_all.replace("}", f',severity="{key}"}}')
        panels.append(
            stat(
                f"{title}: Starttag",
                total(f"{selector} offset $__range"),
                (index * 6, 6, 3, 4),
                [(None, color)],
                f"Offene Funde der Stufe {title} am Anfang des gewählten Zeitraums. 0 auch dann,"
                " wenn es am Starttag noch keine Messwerte gab.",
            )
        )
        panels.append(
            stat(
                f"{title}: Endtag",
                total(selector),
                (index * 6 + 3, 6, 3, 4),
                [(None, color)],
                f"Offene Funde der Stufe {title} jetzt.",
            )
        )
    panels += [
        named(
            series(
                "Offene Funde je Schweregrad",
                (0, 10, 12, 9),
                [ranged(f"sum by (severity) ({count_all})", "{{severity}}")],
                "Verlauf der offenen Funde je Schweregrad.",
                stacked=True,
            ),
            {key: (title, color) for key, title, color in VULN_SEVERITIES},
        ),
        named(
            series(
                "Offene Funde je Behebung",
                (12, 10, 12, 9),
                [
                    ranged(f"sum by (remediation) ({count_all})", "{{remediation}}", "A"),
                    ranged(
                        f"sum(portal_system_vulnerabilities_overdue{{{servers_filter}}})"
                        " or vector(0)",
                        "überfällig",
                        "B",
                    ),
                ],
                "manuell: braucht einen Eingriff. automatisch: erledigt der Patchlauf. Dazu die"
                " überfälligen.",
            ),
            {
                "manual": ("manuell", ORANGE),
                "auto": ("automatisch", BLUE),
                "überfällig": ("überfällig", RED),
            },
        ),
        row("Je Tag: neu, geschlossen, unverändert", 19),
        day_bars(
            "Neu je Tag",
            (0, 20, 8, 9),
            "new",
            "Funde, die ein Abruf an dem Tag neu gebracht hat, je Schweregrad. Der allererste"
            " Abruf zählt nicht als neu. Die Balken beginnen mit dem Update auf 3.7.0.",
        ),
        day_bars(
            "Geschlossen je Tag",
            (8, 20, 8, 9),
            "closed",
            "Funde, die ein Abruf an dem Tag nicht mehr als offen geführt hat (behoben oder im"
            " Security Center entfallen), je Schweregrad.",
        ),
        day_bars(
            "Unverändert je Tag",
            (16, 20, 8, 9),
            "unchanged",
            "Offene Funde, die an dem Tag nicht neu waren, je Schweregrad.",
        ),
        row("Je Server", 29),
        table(
            "Offene Funde je Server",
            (0, 30, 24, 10),
            [
                instant(f"sum by (server) ({count_all})", "A"),
                *[
                    instant(
                        "sum by (server) (" + count_all.replace("}", f',severity="{key}"}}') + ")",
                        ref,
                    )
                    for (key, _, _), ref in zip(VULN_SEVERITIES, "BCDE", strict=True)
                ],
                instant(
                    "sum by (server) (" + count_all.replace("}", ',remediation="manual"}') + ")",
                    "F",
                ),
                instant(
                    f"sum by (server) (portal_system_vulnerabilities_overdue{{{servers_filter}}})",
                    "G",
                ),
            ],
            [
                ("server", "Server"),
                ("Value #B", "Kritisch"),
                ("Value #C", "Hoch"),
                ("Value #D", "Mittel"),
                ("Value #E", "Niedrig"),
                ("Value #A", "Offen"),
                ("Value #F", "davon manuell"),
                ("Value #G", "Überfällig"),
            ],
            "Zahl der offenen Funde je Rechner. Leere Zellen bedeuten null.",
            overrides=[
                override(
                    "Kritisch",
                    thresholds=steps([(None, NEUTRAL), (1, RED)]),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override(
                    "Hoch",
                    thresholds=steps([(None, NEUTRAL), (1, ORANGE)]),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override(
                    "Überfällig",
                    thresholds=steps([(None, NEUTRAL), (1, RED)]),
                    custom={"cellOptions": COLOR_CELL},
                ),
            ],
            sort=("Offen", True),
        ),
        row("Funde", 40),
        finding_table(
            "Manuelle Behebung",
            41,
            due.replace("}", ',remediation="manual"}'),
            "Frist",
            "Offene Funde, die einen Eingriff brauchen, die dringendsten zuerst. Ein Klick auf"
            " die Schwachstelle oder den Server öffnet die Seite im Portal. Das Portal liefert"
            " einzelne Funde nur bis zu einer Grenze (Vorgabe 2000, höchster Schweregrad zuerst);"
            " die Zählungen oben sind vollständig.",
            late=True,
        ),
        finding_table(
            "Automatische Behebung",
            52,
            due.replace("}", ',remediation="auto"}'),
            "Frist",
            "Offene Funde, die der regelmäßige Patchlauf erledigt.",
            late=True,
        ),
        finding_table(
            "Behoben",
            63,
            done,
            "Behoben am",
            "Zuletzt behobene Funde, bis zur selben Grenze wie oben.",
            late=False,
        ),
    ]
    return dashboard(
        "portal-schwachstellen",
        "Portal: Schwachstellen",
        "Funde aus Tenable Security Center: offen, überfällig, behoben; je Server und je Fund.",
        panels,
        server=True,
        server_metric=VULN,
    )


# --- Verfügbarkeit (seit 3.11.0) ----------------------------------------------------------------

HEARTBEAT = (
    f'(probe_success{{job="blackbox",check="heartbeat",{SERVERS}}}'
    f' or portal_probe_success{{check="heartbeat",{SERVERS}}})'
)
"""Heartbeat beider Wege: Blackbox Exporter (automatisch) und Zulieferer (extern)."""
COUNTED = f"({HEARTBEAT} unless on (server) portal_maintenance == 1)"
"""Ohne die Zeit in Wartung."""


def availability() -> dict:
    # Alle 5 Minuten ein Wert: genau genug für die Übersicht und auch über 30 Tage schnell.
    ratio = f"100 * avg_over_time({COUNTED}[$__range:5m])"
    percent = [(None, RED), (99, ORANGE), (99.9, GREEN)]
    by = "server, server_id"
    panels = [
        row("Jetzt", 0),
        stat(
            "Nicht erreichbar",
            f"count({HEARTBEAT} == 0) or vector(0)",
            (0, 1, 6, 4),
            ZERO_GOOD,
            "Server, deren Heartbeat gerade scheitert, auch solche in Wartung.",
        ),
        stat(
            "Geprüfte Server",
            f"count({HEARTBEAT}) or vector(0)",
            (6, 1, 6, 4),
            PLAIN,
            "Server mit einem aktuellen Ergebnis des Heartbeats.",
        ),
        stat(
            "In Wartung",
            f"count(portal_maintenance{{{SERVERS}}}) or vector(0)",
            (12, 1, 6, 4),
            PLAIN,
            "Server, für die gerade eine Wartung läuft (Seite „Wartung“ im Portal).",
        ),
        stat(
            "Mittlere Verfügbarkeit",
            f"avg({ratio})",
            (18, 1, 6, 4),
            percent,
            "Mittel über alle gewählten Server im gewählten Zeitraum, ohne Wartung.",
            unit="percent",
        ),
        row("Im gewählten Zeitraum", 5),
        table(
            "Verfügbarkeit je Server",
            (0, 6, 24, 12),
            [instant(f"max by ({by}) ({ratio})")],
            [("server", "Server"), ("Value", "Verfügbarkeit"), ("server_id", "server_id")],
            "Anteil der Zeit mit erfolgreichem Heartbeat, ohne Wartung; Zeit ohne Messung zählt"
            " nicht. Werte alle 5 Minuten; der Bericht im Portal (Monitoring → Verfügbarkeit)"
            " rechnet mit jeder Minute und reicht weiter zurück.",
            overrides=[
                override("Server", links=SERVER_LINK),
                override("server_id", custom={"hidden": True}),
                override(
                    "Verfügbarkeit",
                    unit="percent",
                    decimals=2,
                    thresholds=steps(percent),
                    custom={"cellOptions": COLOR_CELL},
                ),
            ],
            sort=("Verfügbarkeit", False),
        ),
        series(
            "Nicht erreichbare Server im Verlauf",
            (0, 18, 24, 8),
            [ranged(f"count({COUNTED} == 0) or vector(0)", "nicht erreichbar")],
            "Zahl der Server ohne erfolgreichen Heartbeat, ohne die in Wartung.",
        ),
    ]
    return dashboard(
        "portal-verfuegbarkeit",
        "Portal: Verfügbarkeit",
        "Erreichbarkeit der Server im gewählten Zeitraum, ohne Wartung.",
        panels,
        server=True,
    )


# --- Seit 3.29.0: Tickets, Reifegrad, AD-Gruppen ------------------------------------------------

PROJECTS = 'project=~"$project"'
"""Filter der Auswahl „Projekt“ oben im Dashboard „Tickets“."""
OPEN_STATES = 'category!~"Completed|Removed"'
"""Offen ist jeder Status außer den abgeschlossenen und entfernten."""
MATURITY = [(None, RED), (70, ORANGE), (90, GREEN)]
"""Stufen des Reifegrads wie im Portal: schwach unter 70 %, gut ab 90 %."""


def choice(name: str, label: str, metric: str, field: str) -> dict:
    """Auswahl oben im Dashboard aus den Werten eines Labels, mit „Alle“."""
    return {
        "name": name,
        "label": label,
        "type": "query",
        "datasource": DATASOURCE,
        "query": {"query": f"label_values({metric}, {field})", "refId": name},
        "definition": f"label_values({metric}, {field})",
        "current": {"selected": True, "text": "All", "value": "$__all"},
        "hide": 0,
        "includeAll": True,
        "allValue": ".*",
        "multi": True,
        "refresh": 2,
        "sort": 1,
    }


def with_choice(board: dict, variable: dict) -> dict:
    board["templating"]["list"].append(variable)
    return board


def tickets() -> dict:
    stale = f"portal_tickets_stale{{{PROJECTS}}}"
    due = f"portal_tickets_due_passed{{{PROJECTS}}}"
    unassigned = f"portal_tickets_unassigned{{{PROJECTS}}}"
    state = f"portal_tickets_state{{{PROJECTS}}}"
    open_state = f"portal_tickets_state{{{PROJECTS},{OPEN_STATES}}}"
    age = "(time() - portal_tickets_last_fetch_timestamp_seconds) / 3600"
    panels = [
        row("Jetzt", 0),
        stat(
            "Liegengeblieben",
            total(stale),
            (0, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Tickets, die länger unverändert sind als die Frist ihrer Priorität.",
        ),
        stat(
            "Termin überschritten",
            total(due),
            (4, 1, 4, 4),
            ZERO_GOOD,
            "Tickets, deren Termin in der Vergangenheit liegt.",
        ),
        stat(
            "Nicht zugewiesen",
            total(unassigned),
            (8, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Tickets der Übersicht ohne zugewiesene Person.",
        ),
        stat(
            "Offene Tickets",
            total(open_state),
            (12, 1, 4, 4),
            PLAIN,
            "Bestand in allen Status außer abgeschlossenen und entfernten.",
        ),
        stat(
            "Heute abgeschlossen",
            total(f"portal_tickets_done_today{{{PROJECTS}}}"),
            (16, 1, 4, 4),
            PLAIN,
            "Tickets, die heute in einen abgeschlossenen Status gewechselt sind.",
        ),
        # Seit 3.29.1 gerundet und ohne Einheit von Grafana: Aus 2,8 Minuten wurde sonst
        # "0.0463 hour". Seit 3.29.2 kürzerer Titel (der
        # lange war in der schmalen Kachel abgeschnitten) und eine feste Nachkommastelle
        # (Grafana zeigte sonst "0.800").
        stat(
            "Abruf vor (Stunden)",
            f"round({age}, 0.1)",
            (20, 1, 4, 4),
            [(None, GREEN), (24, ORANGE), (72, RED)],
            "Stunden seit dem letzten gelungenen Abruf aus Azure DevOps. Leer, solange noch"
            " keiner gelang.",
            decimals=1,
        ),
        row("Je Projekt", 5),
        table(
            "Projekte",
            (0, 6, 24, 9),
            [
                instant(f"sum by (project) ({stale})", "A"),
                instant(f"sum by (project) ({due})", "B"),
                instant(f"sum by (project) ({unassigned})", "C"),
                instant(f"sum by (project) ({open_state})", "D"),
            ],
            [
                ("project", "Projekt"),
                ("Value #A", "liegengeblieben"),
                ("Value #B", "Termin überschritten"),
                ("Value #C", "nicht zugewiesen"),
                ("Value #D", "offen"),
            ],
            "Zählerstand des letzten Abrufs je Projekt. Das Portal zeigt dieselben Zahlen in der"
            " Ticket-Übersicht; dort führt die Nummer ins Ticket.",
            overrides=[
                override(
                    "Projekt",
                    links=[
                        {
                            "title": "Im Portal öffnen",
                            "url": "${portal}/ticketboard/?project=${__value.raw}",
                            "targetBlank": True,
                        }
                    ],
                ),
                override(
                    "liegengeblieben",
                    thresholds=steps(ZERO_GOOD_WARN),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override(
                    "Termin überschritten",
                    thresholds=steps(ZERO_GOOD),
                    custom={"cellOptions": COLOR_CELL},
                ),
            ],
            sort=("liegengeblieben", True),
        ),
        table(
            "Status je Projekt",
            (0, 15, 24, 9),
            [instant(f"sum by (project, state, category) ({state})")],
            [
                ("project", "Projekt"),
                ("state", "Status"),
                ("category", "Kategorie"),
                ("Value", "Tickets"),
            ],
            "Bestand je Status. Die Status liest das Portal je Projekt aus Azure DevOps; die"
            " Kategorie ordnet sie ein. 20000 heißt: so viele oder mehr.",
            overrides=[
                override(
                    "Kategorie",
                    mappings=mapping(
                        {
                            "Proposed": ("vorgeschlagen", NEUTRAL),
                            "InProgress": ("in Arbeit", BLUE),
                            "Resolved": ("gelöst", BLUE),
                            "Completed": ("abgeschlossen", GREEN),
                            "Removed": ("entfernt", NEUTRAL),
                            "none": ("ohne Kategorie", NEUTRAL),
                        }
                    ),
                    custom={"cellOptions": COLOR_CELL},
                )
            ],
            sort=("Projekt", False),
        ),
        row("Verlauf", 24),
        series(
            "Liegengebliebene Tickets je Projekt",
            (0, 25, 12, 9),
            [ranged(f"sum by (project) ({stale})", "{{project}}")],
            "Ein Wert je Abruf; zwischen zwei Abrufen bleibt die Linie auf dem letzten Stand.",
        ),
        series(
            "Offene Tickets je Status",
            (12, 25, 12, 9),
            [ranged(f"sum by (state) ({open_state})", "{{state}}")],
            "Bestand der offenen Status über die gewählten Projekte, gestapelt.",
            stacked=True,
        ),
        series(
            "Termin überschritten und nicht zugewiesen",
            (0, 34, 12, 8),
            [
                ranged(total(due), "Termin überschritten", "A"),
                ranged(total(unassigned), "nicht zugewiesen", "B"),
            ],
            "Summen über die gewählten Projekte.",
        ),
        series(
            "Abgeschlossen je Tag",
            (12, 34, 12, 8),
            [
                ranged(
                    "sum by (project) (max_over_time("
                    f"portal_tickets_done_today{{{PROJECTS}}}[1d]))",
                    "{{project}}",
                )
            ],
            "Höchster Tageszähler je Projekt. Der Zähler beginnt jeden Tag neu; das Portal zählt"
            " im Ticketbericht genauer.",
        ),
    ]
    return with_choice(
        dashboard(
            "portal-tickets",
            "Portal: Tickets",
            "Liegengebliebene Tickets und Bestand je Status aus der Ticket-Übersicht des Portals.",
            panels,
        ),
        choice("project", "Projekt", "portal_tickets_state", "project"),
    )


def maturity() -> dict:
    score = f"portal_system_maturity_percent{{{SERVERS}}}"
    level = f"portal_system_maturity_level{{{SERVERS}}}"
    panels = [
        row("Jetzt", 0),
        stat(
            "Durchschnitt",
            "portal_maturity_average_percent",
            (0, 1, 6, 4),
            MATURITY,
            "Durchschnittlicher Reifegrad aller bewerteten Server, wie auf der Seite „Reifegrad“.",
            unit="percent",
        ),
        stat(
            "Gut (ab 90 %)",
            total('portal_maturity_servers{band="gut"}'),
            (6, 1, 6, 4),
            PLAIN,
            "Server mit mindestens 90 % erfüllten Prüfungen, bei denen kein Deckel greift.",
        ),
        stat(
            "Mittel (ab 70 %)",
            total('portal_maturity_servers{band="mittel"}'),
            (12, 1, 6, 4),
            ZERO_GOOD_WARN,
            "Server zwischen 70 und 89 %, dazu Server ab 90 % mit offener kritischer oder hoher"
            " Schwachstelle, abgelaufenem Support des Betriebssystems oder fehlendem Patchday.",
        ),
        stat(
            "Schwach (unter 70 %)",
            total('portal_maturity_servers{band="schwach"}'),
            (18, 1, 6, 4),
            ZERO_GOOD,
            "Server unter 70 %.",
        ),
        row("Woran es liegt", 5),
        table(
            "Prüfungen",
            (0, 6, 12, 10),
            [
                instant('sum by (title) (portal_maturity_check_servers{result="failed"})', "A"),
                instant('sum by (title) (portal_maturity_check_servers{result="passed"})', "B"),
            ],
            [("title", "Prüfung"), ("Value #A", "nicht erfüllt"), ("Value #B", "erfüllt")],
            "Je Prüfung die Zahl der Server. Server, auf die eine Prüfung nicht anwendbar ist,"
            " zählen in keiner der beiden Spalten.",
            overrides=[
                # Seit 3.29.1 feste Breite der Zahlenspalten: Bei drei gleich breiten Spalten
                # war der längste Titel einer Prüfung abgeschnitten. Seit 3.29.2 breiter: Bei
                # 120 war die Überschrift "nicht erfüllt" neben Pfeil und Filter angeschnitten.
                override(
                    "nicht erfüllt",
                    thresholds=steps(ZERO_GOOD_WARN),
                    custom={"cellOptions": COLOR_CELL, "width": 160},
                ),
                override("erfüllt", custom={"width": 110}),
            ],
            sort=("nicht erfüllt", True),
        ),
        table(
            "Server",
            (12, 6, 12, 10),
            [
                instant(f"max by (server, server_id) ({score})", "A"),
                instant(f"max by (server, server_id) ({level})", "B"),
            ],
            [
                ("server", "Server"),
                ("Value #A", "Reifegrad"),
                ("Value #B", "Stufe"),
                ("server_id", "server_id"),
            ],
            "Die schwächsten zuerst. Der Name führt auf die Seite des Servers im Portal; warum eine"
            " Stufe trotz des Prozentwerts nur mittel ist, steht dort.",
            overrides=[
                override("Server", links=SERVER_LINK),
                override("server_id", custom={"hidden": True}),
                override(
                    "Reifegrad",
                    unit="percent",
                    thresholds=steps(MATURITY),
                    custom={"width": 120},
                ),
                override(
                    "Stufe",
                    mappings=MATURITY_LEVEL,
                    custom={"cellOptions": COLOR_CELL, "width": 110},
                ),
            ],
            sort=("Reifegrad", False),
        ),
        row("Verlauf", 16),
        series(
            "Durchschnittlicher Reifegrad",
            (0, 17, 12, 8),
            [ranged("portal_maturity_average_percent", "Durchschnitt")],
            "In Prozent. Die Achse beginnt bei null.",
            unit="percent",
        ),
        series(
            "Server je Stufe",
            (12, 17, 12, 8),
            [ranged('sum by (band) (portal_maturity_servers{band!="ohne"})', "{{band}}")],
            "Zahl der Server je Stufe, gestapelt.",
            stacked=True,
        ),
        series(
            "Reifegrad je Server",
            (0, 25, 24, 9),
            [ranged(f"max by (server) ({score})", "{{server}}")],
            "Für die oben gewählten Server.",
            unit="percent",
        ),
    ]
    return dashboard(
        "portal-reifegrad",
        "Portal: Reifegrad",
        "Reifegrad je Server: Anteil erfüllter Prüfungen an den anwendbaren.",
        panels,
        server=True,
        server_metric="portal_system_maturity_percent",
    )


def ad_groups() -> dict:
    labels = "domain, group"
    panels = [
        row("Jetzt", 0),
        stat(
            "Beobachtete Gruppen",
            count("portal_ad_group_changes"),
            (0, 1, 8, 4),
            PLAIN,
            "Gruppen aus der Liste des AD-Gruppen-Wächters.",
        ),
        stat(
            "Gruppen mit Änderung",
            count("portal_ad_group_changes > 0"),
            (8, 1, 8, 4),
            ZERO_GOOD_WARN,
            "Gruppen, bei denen im Fenster der Warnung jemand dazukam oder wegfiel.",
        ),
        stat(
            "Nicht prüfbar",
            total("portal_ad_group_check_failed"),
            (16, 1, 8, 4),
            ZERO_GOOD,
            "Gruppen, deren letzte Prüfung gescheitert ist.",
        ),
        row("Je Gruppe", 5),
        table(
            "Gruppen",
            (0, 6, 24, 10),
            [
                instant(f"max by ({labels}) (portal_ad_group_members)", "A"),
                instant(f"max by ({labels}) (portal_ad_group_changes)", "B"),
                instant(f"max by ({labels}) (portal_ad_group_check_failed)", "C"),
            ],
            [
                ("group", "Gruppe"),
                ("domain", "Domäne"),
                ("Value #A", "Mitglieder"),
                ("Value #B", "Änderungen"),
                ("Value #C", "nicht prüfbar"),
            ],
            "Zahlen ohne Namen. Wer dazukam oder wegfiel, steht im Portal im AD-Gruppen-Wächter"
            " und nur für die Rolle „Benutzer“.",
            overrides=[
                override(
                    "Änderungen",
                    thresholds=steps(ZERO_GOOD_WARN),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override(
                    "nicht prüfbar",
                    mappings=mapping({"0": ("nein", GREEN), "1": ("ja", RED)}),
                    custom={"cellOptions": COLOR_CELL},
                ),
            ],
            sort=("Änderungen", True),
        ),
        row("Verlauf", 16),
        series(
            "Mitglieder je Gruppe",
            (0, 17, 24, 9),
            [ranged(f"max by ({labels}) (portal_ad_group_members)", "{{group}} ({{domain}})")],
            "Ein Sprung ist eine Änderung der Mitgliedschaft. Gleich viele Zu- und Abgänge"
            " zwischen zwei Prüfungen sieht man hier nicht, im Portal schon.",
        ),
    ]
    return dashboard(
        "portal-ad-gruppen",
        "Portal: AD-Gruppen",
        "Beobachtete AD-Gruppen des AD-Gruppen-Wächters: Mitglieder, Änderungen, Prüfbarkeit.",
        panels,
    )


def automic() -> dict:
    """Seit 3.40.0: Läufe aus Automic. Objektnamen gibt es nur in den
    Reihen betroffener Läufe und Jobs; Zahlen je Typ und Zustand ohne Namen."""
    shown = 'type=~"JOBS|JOBP|JSCH"'
    panels = [
        row("Jetzt", 0),
        stat(
            "Läufe 24 h",
            total(f"portal_automic_runs_last_day{{{shown}}}"),
            (0, 1, 4, 4),
            PLAIN,
            "Läufe der Typen JOBS, JOBP und JSCH, aktiviert in den letzten 24 Stunden.",
        ),
        stat(
            "Fehlgeschlagen",
            count("portal_automic_run_failed"),
            (4, 1, 4, 4),
            ZERO_GOOD,
            "Fehlgeschlagene oder blockierte Läufe, bis ein späterer Lauf desselben Objekts"
            " gelingt (Alarm AutomicJobFehler).",
        ),
        stat(
            "Laufen gerade",
            total(f'portal_automic_runs_last_day{{{shown},state="running"}}'),
            (8, 1, 4, 4),
            PLAIN,
            "Läufe ohne Ende, aktiviert in den letzten 24 Stunden.",
        ),
        stat(
            "Laufen zu lange",
            count("portal_automic_run_overdue_seconds"),
            (12, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Läufe über Schätzung mal Faktor oder über der festen Grenze (Alarm"
            " AutomicJobLaeuftZuLange).",
        ),
        stat(
            "Bleiben aus",
            count("portal_automic_job_absent_seconds"),
            (16, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Jobs, die deutlich länger als üblich nicht gestartet wurden (Alarm"
            " AutomicJobBleibtAus).",
        ),
        stat(
            "Seit letzter Aktivierung",
            "time() - max(portal_automic_last_activation_timestamp_seconds)",
            (20, 1, 4, 4),
            [(None, GREEN), (1800, RED)],
            "Stille im Mandanten: Ab der eingestellten Grenze (Vorgabe 30 Minuten) meldet"
            " AutomicStille.",
            unit="s",
        ),
        stat(
            "Abruf",
            "max(portal_automic_fetch_ok)",
            (0, 5, 6, 3),
            [(None, RED), (1, GREEN)],
            "1: der letzte Abruf aus Automic gelang. Nach drei gescheiterten in Folge meldet"
            " AutomicNichtErreichbar.",
        ),
        stat(
            "Jobs mit gelerntem Takt",
            "max(portal_automic_jobs_watched)",
            (6, 5, 6, 3),
            PLAIN,
            "Jobs mit mindestens fünf regelmäßigen Läufen im Verlauf: Nur für sie gibt es die"
            " Meldung „bleibt aus“.",
        ),
        stat(
            "Letzter Abruf",
            "time() - max(portal_automic_last_fetch_timestamp_seconds)",
            (12, 5, 12, 3),
            [(None, GREEN), (900, ORANGE)],
            "Sekunden seit dem letzten gelungenen Abruf.",
            unit="s",
        ),
        row("Betroffen", 8),
        table(
            "Fehlgeschlagen",
            (0, 9, 24, 7),
            [
                instant(
                    "max by (name, type, run_id, status, status_text) (portal_automic_run_failed)"
                )
            ],
            [
                ("name", "Objekt"),
                ("type", "Typ"),
                ("status", "Status"),
                ("status_text", "Text"),
                ("run_id", "Lauf"),
            ],
            "Je fehlgeschlagenem oder blockiertem Lauf eine Zeile; Report und Rückgabecode in"
            " der AWI.",
        ),
        table(
            "Laufen zu lange",
            (0, 16, 12, 7),
            [
                instant(
                    "max by (name, type, run_id, limit_seconds)"
                    " (portal_automic_run_overdue_seconds)"
                )
            ],
            [
                ("name", "Objekt"),
                ("type", "Typ"),
                ("Value", "läuft seit"),
                ("limit_seconds", "Grenze (s)"),
                ("run_id", "Lauf"),
            ],
            "Laufzeit über der Grenze; die Grenze ist die Schätzung mal Faktor oder fest.",
            overrides=[override("läuft seit", unit="s")],
            sort=("läuft seit", True),
        ),
        table(
            "Bleiben aus",
            (12, 16, 12, 7),
            [instant("max by (name, type, usual_seconds) (portal_automic_job_absent_seconds)")],
            [
                ("name", "Objekt"),
                ("type", "Typ"),
                ("Value", "seit"),
                ("usual_seconds", "üblich (s)"),
            ],
            "Seit der letzten Aktivierung und der übliche Abstand, gelernt aus den Läufen der"
            " letzten Wochen.",
            overrides=[override("seit", unit="s")],
            sort=("seit", True),
        ),
        row("Verlauf", 23),
        series(
            "Aktivierungen je Stunde nach Typ",
            (0, 24, 12, 9),
            [ranged(f"sum by (type) (portal_automic_runs_last_hour{{{shown}}})", "{{type}}")],
            "Aktivierungen der jeweils letzten Stunde. Fällt die Linie auf null, startet Automic"
            " nichts mehr.",
            stacked=True,
        ),
        series(
            "Fehler je Stunde nach Typ",
            (12, 24, 12, 9),
            [
                ranged(
                    f'sum by (type) (portal_automic_runs_last_hour{{{shown},state="failed"}})',
                    "{{type}}",
                )
            ],
            "Fehlgeschlagene oder blockierte Läufe unter den Aktivierungen der jeweils letzten"
            " Stunde.",
            stacked=True,
        ),
    ]
    return dashboard(
        "portal-automic",
        "Portal: Automic",
        "Läufe aus Broadcom Automic: Fehler, Hänger, ausbleibende Jobs, Stille und Abruf.",
        panels,
        time="now-7d",
    )


def licenses() -> dict:
    """Seit 3.41.0: Lizenzen und Zugänge. Namen, Zuständige und Server
    gibt es nur in den Reihen betroffener Einträge; die Stufe rechnet das Portal je Eintrag."""
    panels = [
        row("Jetzt", 0),
        stat(
            "Lizenzen",
            total('portal_licenses_entries{kind="lizenz"}'),
            (0, 1, 3, 4),
            PLAIN,
            "Eingetragene Lizenzen.",
        ),
        stat(
            "Zugänge",
            total('portal_licenses_entries{kind="zugang"}'),
            (3, 1, 3, 4),
            PLAIN,
            "Token, API-Schlüssel und Dienstkonten, von Hand und aus AD und Azure DevOps.",
        ),
        stat(
            "Warnung",
            count('portal_licenses_expiry_days{level="warning"}'),
            (6, 1, 3, 4),
            ZERO_GOOD_WARN,
            "Läuft in der Warnfrist ab (Vorgabe 60 Tage; Alarme LizenzLaeuftAb, ZugangLaeuftAb).",
        ),
        stat(
            "Kritisch",
            count('portal_licenses_expiry_days{level="critical"}'),
            (9, 1, 4, 4),
            ZERO_GOOD,
            "Läuft in der kritischen Frist ab (Vorgabe 14 Tage) oder ist abgelaufen.",
        ),
        stat(
            "Abgelaufen",
            count("portal_licenses_expiry_days < 0"),
            (13, 1, 4, 4),
            ZERO_GOOD,
            "Ablaufdatum liegt in der Vergangenheit; bleibt kritisch, bis es erneuert ist.",
        ),
        stat(
            "Überbucht",
            count('portal_licenses_usage_percent{level="critical"}'),
            (17, 1, 4, 4),
            ZERO_GOOD,
            "Mehr genutzt als gekauft (Alarm LizenzUeberbucht).",
        ),
        stat(
            "Gesperrt",
            total("portal_licenses_locked_accounts"),
            (21, 1, 3, 4),
            ZERO_GOOD,
            "AD-Konten, gesperrt nach zu vielen falschen Kennwörtern (Alarm"
            " ZugangGesperrt). Geprüft alle paar Minuten.",
        ),
        row("Betroffen", 5),
        table(
            "Läuft ab",
            (0, 6, 24, 9),
            [
                instant(
                    "max by (kind, name, level, responsible, servers) (portal_licenses_expiry_days)"
                )
            ],
            [
                ("name", "Eintrag"),
                ("kind", "Art"),
                ("Value", "Tage bis Ablauf"),
                ("level", "Stufe"),
                ("responsible", "Zuständig"),
                ("servers", "Server/Systeme"),
            ],
            "Je Eintrag in der Frist eine Zeile; negative Tage heißen abgelaufen.",
            sort=("Tage bis Ablauf", False),
        ),
        table(
            "Auslastung",
            (0, 15, 24, 7),
            [instant("max by (kind, name, level, responsible) (portal_licenses_usage_percent)")],
            [
                ("name", "Lizenz bzw. Pool"),
                ("kind", "Pool"),
                ("Value", "genutzt %"),
                ("level", "Stufe"),
                ("responsible", "Zuständig"),
            ],
            "Lizenzen und Lizenzpools ab der Warnschwelle (Vorgabe 90 %); critical heißt überbucht."
            " Spalte Pool: „pool“ bei einem Lizenzpool, dessen Mitglieder hier nicht"
            " einzeln stehen. Die Zahlen gekauft und genutzt stehen im Verlauf darunter.",
            sort=("genutzt %", True),
        ),
        table(
            "Gesperrt",
            (0, 22, 24, 5),
            [instant("max by (name, responsible, servers) (portal_licenses_locked)")],
            [("name", "Konto"), ("responsible", "Besitzer"), ("servers", "Server/Systeme")],
            "Gesperrte AD-Konten. Ursache meist ein altes Kennwort in einem Dienst"
            " oder einer Aufgabe; entsperren im AD.",
        ),
        row("Verlauf", 27),
        series(
            "Nutzung im Verlauf",
            (0, 28, 24, 9),
            [
                ranged('max by (name) (portal_licenses_used{name=~"$lizenz"})', "{{name}} genutzt"),
                ranged(
                    'max by (name) (portal_licenses_purchased{name=~"$lizenz"})',
                    "{{name}} gekauft",
                    ref="B",
                ),
            ],
            "Gekauft und genutzt je Lizenz und je Lizenzpool (Auswahl oben; ein Pool zählt genutzt"
            " seiner Mitglieder zusammen). Prometheus hält 40 Tage; den vollständigen"
            " Verlauf zeigt das Portal auf der Seite der Lizenz bzw. des Pools.",
        ),
        row("Quellen", 37),
        table(
            "Abrufe in Folge gescheitert",
            (0, 38, 12, 5),
            [instant("max by (source) (portal_licenses_fetch_failures)")],
            [("source", "Quelle"), ("Value", "in Folge gescheitert")],
            "ad: Dienstkonten aus dem AD; azdo: PAT der Azure-DevOps-Anbindung; adlock: Prüfung auf"
            " Sperre der AD-Konten. Ab der"
            " eingestellten Zahl meldet ZugangQuelleScheitert.",
        ),
    ]
    return with_choice(
        dashboard(
            "portal-lizenzen",
            "Portal: Lizenzen und Zugänge",
            "Ablauf von Lizenzen und Zugängen, gesperrte AD-Konten, Auslastung und Verlauf der"
            " Lizenzen, automatische Quellen.",
            panels,
            time="now-30d",
        ),
        choice("lizenz", "Lizenz bzw. Pool", "portal_licenses_used", "name"),
    )


SIDS = 'sid=~"$sid"'
"""Filter der Auswahl „SAP-System“ oben im Dashboard „SAP“."""
SAP_LEVEL = mapping(
    {
        "0": ("in Ordnung", GREEN),
        "1": ("Warnung", ORANGE),
        "2": ("Fehler", RED),
        "3": ("veraltet", NEUTRAL),
    }
)
SAP_LINK = [
    {
        "title": "Im Portal öffnen",
        "url": "${portal}/sap/systems/${__data.fields.sid}",
        "targetBlank": True,
    }
]


def sap() -> dict:
    """Seit 3.45.0: SAP-Systeme aus den Berichten des Skripts hana-abfrage.py. Die Bewertung
    rechnet das Portal; Grafana zeigt Stufe, Befunde und die Zahlen dazu (ohne Plugin)."""
    db = "datenbank, sid, art"
    panels = [
        row("Jetzt", 0),
        stat(
            "Datenbanken",
            count(f"portal_sap_database_level{{{SIDS}}}"),
            (0, 1, 4, 4),
            PLAIN,
            "HANA-Datenbanken (System-DB und Tenants), von denen ein Bericht vorliegt.",
        ),
        stat(
            "Fehler",
            count(f"portal_sap_database_level{{{SIDS}}} == 2"),
            (4, 1, 4, 4),
            ZERO_GOOD,
            "Datenbanken mit mindestens einer Prüfung auf Fehler (Alarm SapFehler).",
        ),
        stat(
            "Warnung",
            count(f"portal_sap_database_level{{{SIDS}}} == 1"),
            (8, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Datenbanken mit Warnung, ohne Fehler (Alarm SapWarnung).",
        ),
        stat(
            "Veraltet",
            total(f"portal_sap_database_stale{{{SIDS}}}"),
            (12, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Datenbanken ohne Bericht seit drei Intervallen (Alarm SapBerichtBleibtAus).",
        ),
        stat(
            "Abgebrochene Jobs heute",
            total(f'portal_sap_jobs{{{SIDS},status="A"}}'),
            (16, 1, 4, 4),
            ZERO_GOOD_WARN,
            "Jobs mit Status A (abgebrochen) und Ende heute, über alle Mandanten. Braucht schema"
            " in der Konfiguration des Skripts.",
        ),
        stat(
            "Erstes Zertifikat läuft ab in",
            f"min(portal_sap_certificate_expiry_seconds{{{SIDS}}})",
            (20, 1, 4, 4),
            [(None, RED), (0, ORANGE), (30 * DAY, GREEN)],
            "Kürzeste Restlaufzeit der eigenen Zertifikate der HANA (Speicher der PSE).",
            unit="s",
        ),
        row("Je Datenbank", 5),
        table(
            "Datenbanken",
            (0, 6, 24, 8),
            [
                instant(f"max by ({db}) (portal_sap_database_level{{{SIDS}}})", "A"),
                instant(f"max by ({db}) (portal_sap_report_age_seconds{{{SIDS}}})", "B"),
                instant(
                    f'max by ({db}) (portal_sap_backup_age_seconds{{{SIDS},type="data"}})', "C"
                ),
                instant(f'max by ({db}) (portal_sap_backup_age_seconds{{{SIDS},type="log"}})', "D"),
                instant(f"max by ({db}) (portal_sap_backup_size_bytes{{{SIDS}}})", "E"),
            ],
            [
                ("sid", "SID"),
                ("datenbank", "Datenbank"),
                ("art", "Art"),
                ("Value #A", "Stufe"),
                ("Value #B", "Bericht vor"),
                ("Value #C", "Daten-Backup vor"),
                ("Value #D", "Log-Backup vor"),
                ("Value #E", "Größe Daten-Backup"),
            ],
            "Stufe aus der Bewertung des Portals. Die Zeiten sind Sekunden seit dem Ereignis.",
            overrides=[
                override("Stufe", mappings=SAP_LEVEL, custom={"cellOptions": COLOR_CELL}),
                override("Bericht vor", unit="s"),
                override("Daten-Backup vor", unit="s"),
                override("Log-Backup vor", unit="s"),
                override("Größe Daten-Backup", unit="bytes"),
                override("SID", links=SAP_LINK),
            ],
            sort=("Stufe", True),
        ),
        table(
            "Befunde",
            (0, 14, 24, 7),
            [instant(f"max by (sid, datenbank, title, level) (portal_sap_problem{{{SIDS}}})")],
            [
                ("sid", "SID"),
                ("datenbank", "Datenbank"),
                ("title", "Prüfung"),
                ("level", "Stufe"),
            ],
            "Prüfungen mit Warnung oder Fehler aus dem letzten Bericht. Den Text dazu zeigt das"
            " Portal auf der Seite des Systems.",
            overrides=[
                override(
                    "Stufe",
                    mappings=mapping({"bad": ("Fehler", RED), "warn": ("Warnung", ORANGE)}),
                    custom={"cellOptions": COLOR_CELL},
                ),
                override("SID", links=SAP_LINK),
            ],
        ),
        row("ABAP-System", 21),
        table(
            "Auffälligkeiten je Mandant",
            (0, 22, 12, 8),
            [instant(f"max by (sid, mandant, eintrag) (portal_sap_abap_entries{{{SIDS}}} > 0)")],
            [
                ("sid", "SID"),
                ("mandant", "Mandant"),
                ("eintrag", "Art"),
                ("Value", "Anzahl"),
            ],
            "shortdumps: Kurzdumps heute; updates_old: Verbuchung älter als eine Stunde; trfc:"
            " hängende tRFC (ohne Mandant); idoc_errors: IDocs mit Fehlerstatus in sieben Tagen.",
            overrides=[override("SID", links=SAP_LINK)],
        ),
        table(
            "Jobs heute",
            (12, 22, 12, 8),
            [instant(f"sum by (sid, mandant, status) (portal_sap_jobs{{{SIDS}}})")],
            [
                ("sid", "SID"),
                ("mandant", "Mandant"),
                ("status", "Status"),
                ("Value", "Anzahl"),
            ],
            "Status aus TBTCO: F beendet, A abgebrochen, R aktiv, Y bereit, Z angehalten.",
            overrides=[
                override(
                    "Status",
                    mappings=mapping(
                        {
                            "F": ("beendet", GREEN),
                            "A": ("abgebrochen", RED),
                            "R": ("aktiv", NEUTRAL),
                            "Y": ("bereit", NEUTRAL),
                            "Z": ("angehalten", ORANGE),
                        }
                    ),
                    custom={"cellOptions": COLOR_CELL},
                ),
            ],
        ),
        row("Verlauf", 30),
        series(
            "Stufe je Datenbank",
            (0, 31, 12, 8),
            [
                ranged(
                    f"max by (sid, datenbank) (portal_sap_database_level{{{SIDS}}})",
                    "{{datenbank}}",
                )
            ],
            "0 in Ordnung, 1 Warnung, 2 Fehler, 3 veraltet. Den Tagescheck über 90 Tage zeigt"
            " das Portal unter SAP → Tagescheck.",
        ),
        series(
            "Dauer der Daten-Backups",
            (12, 31, 12, 8),
            [
                ranged(
                    f"max by (sid, datenbank) (portal_sap_backup_duration_seconds{{{SIDS}}})",
                    "{{datenbank}}",
                )
            ],
            "Dauer des jüngsten vollständigen Daten-Backups. Ein Anstieg kündigt oft ein"
            " Problem mit dem Ziel des Backups an.",
            unit="s",
        ),
        series(
            "Abgebrochene Jobs",
            (0, 39, 12, 8),
            [
                ranged(
                    f'sum by (sid, mandant) (portal_sap_jobs{{{SIDS},status="A"}})',
                    "{{sid}} {{mandant}}",
                )
            ],
            "Abgebrochene Jobs des Tages je Mandant; fällt um Mitternacht (Zeit der Datenbank)"
            " auf null.",
        ),
        series(
            "Blockierte Transaktionen und Sperren",
            (12, 39, 12, 8),
            [
                ranged(
                    f"max by (datenbank) (portal_sap_blocked_transactions{{{SIDS}}})",
                    "{{datenbank}} blockiert",
                ),
                ranged(
                    f"max by (datenbank) (portal_sap_table_locks{{{SIDS}}})",
                    "{{datenbank}} Sperren",
                    ref="B",
                ),
            ],
            "Länger als 60 Sekunden blockierte Transaktionen und gehaltene Tabellensperren.",
        ),
    ]
    return with_choice(
        dashboard(
            "portal-sap",
            "Portal: SAP",
            "SAP-Systeme (HANA und ABAP): Stufe je Datenbank, Befunde, Backups, Zertifikate,"
            " Jobs und Auffälligkeiten je Mandant.",
            panels,
            time="now-7d",
        ),
        choice("sid", "SAP-System", "portal_sap_database_level", "sid"),
    )


DASHBOARDS = {
    "portal-uebersicht.json": overview,
    "portal-zertifikate.json": certificates,
    "portal-server.json": servers,
    "portal-alarme.json": alerts,
    "portal-betrieb.json": operation,
    "portal-schwachstellen.json": vulnerabilities,
    "portal-verfuegbarkeit.json": availability,
    "portal-tickets.json": tickets,
    "portal-reifegrad.json": maturity,
    "portal-ad-gruppen.json": ad_groups,
    "portal-automic.json": automic,
    "portal-lizenzen.json": licenses,
    "portal-sap.json": sap,
}


def render(build) -> str:
    return json.dumps(build(), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    stale = []
    for name, build in DASHBOARDS.items():
        path = OUT / name
        text = render(build)
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
            print("geschrieben:", name)
    if stale:
        print("passen nicht zum Skript:", ", ".join(stale))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
