"""Mitgeliefertes Grafana (seit 3.38.0): Konfiguration, Datenquellen und Dashboards.

Das Portal schreibt alles unter ``MONITORING_CONFIG_DIR/grafana``, so wie für Prometheus und
Alertmanager. Grafana liest ``grafana.ini`` beim Start, die Datenquellen beim Start oder nach dem
Neuladen über seine API und die Dashboards jede Minute von selbst. So kommen neue Dashboards mit
jedem Update des Portals, ohne Import.

Anmeldung nur über das Portal (Generic OAuth, ``grafana_login``): Anmeldeformular aus, anonymer
Zugang aus, jede Person ist Viewer (quittiert wird im Portal, mit
Protokoll). Das Kennwort des Grafana-Admins erzeugt das Portal; es dient nur dem Neuladen der
Datenquellen und dem Notfall. Secrets stehen in eigenen Dateien unter ``secrets/``; Grafana liest
sie mit ``$__file{…}``.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass
from importlib import resources
from urllib.parse import urlsplit

from .. import __version__
from ..integrations.http import open_without_redirect
from ..team_term import TERM
from .config import MonitoringSettings

logger = logging.getLogger(__name__)

INI_FILE = "grafana/grafana.ini"
DATASOURCE_FILE = "grafana/provisioning/datasources/infrastruktur-portal.yaml"
DASHBOARD_PROVIDER_FILE = "grafana/provisioning/dashboards/infrastruktur-portal.yaml"
DASHBOARD_DIR = "grafana/dashboards"
# Leere Ordner, die Grafana beim Start erwartet; sonst meldet es Fehler im Protokoll.
EMPTY_DIRS = (
    "grafana/provisioning/plugins",
    "grafana/provisioning/alerting",
    "grafana/provisioning/notifiers",
)
ADMIN_PASSWORD_FILE = "secrets/grafana-admin-password"  # noqa: S105 - Pfad, kein Wert
SECRET_KEY_FILE = "secrets/grafana-secret-key"  # noqa: S105 - Pfad, kein Wert
CLIENT_SECRET_FILE = "secrets/grafana-oauth-secret"  # noqa: S105 - Pfad, kein Wert
ADMIN_USER = "infraportal-admin"
"""Eingebautes Admin-Konto von Grafana, nur für die API. Bis 3.38.0 hieß es ``admin`` und
kollidierte mit dem Konto ``admin`` des Portals: Grafana legt einen OAuth-Benutzer nicht an, wenn
Login oder E-Mail schon vergeben sind (``LoginConflict``), und meldet dann „User sync failed“."""
LEGACY_ADMIN_USER = "admin"
CLIENT_ID = "infrastruktur-portal"
LOGIN_PATH = "/login/generic_oauth"
"""Rücksprung nach der Anmeldung; Grafana bildet ihn aus root_url (connectors/common.go)."""
DATASOURCE_UID = "infrastruktur-portal"
ALERTMANAGER_UID = "infrastruktur-portal-alertmanager"
FOLDER = "Infrastruktur-Portal"
_HEADER = (
    "# Erzeugt vom Infrastruktur-Portal {version}. Nicht von Hand ändern: Änderungen gehen\n"
    "# beim nächsten Abgleich verloren.\n"
)
_INI_HEADER = (
    "; Erzeugt vom Infrastruktur-Portal. Nicht von Hand ändern: Änderungen gehen beim nächsten\n"
    "; Abgleich verloren. Grafana liest die Datei nur beim Start.\n"
)
"""Ohne Version: Sonst änderte jedes Update die Datei, und Grafana müsste neu starten."""
RESTART_HINT = (
    "grafana.ini ist neuer als der Start von Grafana. Grafana neu starten (Docker: docker "
    "compose restart grafana; Windows: Aufgabe infraportal-grafana beenden und starten)."
)


@dataclass(frozen=True)
class GrafanaInputs:
    settings: MonitoringSettings
    base_url: str | None
    """Adresse des Portals für den Browser (BASE_URL); ohne sie geht die Anmeldung nicht."""
    session_idle_minutes: int
    session_ttl_hours: int


def redirect_uri(settings: MonitoringSettings) -> str:
    return settings.grafana_public_url.rstrip("/") + LOGIN_PATH


def dashboard_files() -> dict[str, str]:
    """Die Dashboards aus dem Paket, nach Dateiname. Darin heißt die Spalte mit dem Team „Team“
    (deploy/grafana/erzeugen.py); hier bekommt sie das eingestellte Wort (seit 5.0.0)."""
    folder = resources.files(__package__) / "dashboards"
    return {
        item.name: item.read_text(encoding="utf-8").replace('"Team"', json.dumps(TERM.one))
        for item in folder.iterdir()
        if item.name.startswith("portal-") and item.name.endswith(".json")
    }


def _file(settings: MonitoringSettings, relative: str) -> str:
    """Verweis auf eine Secret-Datei, wie Grafana ihn in ini und Provisioning auflöst."""
    return "$__file{" + str(settings.directory / relative) + "}"


def _ini_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def grafana_ini(inputs: GrafanaInputs) -> str:
    settings = inputs.settings
    grafana = urlsplit(settings.grafana_url)
    local = grafana.hostname in ("127.0.0.1", "localhost", "::1")
    portal = (inputs.base_url or "").rstrip("/")
    internal = settings.portal_internal_url
    sections: dict[str, dict[str, object]] = {
        "server": {
            # Unter Windows nur lokal; der IIS reicht weiter. Im Container auf allen Adressen.
            "http_addr": "127.0.0.1" if local else "",
            "http_port": grafana.port or 3000,
            "root_url": settings.grafana_public_url.rstrip("/") + "/",
            # Seit 3.39.0: Als Unterseite des Portals (/grafana/) nimmt Grafana die Anfragen mit
            # dem Pfad entgegen; der Proxy reicht sie unverändert weiter.
            "serve_from_sub_path": bool(settings.grafana_sub_path),
            "enforce_domain": False,
        },
        "security": {
            "admin_user": ADMIN_USER,
            "admin_password": _file(settings, ADMIN_PASSWORD_FILE),
            "secret_key": _file(settings, SECRET_KEY_FILE),
            "cookie_secure": True,
            "cookie_samesite": "lax",
            "disable_gravatar": True,
            "allow_embedding": False,
            "strict_transport_security": True,
        },
        "auth": {
            "disable_login_form": True,
            # Grafanas Sitzung endet wie die des Portals: nach Untätigkeit und spätestens nach
            # der Höchstdauer. Danach meldet der Knopf über das Portal neu an.
            "login_maximum_inactive_lifetime_duration": f"{inputs.session_idle_minutes}m",
            "login_maximum_lifetime_duration": f"{inputs.session_ttl_hours}h",
            # Nach dem Abmelden zurück ins Portal, sonst meldet auto_login sofort wieder an.
            "signout_redirect_url": f"{portal}/monitoring/" if portal else "",
        },
        # Nur für die API (Neuladen der Datenquellen mit dem Admin-Kennwort); das Formular ist aus.
        "auth.basic": {"enabled": True},
        "auth.anonymous": {"enabled": False},
        "auth.generic_oauth": {
            "enabled": bool(portal and internal),
            "name": "Infrastruktur-Portal",
            "auto_login": True,
            "allow_sign_up": True,
            "client_id": CLIENT_ID,
            "client_secret": _file(settings, CLIENT_SECRET_FILE),
            "scopes": "profile",
            "auth_url": f"{portal}/monitoring/grafana/authorize",
            "token_url": f"{internal}/api/v1/monitoring/grafana/token",
            "api_url": f"{internal}/api/v1/monitoring/grafana/userinfo",
            "auth_style": "InHeader",
            "use_pkce": True,
            # Ohne Refresh-Token prüft Grafana den Ablauf des Tokens nicht; die Sitzung hält so
            # lange wie oben eingestellt (oauthtoken/oauth_token.go, v13.3.2).
            "use_refresh_token": False,
            "role_attribute_path": "role",
            "role_attribute_strict": True,
            "allow_assign_grafana_admin": False,
            "skip_org_role_sync": False,
        },
        "users": {
            "allow_sign_up": False,
            "allow_org_create": False,
            "auto_assign_org_role": "Viewer",
        },
        # Kein Kontakt nach außen: Das Bündel läuft oft ohne Internet.
        "analytics": {
            "reporting_enabled": False,
            "check_for_updates": False,
            "check_for_plugin_updates": False,
            "feedback_links_enabled": False,
        },
        "news": {"news_feed_enabled": False},
        "plugins": {"plugin_admin_enabled": False, "preinstall_disabled": True},
        "public_dashboards": {"enabled": False},
        "snapshots": {"external_enabled": False},
        # Ohne Grafana Live: Der Proxy braucht dann keine WebSockets; Dashboards laden nach
        # ihrem eingestellten Takt neu.
        "live": {"max_connections": 0},
        # Messwerte nur mit Anmeldung: Das Portal liest daraus den Start von Grafana.
        "metrics": {
            "enabled": True,
            "basic_auth_username": ADMIN_USER,
            "basic_auth_password": _file(settings, ADMIN_PASSWORD_FILE),
        },
        "log": {"mode": "console file" if local else "console"},
    }
    lines = [_INI_HEADER.rstrip("\n")]
    for name, values in sections.items():
        lines.append(f"\n[{name}]")
        lines.extend(f"{key} = {_ini_value(value)}" for key, value in values.items())
    return "\n".join(lines) + "\n"


def _dump(data: object) -> str:
    """JSON mit Kopfzeile; YAML 1.2 liest JSON, das Portal braucht keine YAML-Bibliothek."""
    return (
        _HEADER.format(version=__version__) + json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )


def datasources(settings: MonitoringSettings) -> str:
    from .generate import PROMETHEUS_PASSWORD_FILE, PROMETHEUS_USER

    return _dump(
        {
            "apiVersion": 1,
            "datasources": [
                {
                    # Grafana lässt über seinen Proxy an Prometheus kein POST, PUT oder DELETE
                    # durch (pluginproxy/ds_proxy.go); Neuladen oder Beenden geht so nicht.
                    "name": "Infrastruktur-Portal",
                    "uid": DATASOURCE_UID,
                    "type": "prometheus",
                    "access": "proxy",
                    "url": settings.prometheus_url,
                    "isDefault": True,
                    "editable": False,
                    "basicAuth": True,
                    "basicAuthUser": PROMETHEUS_USER,
                    "jsonData": {
                        "httpMethod": "POST",
                        "timeInterval": "1m",
                        "manageAlerts": False,
                        "prometheusType": "Prometheus",
                    },
                    "secureJsonData": {
                        "basicAuthPassword": _file(settings, PROMETHEUS_PASSWORD_FILE)
                    },
                },
                {
                    # Alarme und Stummschaltungen unter Alerting, Auswahl „Alertmanager“.
                    # Viewer sehen sie nur; quittiert wird im Portal.
                    "name": "Alertmanager",
                    "uid": ALERTMANAGER_UID,
                    "type": "alertmanager",
                    "access": "proxy",
                    "url": settings.alertmanager_url,
                    "editable": False,
                    "jsonData": {
                        "implementation": "prometheus",
                        "handleGrafanaManagedAlerts": False,
                    },
                },
            ],
        }
    )


def dashboard_provider(settings: MonitoringSettings) -> str:
    return _dump(
        {
            "apiVersion": 1,
            "providers": [
                {
                    "name": "infrastruktur-portal",
                    "orgId": 1,
                    "folder": FOLDER,
                    "folderUid": DATASOURCE_UID,
                    "type": "file",
                    "allowUiUpdates": False,
                    "disableDeletion": False,
                    "updateIntervalSeconds": 60,
                    "options": {"path": str(settings.directory / DASHBOARD_DIR)},
                }
            ],
        }
    )


def render(inputs: GrafanaInputs) -> tuple[dict[str, str], list[str]]:
    """Dateien relativ zum Ordner des Bündels und Hinweise für die Seite „Zustand“."""
    settings = inputs.settings
    files = {
        INI_FILE: grafana_ini(inputs),
        DATASOURCE_FILE: datasources(settings),
        DASHBOARD_PROVIDER_FILE: dashboard_provider(settings),
    }
    for name, text in dashboard_files().items():
        files[f"{DASHBOARD_DIR}/{name}"] = text
    problems = []
    if not inputs.base_url:
        problems.append(
            "Grafana: BASE_URL fehlt, die Anmeldung über das Portal ist deshalb aus "
            "(Verwaltung → Allgemein, Adresse des Portals)."
        )
    return files, problems


def ensure_secret(settings: MonitoringSettings, relative: str, length: int = 32) -> str:
    """Secret aus Datei; beim ersten Mal erzeugt."""
    from .generate import _write

    path = settings.directory / relative
    try:
        value = path.read_text(encoding="ascii").strip()
    except (FileNotFoundError, UnicodeDecodeError):
        value = ""
    if len(value) >= length:
        return value
    value = secrets.token_urlsafe(length)
    _write(path, value, secret=True)
    return value


def read_secret(settings: MonitoringSettings, relative: str) -> str:
    try:
        return (settings.directory / relative).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def ensure_secrets(settings: MonitoringSettings) -> None:
    for relative in (ADMIN_PASSWORD_FILE, SECRET_KEY_FILE, CLIENT_SECRET_FILE):
        ensure_secret(settings, relative)


@dataclass(frozen=True)
class GrafanaWrite:
    ini_changed: bool
    datasources_changed: bool


def write(settings: MonitoringSettings, files: dict[str, str]) -> GrafanaWrite:
    """Schreibt die Dateien; entfernt Dashboards, die es im Paket nicht mehr gibt."""
    from .generate import _write

    ensure_secrets(settings)
    base = settings.directory
    changed = {rel for rel, text in files.items() if _write(base / rel, text, secret=False)}
    for relative in EMPTY_DIRS:
        (base / relative).mkdir(parents=True, exist_ok=True)
    folder = base / DASHBOARD_DIR
    for path in folder.glob("portal-*.json"):
        if f"{DASHBOARD_DIR}/{path.name}" not in files:
            path.unlink(missing_ok=True)
    return GrafanaWrite(
        ini_changed=INI_FILE in changed, datasources_changed=DATASOURCE_FILE in changed
    )


def _admin_headers(settings: MonitoringSettings, login: str = ADMIN_USER) -> dict[str, str]:
    password = read_secret(settings, ADMIN_PASSWORD_FILE)
    raw = f"{login}:{password}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


def _api(
    settings: MonitoringSettings,
    method: str,
    path: str,
    *,
    login: str = ADMIN_USER,
    body: object | None = None,
    timeout: float = 10.0,
) -> tuple[int, object]:
    """Aufruf der API mit dem Admin-Konto; (Status, JSON). Status 0 = nicht erreichbar."""
    headers = _admin_headers(settings, login)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
        f"{settings.grafana_local_url}{path}", method=method, data=data, headers=headers
    )
    try:
        with open_without_redirect(request, timeout=timeout) as response:
            raw = response.read(65536)
            status = response.status
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, None
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        return 0, None
    try:
        return status, json.loads(raw.decode("utf-8") or "null")
    except ValueError:
        return status, None


def ensure_admin_login(settings: MonitoringSettings) -> str:
    """Seit 3.38.1: Das Admin-Konto heißt ``infraportal-admin``. Eine Installation aus 3.38.0 hat
    es noch als ``admin`` angelegt (Grafana legt es nur beim ersten Start an); das Portal kennt das
    Kennwort und benennt es über die API um. Liefert "" oder einen Hinweis ohne Werte."""
    status, _ = _api(settings, "GET", "/api/user")
    if status in (0, 200):
        return ""
    if status != 401:
        return f"Grafana: Admin-Konto prüfen scheitert (HTTP {status})."
    status, found = _api(
        settings,
        "GET",
        f"/api/users/lookup?loginOrEmail={LEGACY_ADMIN_USER}",
        login=LEGACY_ADMIN_USER,
    )
    if status != 200 or not isinstance(found, dict) or not found.get("id"):
        return f"Grafana: Das Admin-Konto {ADMIN_USER} meldet sich nicht an (HTTP {status})."
    status, _ = _api(
        settings,
        "PUT",
        f"/api/users/{int(found['id'])}",
        login=LEGACY_ADMIN_USER,
        body={
            "login": ADMIN_USER,
            "email": found.get("email") or "admin@localhost",
            "name": found.get("name") or "",
        },
    )
    if status != 200:
        return f"Grafana: Admin-Konto umbenennen scheitert (HTTP {status})."
    logger.info("Grafana: Admin-Konto %s in %s umbenannt", LEGACY_ADMIN_USER, ADMIN_USER)
    return ""


def reload_datasources(settings: MonitoringSettings, timeout: float = 10.0) -> str:
    """Datenquellen neu einlesen lassen; liefert "" oder eine wertfreie Meldung."""
    request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
        f"{settings.grafana_local_url}/api/admin/provisioning/datasources/reload",
        method="POST",
        data=b"",
        headers=_admin_headers(settings),
    )
    try:
        with open_without_redirect(request, timeout=timeout) as response:
            response.read(2048)
    except urllib.error.HTTPError as exc:
        with exc:
            return f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        return f"nicht erreichbar ({type(exc).__name__})"
    return ""


@dataclass(frozen=True)
class GrafanaHealth:
    version: str = ""
    database: str = ""
    error: str = ""
    started_at: float | None = None
    """Start des Prozesses (Unix-Zeit) aus ``process_start_time_seconds``; None = unbekannt."""


def _started_at(settings: MonitoringSettings, timeout: float) -> float | None:
    request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
        f"{settings.grafana_local_url}/metrics", headers=_admin_headers(settings)
    )
    try:
        with open_without_redirect(request, timeout=timeout) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace")
                if line.startswith("process_start_time_seconds "):
                    return float(line.split()[1])
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            return None
    except (urllib.error.URLError, OSError, ValueError, IndexError, http.client.HTTPException):
        return None
    return None


def restart_needed(settings: MonitoringSettings, state: GrafanaHealth) -> bool:
    """grafana.ini ist neuer als der laufende Grafana-Prozess."""
    if state.error or state.started_at is None:
        return False
    try:
        written = (settings.directory / INI_FILE).stat().st_mtime
    except OSError:
        return False
    return written > state.started_at + 1


def health(settings: MonitoringSettings, timeout: float = 5.0) -> GrafanaHealth:
    """``/api/health`` braucht keine Anmeldung und nennt Version und Zustand der Datenbank."""
    try:
        with open_without_redirect(
            f"{settings.grafana_local_url}/api/health", timeout=timeout
        ) as response:
            data = json.loads(response.read(4096).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        with exc:
            return GrafanaHealth(error=f"HTTP {exc.code}")
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        return GrafanaHealth(error=f"nicht erreichbar ({type(exc).__name__})")
    if not isinstance(data, dict):
        return GrafanaHealth(error="unerwartete Antwort")
    return GrafanaHealth(
        version=str(data.get("version", "")),
        database=str(data.get("database", "")),
        started_at=_started_at(settings, timeout),
    )


def pkce_matches(verifier: str, challenge: str) -> bool:
    """S256 nach RFC 7636, Abschnitt 4.6."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return secrets.compare_digest(computed, challenge)
