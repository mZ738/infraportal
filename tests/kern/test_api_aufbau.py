"""Aufbau der API für Skripte: welche Routen es gibt, in welcher Reihenfolge, mit welchem Recht.

Anlass: Seit 3.71.0 baut ``infraportal.api`` die Router der Anwendungen
nicht mehr selbst, sondern bekommt sie von der Oberfläche (``web/api_mounts.py``). Die Reihenfolge
der Einhängepunkte bestimmt die Seite ``/api``, das Recht je Router entscheidet, ob ein Token
„nur lesen“ genügt (bis 3.x ``API_READ_TOKEN``). Beides stand vorher fest im Code von
``create_api`` und steht jetzt in einer Liste; ein vertauschter oder falsch markierter Eintrag
fiele sonst nicht auf.

Verglichen wird gegen einen hier hinterlegten Stand (``ROUTES``), nicht gegen eine berechnete
Eigenschaft: Reihenfolge und Recht lassen sich aus nichts anderem ableiten, und eine neue Route
soll im Diff dieses Tests sichtbar sein, wie in ``TOKEN_WRITES`` der Routen-Matrix. Hinterlegt sind
nur Methode, Pfad, Recht und Tag. Texte und Schemas der Endpunkte stehen nicht hier, sie ändern
sich mit jeder Beschreibung; die Seite ``/api`` wird stattdessen als Eigenschaft geprüft (genau
diese Routen, je Pfad gruppiert).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infraportal.api import API_PREFIX, describe_endpoints
from infraportal.web import create_app

from ..conftest import base_env, load_settings_api, only_apps

READ_TOKEN = "r" * 40

WRITE = "schreibend"
READ = "lesend"
SCRAPE = "lesend oder Abruf-Token"
OWN = "eigene Anmeldung"
_RIGHTS = {
    ("require_token",): WRITE,
    ("require_read_token",): READ,
    ("require_scrape_token",): SCRAPE,
    (): OWN,
}

# Stand 3.70.2, alle Anwendungen eingeschaltet, ohne Grafana:
# Recht, Methode, Pfad unter /api/v1, Tag.
ROUTES = [
    (WRITE, "POST", "/suggestions/{name}", "Vorschlagslisten"),
    (READ, "GET", "/overview", "Übersicht"),
    (WRITE, "POST", "/certmanager/tickets/run", "Zertifikatsinventar"),
    (READ, "GET", "/certmanager/certificates", "Zertifikatsinventar"),
    (READ, "GET", "/certmanager/monitoring", "Zertifikatsinventar"),
    (
        WRITE,
        "POST",
        "/firewall/servers/{server_id}/rules/{rule_id}/ticket",
        "Firewall-Management",
    ),
    (READ, "GET", "/firewall/servers", "Firewall-Management"),
    (READ, "GET", "/software/products", "Software"),
    (READ, "GET", "/software/updates", "Software"),
    (READ, "GET", "/vulnerabilities/findings", "Schwachstellen"),
    (READ, "GET", "/vulnerabilities/hosts", "Schwachstellen"),
    (WRITE, "POST", "/sap/report", "SAP"),
    (READ, "GET", "/sap/databases", "SAP"),
    (WRITE, "POST", "/licenses/report", "Lizenzen und Zugänge"),
    (WRITE, "POST", "/monitoring/checks", "Monitoring"),
    (READ, "GET", "/monitoring/checks", "Monitoring"),
    (READ, "GET", "/adperm/orders", "AD-Berechtigungen"),
    (WRITE, "POST", "/systems/report", "Server / Systeme"),
    (WRITE, "POST", "/systems/state", "Server / Systeme"),
    # Prüfaufträge der Zulieferer: gehören zum Heartbeat-Lauf, deshalb GET und schreibend.
    (WRITE, "GET", "/systems/checks", "Server / Systeme"),
    (WRITE, "POST", "/systems/heartbeat", "Server / Systeme"),
    (READ, "GET", "/systems", "Server / Systeme"),
    (READ, "GET", "/systems/health", "Server / Systeme"),
    (READ, "GET", "/systems/disks", "Server / Systeme"),
    (READ, "GET", "/systems/disks/history", "Server / Systeme"),
    (READ, "GET", "/systems/folders", "Server / Systeme"),
    (SCRAPE, "GET", "/monitoring/metrics", "Monitoring"),
]

# Mit Grafana im Bündel kommen diese dazu, am Ende und ohne Eintrag auf der Seite /api.
GRAFANA_ROUTES = [
    (OWN, "POST", "/monitoring/grafana/token", ""),
    (OWN, "GET", "/monitoring/grafana/userinfo", ""),
]

# Diese beiden hängen in Server / Systeme, kommen aber aus dem Monitoring: Es gibt sie nur, wenn
# beide Anwendungen laufen.
NEEDS_MONITORING = {"/systems/checks", "/systems/heartbeat"}

CORE = {"/suggestions/{name}", "/overview"}

# Felder von /overview je Anwendung (Anfang des Namens); alle anderen bleiben null.
OVERVIEW_FIELDS = {
    "certmanager": ("certificates", "monitor_"),
    "firewall": ("firewall_",),
    "adperm": ("ad_orders_30d",),
    "systems": ("systems",),
    "software": ("software_",),
}
ALWAYS = {"portal_version", "generated_at"}


def _routes(router: object, prefix: str = "", rights: tuple[str, ...] = (), tag: str = ""):
    """(Recht, Methode, Pfad, Tag) je Route in der Reihenfolge, in der sie eingehängt wurde."""
    for route in router.routes:  # type: ignore[attr-defined]
        if hasattr(route, "original_router"):
            context = route.include_context
            yield from _routes(
                route.original_router,
                prefix + (context.prefix or ""),
                rights + tuple(d.dependency.__name__ for d in context.dependencies),
                tag or (context.tags or [""])[0],
            )
        else:
            own = rights + tuple(d.dependency.__name__ for d in route.dependencies)
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield _RIGHTS[own], method, prefix + route.path, tag or (route.tags or [""])[0]


def _portal(tmp_path: Path, **extra: str) -> FastAPI:
    env = {**base_env(tmp_path), "API_TOKEN": "t" * 40, "API_READ_TOKEN": READ_TOKEN, **extra}
    return create_app(load_settings_api(env), start_scheduler=False)


def test_routes_order_and_rights(tmp_path: Path) -> None:
    api = _portal(tmp_path).state.api
    assert list(_routes(api)) == ROUTES


def _scopes(router: object, prefix: str = "", scopes: tuple[str, ...] = ()):
    """(Pfad, Bereiche der Token-Prüfungen) je Route; ``scope`` setzt ``api.requirement``."""
    for route in router.routes:  # type: ignore[attr-defined]
        if hasattr(route, "original_router"):
            context = route.include_context
            found = tuple(getattr(d.dependency, "scope", "") for d in context.dependencies)
            yield from _scopes(
                route.original_router, prefix + (context.prefix or ""), scopes + found
            )
        else:
            own = tuple(getattr(d.dependency, "scope", "") for d in route.dependencies)
            yield prefix + route.path, tuple(s for s in scopes + own if s)


def test_every_route_checks_the_scope_of_its_application(tmp_path: Path) -> None:
    """Seit 4.0.0 gilt ein Token je Anwendung: Der Bereich ist der erste Abschnitt des Pfads,
    für /overview und /suggestions „portal“. Eine Route ohne Bereich nähme jedes Token an."""
    api = _portal(tmp_path).state.api
    found = dict(_scopes(api))
    assert set(found) == {path for _, _, path, _ in ROUTES}
    for path, scopes in found.items():
        if path == "/monitoring/metrics":
            # Eigene Prüfung (Abruf-Token); ein API-Token muss dort für Monitoring gelten,
            # siehe tests/kern/test_api_tokens.py.
            continue
        expected = "portal" if path in CORE else path.split("/")[1]
        assert scopes == (expected,), path


def test_overview_page_lists_exactly_these_routes(tmp_path: Path) -> None:
    """Die Seite /api folgt der OpenAPI-Beschreibung: Pfade in der Reihenfolge, in der sie zuerst
    eingehängt wurden, je Pfad GET vor POST. Seit 4.0.0 mit dem Recht aus der Prüfung der Route
    (nicht aus der Methode: GET /systems/checks schreibt) und der Anwendung wie bei den Tokens."""
    api = _portal(tmp_path).state.api
    paths = list(dict.fromkeys(path for _, _, path, _ in ROUTES))
    expected = [
        (
            method,
            API_PREFIX + path,
            tag,
            "write" if right == WRITE else "read",
            "portal" if path in CORE else path.split("/")[1],
        )
        for path in paths
        for method in ("GET", "POST")
        for right, known, known_path, tag in ROUTES
        if (known, known_path) == (method, path)
    ]
    found = [
        (e["method"], e["path"], e["tag"], e["access"], e["scope"]) for e in describe_endpoints(api)
    ]
    assert found == expected
    assert len(found) == len(ROUTES)


def test_grafana_routes_come_last_and_stay_off_the_page(tmp_path: Path) -> None:
    api = _portal(
        tmp_path,
        BASE_URL="https://portal.example.test",
        MONITORING_CONFIG_DIR=str(tmp_path / "monitoring"),
        MONITORING_PROMETHEUS_URL="http://127.0.0.1:9",
        MONITORING_ALERTMANAGER_URL="http://127.0.0.1:9",
        MONITORING_SCRAPE_URL="http://127.0.0.1:8090/api/v1/monitoring/metrics",
        MONITORING_GRAFANA_URL="http://127.0.0.1:9",
        MONITORING_GRAFANA_PUBLIC_URL="https://portal.example.test/grafana",
    ).state.api
    assert list(_routes(api)) == ROUTES + GRAFANA_ROUTES
    assert len(describe_endpoints(api)) == len(ROUTES)


@pytest.mark.parametrize(
    "app_id",
    [
        "certmanager",
        "firewall",
        "adperm",
        "systems",
        "software",
        "monitoring",
        "vulnerabilities",
        "sap",
        "licenses",
        # Eine Anwendung ohne eigene Endpunkte: nur der Kern.
        "tickets",
    ],
)
def test_a_single_app_brings_only_its_own_routes(tmp_path: Path, app_id: str) -> None:
    """Ist eine Anwendung aus, fehlen ihre Router und ihre Felder in /overview."""
    app = _portal(tmp_path, **only_apps(app_id))
    expected = [
        route
        for route in ROUTES
        if route[2] in CORE
        or (
            (route[2] == f"/{app_id}" or route[2].startswith(f"/{app_id}/"))
            and route[2] not in NEEDS_MONITORING
        )
    ]
    assert list(_routes(app.state.api)) == expected

    with TestClient(app, base_url="https://portal.example.test") as client:
        response = client.get(
            f"{API_PREFIX}/overview", headers={"Authorization": f"Bearer {READ_TOKEN}"}
        )
        assert response.status_code == 200
        filled = {name for name, value in response.json().items() if value is not None}
        own = OVERVIEW_FIELDS.get(app_id, ())
        assert filled - ALWAYS == {
            name
            for name in response.json()
            if name not in ALWAYS and any(name.startswith(start) for start in own)
        }
