"""Mitgeliefertes Grafana und Anmeldung über das Portal (seit 3.38.0)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infraportal.env import ConfigError
from infraportal.monitoring import grafana, grafana_login
from infraportal.monitoring.config import MonitoringSettings, load_monitoring_settings
from infraportal.web import create_app

from ..conftest import base_env, load_settings_api, login

PUBLIC = "https://grafana.example.test:3443"


def bundle(tmp_path: Path, **changes: object) -> MonitoringSettings:
    return replace(
        MonitoringSettings(
            config_dir=str(tmp_path / "monitoring"),
            prometheus_url="http://prometheus:9090",
            alertmanager_url="http://alertmanager:9093",
            scrape_url="http://portal:8080/api/v1/monitoring/metrics",
            grafana_url="http://grafana:3000",
            grafana_public_url=PUBLIC,
        ),
        **changes,
    )


def inputs(tmp_path: Path, **changes: object) -> grafana.GrafanaInputs:
    return grafana.GrafanaInputs(
        settings=bundle(tmp_path, **changes),
        base_url="https://portal.example.test",
        session_idle_minutes=30,
        session_ttl_hours=8,
    )


def _json(text: str) -> dict:
    return json.loads("\n".join(line for line in text.splitlines() if not line.startswith("#")))


def _ini(text: str) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    current = ""
    for line in text.splitlines():
        if not line or line.startswith(";"):
            continue
        if line.startswith("["):
            current = line.strip("[]")
            assert current not in sections, current
            sections[current] = {}
            continue
        key, _, value = line.partition(" = ")
        sections[current][key] = value
    return sections


# --- Einstellungen ----------------------------------------------------------------------------


def _env(**extra: str) -> dict[str, str]:
    return {
        "MONITORING_CONFIG_DIR": "/monitoring",
        "MONITORING_PROMETHEUS_URL": "http://prometheus:9090",
        "MONITORING_ALERTMANAGER_URL": "http://alertmanager:9093",
        "MONITORING_SCRAPE_URL": "http://portal:8080/api/v1/monitoring/metrics",
        **extra,
    }


def test_grafana_belongs_to_the_bundle_only_with_both_addresses() -> None:
    assert not load_monitoring_settings(_env()).grafana
    only_internal = load_monitoring_settings(_env(MONITORING_GRAFANA_URL="http://grafana:3000"))
    assert not only_internal.grafana
    both = load_monitoring_settings(
        _env(MONITORING_GRAFANA_URL="http://grafana:3000", MONITORING_GRAFANA_PUBLIC_URL=PUBLIC)
    )
    assert both.grafana
    assert both.portal_internal_url == "http://portal:8080"


@pytest.mark.parametrize(
    "value",
    [
        "http://grafana.example.test:3443",
        "https://portal.example.test/grafana?x=1",
        "https://portal.example.test/gra fana",
    ],
)
def test_the_public_address_needs_https_and_a_plain_path(value: str) -> None:
    with pytest.raises(ConfigError):
        load_monitoring_settings(_env(MONITORING_GRAFANA_PUBLIC_URL=value))


def test_grafana_can_be_a_sub_page_of_the_portal(tmp_path: Path) -> None:
    """Seit 3.39.0: /grafana/ unter dem Portal; Grafana antwortet nur unter dem Pfad, auch dem
    Portal."""
    settings = load_monitoring_settings(
        _env(
            MONITORING_GRAFANA_URL="http://127.0.0.1:3000",
            MONITORING_GRAFANA_PUBLIC_URL="https://portal.example.test/grafana/",
        )
    )
    assert settings.grafana_public_url == "https://portal.example.test/grafana"
    assert settings.grafana_sub_path == "/grafana"
    assert settings.grafana_local_url == "http://127.0.0.1:3000/grafana"
    ini = _ini(
        grafana.grafana_ini(
            inputs(tmp_path, grafana_public_url="https://portal.example.test/grafana")
        )
    )
    assert ini["server"]["root_url"] == "https://portal.example.test/grafana/"
    assert ini["server"]["serve_from_sub_path"] == "true"
    assert (
        grafana.redirect_uri(settings) == "https://portal.example.test/grafana/login/generic_oauth"
    )


def test_with_its_own_port_grafana_serves_from_the_root(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    assert settings.grafana_sub_path == ""
    assert settings.grafana_local_url == "http://grafana:3000"
    assert _ini(grafana.grafana_ini(inputs(tmp_path)))["server"]["serve_from_sub_path"] == "false"


# --- Erzeugte Dateien -------------------------------------------------------------------------


def test_grafana_ini_allows_only_the_portal_login(tmp_path: Path) -> None:
    ini = _ini(grafana.grafana_ini(inputs(tmp_path)))
    secret_dir = str(tmp_path / "monitoring" / "secrets")
    assert ini["server"]["root_url"] == PUBLIC + "/"
    assert ini["server"]["http_addr"] == ""
    assert ini["auth"]["disable_login_form"] == "true"
    assert ini["auth"]["login_maximum_inactive_lifetime_duration"] == "30m"
    assert ini["auth"]["login_maximum_lifetime_duration"] == "8h"
    assert ini["auth.anonymous"]["enabled"] == "false"
    oauth = ini["auth.generic_oauth"]
    assert oauth["enabled"] == "true"
    assert oauth["auto_login"] == "true"
    assert oauth["auth_url"] == "https://portal.example.test/monitoring/grafana/authorize"
    assert oauth["token_url"] == "http://portal:8080/api/v1/monitoring/grafana/token"
    assert oauth["api_url"] == "http://portal:8080/api/v1/monitoring/grafana/userinfo"
    assert oauth["use_pkce"] == "true"
    assert oauth["use_refresh_token"] == "false"
    assert oauth["role_attribute_strict"] == "true"
    assert oauth["allow_assign_grafana_admin"] == "false"
    assert oauth["client_secret"].startswith("$__file{" + secret_dir)
    assert ini["security"]["admin_password"].startswith("$__file{" + secret_dir)
    assert ini["security"]["secret_key"].startswith("$__file{" + secret_dir)
    assert ini["security"]["cookie_secure"] == "true"
    assert ini["users"]["auto_assign_org_role"] == "Viewer"
    assert ini["analytics"]["reporting_enabled"] == "false"
    assert ini["analytics"]["check_for_updates"] == "false"
    assert ini["plugins"]["preinstall_disabled"] == "true"
    assert ini["live"]["max_connections"] == "0"
    assert ini["metrics"]["basic_auth_username"] == "infraportal-admin"


def test_on_windows_grafana_listens_only_locally(tmp_path: Path) -> None:
    ini = _ini(grafana.grafana_ini(inputs(tmp_path, grafana_url="http://127.0.0.1:3000")))
    assert ini["server"]["http_addr"] == "127.0.0.1"
    assert ini["server"]["http_port"] == "3000"


def test_without_base_url_the_login_is_off_and_named(tmp_path: Path) -> None:
    files, problems = grafana.render(replace(inputs(tmp_path), base_url=None))
    assert _ini(files[grafana.INI_FILE])["auth.generic_oauth"]["enabled"] == "false"
    assert any("BASE_URL" in p for p in problems)


def test_datasources_point_at_the_bundle_and_cannot_be_edited(tmp_path: Path) -> None:
    sources = _json(grafana.datasources(bundle(tmp_path)))["datasources"]
    prometheus, alertmanager = sources
    assert prometheus["uid"] == "infrastruktur-portal"
    assert prometheus["url"] == "http://prometheus:9090"
    assert prometheus["basicAuthUser"] == "portal"
    assert prometheus["secureJsonData"]["basicAuthPassword"].startswith("$__file{")
    assert prometheus["editable"] is False
    assert alertmanager["type"] == "alertmanager"
    assert alertmanager["url"] == "http://alertmanager:9093"
    assert alertmanager["jsonData"]["implementation"] == "prometheus"
    assert alertmanager["editable"] is False


def test_the_dashboards_come_from_the_package(tmp_path: Path) -> None:
    files, _ = grafana.render(inputs(tmp_path))
    boards = [name for name in files if name.startswith(grafana.DASHBOARD_DIR + "/")]
    assert len(boards) == 13  # seit 3.45.0 mit „SAP“
    provider = _json(files[grafana.DASHBOARD_PROVIDER_FILE])["providers"][0]
    assert provider["options"]["path"] == str(tmp_path / "monitoring" / grafana.DASHBOARD_DIR)
    assert provider["allowUiUpdates"] is False
    for name in boards:
        board = json.loads(files[name])
        variable = board["templating"]["list"][0]
        assert variable["current"]["value"] == grafana.DATASOURCE_UID, name


def test_write_creates_secrets_once_and_removes_old_dashboards(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    stale = tmp_path / "monitoring" / grafana.DASHBOARD_DIR / "portal-alt.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")
    files, _ = grafana.render(inputs(tmp_path))
    first = grafana.write(settings, files)
    assert first.ini_changed
    assert first.datasources_changed
    assert not stale.exists()
    secret = grafana.read_secret(settings, grafana.CLIENT_SECRET_FILE)
    assert len(secret) >= 32
    for relative in grafana.EMPTY_DIRS:
        assert (tmp_path / "monitoring" / relative).is_dir()
    second = grafana.write(settings, files)
    assert not second.ini_changed
    assert not second.datasources_changed
    assert grafana.read_secret(settings, grafana.CLIENT_SECRET_FILE) == secret


def test_a_restart_is_needed_only_when_the_ini_is_newer(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    grafana.write(settings, grafana.render(inputs(tmp_path))[0])
    path = tmp_path / "monitoring" / grafana.INI_FILE
    os.utime(path, (1000, 1000))
    assert not grafana.restart_needed(settings, grafana.GrafanaHealth(started_at=2000))
    assert grafana.restart_needed(settings, grafana.GrafanaHealth(started_at=500))
    assert not grafana.restart_needed(settings, grafana.GrafanaHealth(started_at=None))
    assert not grafana.restart_needed(settings, grafana.GrafanaHealth(error="HTTP 500"))


def test_the_ini_does_not_change_with_the_version(tmp_path: Path) -> None:
    from infraportal import __version__

    assert __version__ not in grafana.grafana_ini(inputs(tmp_path))


# --- Anmeldung --------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _params(settings: MonitoringSettings, challenge: str, **changes: str) -> dict[str, str]:
    return {
        "client_id": grafana.CLIENT_ID,
        "redirect_uri": grafana.redirect_uri(settings),
        "response_type": "code",
        "scope": "profile",
        "state": "zustand-123",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **changes,
    }


def _basic(secret: str, client: str = grafana.CLIENT_ID) -> dict[str, str]:
    raw = f"{client}:{secret}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


@pytest.fixture
def flow(tmp_path: Path):
    settings = bundle(tmp_path)
    grafana.ensure_secrets(settings)
    clock = Clock()
    store = grafana_login.LoginStore(clock)
    app = FastAPI()
    app.include_router(grafana_login.create_router(settings, store), prefix="/g")
    return settings, store, clock, TestClient(app)


def _code(settings, store, challenge: str) -> str:
    target = grafana_login.authorize_redirect(
        settings, _params(settings, challenge), user_id=7, login="anna", name="Anna B", store=store
    )
    parts = urlsplit(target)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == PUBLIC + "/login/generic_oauth"
    query = parse_qs(parts.query)
    assert query["state"] == ["zustand-123"]
    return query["code"][0]


def test_the_whole_login_gives_grafana_a_viewer(flow) -> None:
    settings, store, _, client = flow
    verifier, challenge = _pkce()
    code = _code(settings, store, challenge)
    secret = grafana.read_secret(settings, grafana.CLIENT_SECRET_FILE)
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": grafana.redirect_uri(settings),
        "code_verifier": verifier,
    }
    answer = client.post("/g/token", data=form, headers=_basic(secret))
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["token_type"] == "Bearer"
    assert "expires_in" not in body
    assert "refresh_token" not in body
    info = client.get("/g/userinfo", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert info.status_code == 200
    assert info.json() == {
        "sub": "portal-7",
        "login": "anna",
        "name": "Anna B",
        "email": "user-7@infraportal.invalid",
        "role": "Viewer",
    }
    # Ein Code gilt nur einmal.
    again = client.post("/g/token", data=form, headers=_basic(secret))
    assert again.status_code == 400
    assert again.json() == {"error": "invalid_grant"}


def test_the_token_needs_the_client_secret_and_the_right_verifier(flow) -> None:
    settings, store, _, client = flow
    verifier, challenge = _pkce()
    secret = grafana.read_secret(settings, grafana.CLIENT_SECRET_FILE)
    form = {
        "grant_type": "authorization_code",
        "code": _code(settings, store, challenge),
        "redirect_uri": grafana.redirect_uri(settings),
        "code_verifier": verifier,
    }
    assert client.post("/g/token", data=form).status_code == 401
    assert client.post("/g/token", data=form, headers=_basic("falsch")).status_code == 401
    assert client.post("/g/token", data=form, headers=_basic(secret, "anderer")).status_code == 401
    wrong = {**form, "code": _code(settings, store, challenge), "code_verifier": "x" * 64}
    assert client.post("/g/token", data=wrong, headers=_basic(secret)).status_code == 400
    other = {**form, "code": _code(settings, store, challenge), "redirect_uri": "https://x.test/"}
    assert client.post("/g/token", data=other, headers=_basic(secret)).status_code == 400
    grant = {**form, "grant_type": "password"}
    answer = client.post("/g/token", data=grant, headers=_basic(secret))
    assert answer.json() == {"error": "unsupported_grant_type"}


def test_the_client_secret_cannot_be_tried_out(flow) -> None:
    """Nach zehn falschen Client-Secrets je Adresse 429, auch mit dem richtigen."""
    settings, store, _, client = flow
    verifier, challenge = _pkce()
    secret = grafana.read_secret(settings, grafana.CLIENT_SECRET_FILE)
    form = {
        "grant_type": "authorization_code",
        "code": _code(settings, store, challenge),
        "redirect_uri": grafana.redirect_uri(settings),
        "code_verifier": verifier,
    }
    # Richtige Anmeldungen zählen nicht mit.
    for _ in range(12):
        answer = client.post("/g/token", data={"grant_type": "x"}, headers=_basic(secret))
        assert answer.status_code == 400
    for _ in range(10):
        assert client.post("/g/token", data=form, headers=_basic("falsch")).status_code == 401
    blocked = client.post("/g/token", data=form, headers=_basic(secret))
    assert blocked.status_code == 429
    assert blocked.json() == {"error": "invalid_client"}


def test_the_portal_shares_the_api_throttle_with_grafana(tmp_path: Path) -> None:
    """Fehlversuche mit API-Token und Client-Secret zählen zusammen."""
    settings = load_settings_api({**_portal_env(tmp_path), "API_TOKEN": "t" * 40})
    grafana.ensure_secrets(settings.monitoring)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        for _ in range(10):
            wrong = client.get("/api/v1/overview", headers={"Authorization": "Bearer falsch"})
            assert wrong.status_code == 401
        secret = grafana.read_secret(settings.monitoring, grafana.CLIENT_SECRET_FILE)
        answer = client.post("/api/v1/monitoring/grafana/token", headers=_basic(secret))
        assert answer.status_code == 429


def test_codes_and_tokens_expire(flow) -> None:
    settings, store, clock, client = flow
    verifier, challenge = _pkce()
    secret = grafana.read_secret(settings, grafana.CLIENT_SECRET_FILE)
    form = {
        "grant_type": "authorization_code",
        "code": _code(settings, store, challenge),
        "redirect_uri": grafana.redirect_uri(settings),
        "code_verifier": verifier,
    }
    clock.now += grafana_login.CODE_SECONDS + 1
    assert client.post("/g/token", data=form, headers=_basic(secret)).status_code == 400
    form["code"] = _code(settings, store, challenge)
    token = client.post("/g/token", data=form, headers=_basic(secret)).json()["access_token"]
    clock.now += grafana_login.TOKEN_SECONDS + 1
    expired = client.get("/g/userinfo", headers={"Authorization": f"Bearer {token}"})
    assert expired.status_code == 401
    assert client.get("/g/userinfo").status_code == 401


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": "fremd"},
        {"redirect_uri": "https://angreifer.test/login/generic_oauth"},
        {"response_type": "token"},
        {"code_challenge_method": "plain"},
        {"code_challenge": "kurz"},
        {"state": ""},
    ],
)
def test_authorize_refuses_everything_but_grafana(tmp_path: Path, change: dict) -> None:
    settings = bundle(tmp_path)
    _, challenge = _pkce()
    with pytest.raises(grafana_login.LoginError):
        grafana_login.authorize_redirect(
            settings, _params(settings, challenge, **change), user_id=1, login="a", name="A"
        )


def test_authorize_needs_grafana_in_the_bundle(tmp_path: Path) -> None:
    settings = bundle(tmp_path, grafana_public_url="")
    with pytest.raises(grafana_login.LoginError):
        grafana_login.authorize_redirect(
            settings, _params(bundle(tmp_path), "c" * 43), user_id=1, login="a", name="A"
        )


# --- Im Portal --------------------------------------------------------------------------------


def _portal_env(tmp_path: Path) -> dict[str, str]:
    return {
        **base_env(tmp_path),
        "BASE_URL": "https://portal.example.test",
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:9",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:9",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:8090/api/v1/monitoring/metrics",
        "MONITORING_GRAFANA_URL": "http://127.0.0.1:9",
        "MONITORING_GRAFANA_PUBLIC_URL": PUBLIC,
    }


def test_the_portal_signs_in_to_grafana_from_its_session(tmp_path: Path) -> None:
    settings = load_settings_api(_portal_env(tmp_path))
    grafana.ensure_secrets(settings.monitoring)
    verifier, challenge = _pkce()
    params = _params(settings.monitoring, challenge)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        # Ohne Sitzung geht es zur Anmeldung des Portals, nicht zu Grafana.
        anonymous = client.get(
            "/monitoring/grafana/authorize", params=params, follow_redirects=False
        )
        assert not anonymous.headers.get("location", "").startswith(PUBLIC)
        assert login(client).status_code == 303
        alerts = client.get("/monitoring/").text
        assert 'href="/monitoring/grafana"' in alerts
        button = client.get("/monitoring/grafana", follow_redirects=False)
        assert button.status_code == 303
        assert button.headers["location"] == PUBLIC + "/"
        answer = client.get("/monitoring/grafana/authorize", params=params, follow_redirects=False)
        assert answer.status_code == 303
        code = parse_qs(urlsplit(answer.headers["location"]).query)["code"][0]
        secret = grafana.read_secret(settings.monitoring, grafana.CLIENT_SECRET_FILE)
        token = client.post(
            "/api/v1/monitoring/grafana/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": grafana.redirect_uri(settings.monitoring),
                "code_verifier": verifier,
            },
            headers=_basic(secret),
        )
        assert token.status_code == 200
        info = client.get(
            "/api/v1/monitoring/grafana/userinfo",
            headers={"Authorization": "Bearer " + token.json()["access_token"]},
        )
        assert info.json()["login"] == "admin"
        assert info.json()["role"] == "Viewer"
        bad = client.get(
            "/monitoring/grafana/authorize",
            params={**params, "redirect_uri": "https://angreifer.test/"},
            follow_redirects=False,
        )
        assert bad.status_code == 400
        assert "angreifer" not in bad.headers.get("location", "")
        # Die Endpunkte stehen nicht in der Beschreibung der API.
        assert "grafana" not in client.get("/api").text.lower().split("grafana-dashboards")[0]


def test_without_grafana_there_is_no_button_and_no_endpoint(tmp_path: Path) -> None:
    env = _portal_env(tmp_path)
    del env["MONITORING_GRAFANA_PUBLIC_URL"]
    settings = load_settings_api(env)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        assert login(client).status_code == 303
        assert 'href="/monitoring/grafana"' not in client.get("/monitoring/").text
        assert client.get("/monitoring/grafana", follow_redirects=False).status_code == 404
        assert client.post("/api/v1/monitoring/grafana/token").status_code == 404


# --- Admin-Konto (seit 3.38.1) ----------------------------------------------------------------


class _FakeGrafana:
    """Grafana-API für das Admin-Konto: kennt genau ein Konto, anfangs unter ``login``."""

    def __init__(self, login: str, password: str) -> None:
        import http.server
        import threading

        fake = self
        self.login = login
        self.password = password
        self.calls: list[tuple[str, str]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def _who(self) -> str:
                raw = self.headers.get("Authorization", "").partition(" ")[2]
                user, _, secret = base64.b64decode(raw).decode().partition(":")
                return user if secret == fake.password and user == fake.login else ""

            def _send(self, status: int, body: object = None) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                fake.calls.append(("GET", self.path))
                if not self._who():
                    return self._send(401, {"message": "invalid username or password"})
                if self.path == "/api/user":
                    return self._send(200, {"login": fake.login})
                if self.path.startswith("/api/users/lookup"):
                    return self._send(200, {"id": 1, "email": "admin@localhost", "name": ""})
                return self._send(404)

            def do_PUT(self) -> None:
                fake.calls.append(("PUT", self.path))
                if not self._who():
                    return self._send(401)
                length = int(self.headers.get("Content-Length", "0"))
                fake.login = json.loads(self.rfile.read(length))["login"]
                return self._send(200, {"message": "User updated"})

            def log_message(self, *args: object) -> None:
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_the_admin_account_no_longer_collides_with_the_portal_admin(tmp_path: Path) -> None:
    ini = _ini(grafana.grafana_ini(inputs(tmp_path)))
    assert ini["security"]["admin_user"] == "infraportal-admin"
    assert ini["metrics"]["basic_auth_username"] == "infraportal-admin"


def test_an_old_admin_account_is_renamed_once(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    grafana.ensure_secrets(settings)
    fake = _FakeGrafana("admin", grafana.read_secret(settings, grafana.ADMIN_PASSWORD_FILE))
    try:
        settings = replace(settings, grafana_url=fake.url)
        assert grafana.ensure_admin_login(settings) == ""
        assert fake.login == "infraportal-admin"
        assert ("PUT", "/api/users/1") in fake.calls
        fake.calls.clear()
        assert grafana.ensure_admin_login(settings) == ""
        assert fake.calls == [("GET", "/api/user")]
    finally:
        fake.close()


def test_a_wrong_password_is_named_without_values(tmp_path: Path) -> None:
    settings = bundle(tmp_path)
    grafana.ensure_secrets(settings)
    fake = _FakeGrafana("admin", "ein-anderes-kennwort")
    try:
        note = grafana.ensure_admin_login(replace(settings, grafana_url=fake.url))
        assert note.startswith("Grafana: Das Admin-Konto infraportal-admin meldet sich nicht an")
        assert "kennwort" not in note
        assert not any(method == "PUT" for method, _ in fake.calls)
    finally:
        fake.close()


def test_an_unreachable_grafana_gives_no_note(tmp_path: Path) -> None:
    settings = bundle(tmp_path, grafana_url="http://127.0.0.1:9")
    grafana.ensure_secrets(settings)
    assert grafana.ensure_admin_login(settings) == ""


def test_the_init_container_does_not_walk_into_grafanas_folders() -> None:
    """Seit 3.38.2: Grafana legt im Volume Ordner an, die nur sein Konto lesen darf; ein
    "chown -R" als root ohne DAC_READ_SEARCH endete dort mit Exit 1,
    und das Portal startete nicht."""
    compose = (Path(__file__).resolve().parents[2] / "deploy/docker/docker-compose.yml").read_text(
        encoding="utf-8"
    )
    init = compose[compose.index("  monitoring-init:") : compose.index("  prometheus:")]
    command = init[init.index("entrypoint:") : init.index("restart:")]
    assert "chown 10001:10001 /grafana" in command
    recursive = command[command.index("chown -R") : command.index("&&")]
    assert "/grafana" not in recursive
    assert "cap_add:\n      - CHOWN\n" in init


def test_the_installer_starts_grafana_with_the_current_ini() -> None:
    """Seit 3.38.3: nicht nur warten, bis grafana.ini existiert, sondern bis sie nach dem Start
    des Portals geschrieben ist, und am Ende neu starten, wenn sie neuer ist als Grafana."""
    script = (Path(__file__).resolve().parents[2] / "deploy/windows-iis/install.ps1").read_text(
        encoding="utf-8-sig"
    )
    started = script.index("$portalStartedAt = Get-Date")
    assert started < script.index("Start-ScheduledTask -TaskName $TaskName\n")
    assert "(Get-Item $grafanaIni).LastWriteTime -lt $portalStartedAt" in script
    assert "(Get-Item $grafanaIni).LastWriteTime -gt $grafanaProcess.StartTime" in script


def test_the_portal_calls_grafana_under_its_sub_page(tmp_path: Path) -> None:
    """Seit 3.39.0: Mit serve_from_sub_path antwortet Grafana nur unter /grafana."""
    settings = bundle(tmp_path, grafana_public_url="https://portal.example.test/grafana")
    grafana.ensure_secrets(settings)
    fake = _FakeGrafana(
        "infraportal-admin", grafana.read_secret(settings, grafana.ADMIN_PASSWORD_FILE)
    )
    try:
        # Der nachgestellte Server kennt nur Pfade ohne /grafana; es zählt, wohin das Portal fragt.
        grafana.ensure_admin_login(replace(settings, grafana_url=fake.url))
        assert fake.calls[0] == ("GET", "/grafana/api/user")
    finally:
        fake.close()


def test_the_installer_makes_grafana_a_sub_page_by_default() -> None:
    """Seit 3.39.0: ohne -GrafanaPort Unterseite /grafana/ mit Regel in der web.config des
    Portals; die Website auf eigenem Port nur mit -GrafanaPort <Port>."""
    root = Path(__file__).resolve().parents[2]
    script = (root / "deploy/windows-iis/install.ps1").read_text(encoding="utf-8-sig")
    template = (root / "deploy/windows-iis/web.config.template").read_text(encoding="utf-8")
    assert "[int] $GrafanaPort = -1" in script
    assert '"https://$HostName/grafana"' in script
    assert "http://127.0.0.1:3000/grafana{R:1}" in script
    assert "<!--__GRAFANA__-->" in template
    assert "<!--__GRAFANA_LOCATION__-->" in template
    # Vor der Regel, die alles an das Portal gibt.
    assert template.index("<!--__GRAFANA__-->") < template.index("infraportal-reverse-proxy")
    assert "elseif ($grafanaOwnPort) {" in script


def test_the_installer_checks_the_port_only_for_its_own_site() -> None:
    """Seit 3.39.1: 3.39.0 fragte mit der Unterseite Port -1 ab, und install.ps1 brach ab. Jede
    Verwendung von $GrafanaPort als Port steht im Zweig für den eigenen Port."""
    script = (Path(__file__).resolve().parents[2] / "deploy/windows-iis/install.ps1").read_text(
        encoding="utf-8-sig"
    )
    start = script.index("# --- 5c. Grafana")
    end = script.index("# --- 5d.")
    block = script[start:end]
    own_port = block.index("if ($grafanaOwnPort) {")
    for use in ("-LocalPort $GrafanaPort", ":${GrafanaPort}:", "-Port $GrafanaPort"):
        assert block.index(use) > own_port, use
    assert "    if ($grafanaWanted) {" not in block
