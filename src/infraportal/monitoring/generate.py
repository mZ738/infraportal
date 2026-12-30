"""Konfiguration von Prometheus und Alertmanager erzeugen, schreiben und neu laden (seit 3.0.0).

Alle Dateien liegen unter ``MONITORING_CONFIG_DIR``; Prometheus und Alertmanager sehen den Ordner
unter demselben Pfad (Docker: gemeinsames Volume, Windows: derselbe Ordner). Geschrieben wird als
JSON: YAML 1.2 liest JSON, und das Portal braucht keine YAML-Bibliothek. Secrets (Token der
Abfrage, SMTP-Passwort, Workflow-URLs, Webhook-Token) stehen in eigenen Dateien unter
``secrets/``, auf die die Konfiguration nur verweist.
"""

from __future__ import annotations

import base64
import hashlib
import html
import http.client
import json
import logging
import os
import secrets
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import __version__
from ..certificates.config import SmtpConfig
from ..config import MONITORING_APP
from ..integrations.http import open_without_redirect
from ..notifications.routing import (
    Personal,
    admin_receiver_routes,
    once,
    owner_routes,
    subscription_routes,
    test_receiver_id,
    user_receiver_name,
)
from .config import MonitoringSettings
from .correlation import inhibit_rules, sap_inhibit_rules
from .probes import Check, ProbeTarget, blackbox_modules, file_sd
from .receivers import (
    KIND_EMAIL,
    KIND_TEAMS,
    SEVERITY_CRITICAL,
    Receiver,
)
from .rules import (
    COLLECTOR_DOWN,
    PARENT_DOWN,
    SERVER_DOWN,
    TEST_ALERT,
    WATCHDOG,
    RuleInputs,
    rule_file,
)

logger = logging.getLogger(__name__)

PROMETHEUS_FILE = "prometheus/prometheus.yml"
RULES_FILE = "prometheus/rules.yml"
ALERTMANAGER_FILE = "alertmanager/alertmanager.yml"
TEMPLATE_FILE = "alertmanager/portal.tmpl"
TOKEN_FILE = "secrets/scrape-token"  # noqa: S105 - Pfad, kein Wert
# Seit 3.3.0: Prometheus verlangt eine Anmeldung (Basic Auth). Das Passwort erzeugt das Portal;
# in web.yml steht nur sein bcrypt-Hash, so wie Prometheus es verlangt.
WEB_FILE = "prometheus/web.yml"
# Seit 3.9.0: Ziele und Module der aktiven Prüfungen (Blackbox Exporter).
TARGETS_FILE = "prometheus/blackbox-targets.json"
BLACKBOX_FILE = "blackbox/blackbox.yml"
PROMETHEUS_PASSWORD_FILE = "secrets/prometheus-password"  # noqa: S105 - Pfad, kein Wert
PROMETHEUS_USER = "portal"
"""Für die eigenen Aufrufe des Portals (Neuladen, Zustand)."""
READ_USER = "token"
"""Für Grafana und andere, die nur lesen: Passwort ist ein API-Token „nur lesen“ für Monitoring."""
BCRYPT_MAX_BYTES = 72
"""bcrypt prüft höchstens so viele Bytes; ein längeres Passwort wäre nur zum Teil geprüft."""
SMTP_PASSWORD_FILE = "secrets/smtp-password"  # noqa: S105 - Pfad, kein Wert
NULL_RECEIVER = "keiner"
GROUP_BY = ("server", "alertname")
"""So bündelt der Alertmanager Alarme zu einer Nachricht."""
WATCHDOG_RECEIVER = "watchdog"
_HEADER = (
    "# Erzeugt vom Infrastruktur-Portal {version}. Nicht von Hand ändern: Änderungen gehen\n"
    "# beim nächsten Abgleich verloren. Einstellungen und Ziele: Anwendung Monitoring.\n"
)
KEEP_FIRING = "30m"
"""Hält Alarme aus Daten des Portals über einen Ausfall (z. B. Update mit Migration) hinweg.
Länger fällt, unterdrückt der Alarm „Portal nicht abfragbar“ die übrigen (inhibit_rules).
Er selbst wird nicht gehalten: Er kommt von Prometheus und unterdrückte die übrigen sonst noch
eine halbe Stunde, nachdem das Portal wieder da ist."""
PORTAL_DOWN = "PortalNichtAbfragbar"


def receiver_name(receiver: Receiver) -> str:
    return f"ziel-{receiver.id}"


def _secret_file(prefix: str, kind: str) -> str:
    return f"secrets/{prefix}-{kind}"


@dataclass(frozen=True)
class GenerateInputs:
    settings: MonitoringSettings
    rules: RuleInputs
    receivers: Sequence[Receiver]
    receiver_secrets: Callable[[Receiver], tuple[str, str]]
    smtp: SmtpConfig | None
    base_url: str | None
    probes: Sequence[ProbeTarget] = ()
    """Ziele der aktiven Prüfungen (seit 3.9.0); nur mit Blackbox Exporter geschrieben."""
    checks: Sequence[Check] = ()
    """Eingetragene Prüfungen: HTTP mit Suchwort braucht je ein eigenes Modul."""
    personal: Personal = field(default_factory=Personal)
    """Eigene Ziele und Abonnements der Benutzer (seit 3.44.0)."""
    user_receiver_secrets: Callable[[Receiver], tuple[str, str]] | None = None
    dependencies: Sequence[tuple[str, tuple[str, ...]]] = ()
    """Seit 3.67.0: (Server, Server, von denen er abhängt) für die Unterdrückung."""
    sap_dependencies: Sequence[tuple[str, tuple[str, ...]]] = ()
    """Seit 3.69.0: (SID, Server seiner HANA samt Vorgängern) für die Unterdrückung."""


@dataclass
class Rendered:
    files: dict[str, str] = field(default_factory=dict)
    secret_files: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def _dump(data: object) -> str:
    return (
        _HEADER.format(version=__version__) + json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )


def load_generated(path: Path) -> Any:
    """Liest eine von ``_dump`` geschriebene Datei zurück (ohne die Kopfzeilen mit ``#``)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return json.loads("\n".join(line for line in lines if not line.startswith("#")))


def _path(settings: MonitoringSettings, relative: str) -> str:
    return str(settings.directory / relative)


def _blackbox_job(settings: MonitoringSettings) -> dict[str, object]:
    """Prometheus fragt je Ziel den Blackbox Exporter: Ziel und Modul kommen aus der Zieldatei."""
    blackbox = urlsplit(settings.blackbox_url)
    return {
        "job_name": "blackbox",
        "scheme": blackbox.scheme,
        "metrics_path": "/probe",
        "scrape_interval": "1m",
        "scrape_timeout": "15s",
        "file_sd_configs": [{"files": [_path(settings, TARGETS_FILE)], "refresh_interval": "1m"}],
        "relabel_configs": [
            {"source_labels": ["__address__"], "target_label": "__param_target"},
            {"source_labels": ["module"], "target_label": "__param_module"},
            {"source_labels": ["__param_target"], "target_label": "instance"},
            {"target_label": "__address__", "replacement": blackbox.netloc},
        ],
    }


def prometheus_config(settings: MonitoringSettings) -> dict[str, object]:
    scrape = urlsplit(settings.scrape_url)
    alertmanager = urlsplit(settings.alertmanager_url)
    return _with_probes(
        settings,
        {
            "global": {"scrape_interval": "1m", "evaluation_interval": "1m"},
            "alerting": {
                "alertmanagers": [
                    {
                        "scheme": alertmanager.scheme,
                        "path_prefix": alertmanager.path or "/",
                        "static_configs": [{"targets": [alertmanager.netloc]}],
                    }
                ]
            },
            "rule_files": [_path(settings, RULES_FILE)],
            "scrape_configs": [
                {
                    "job_name": "portal",
                    "scheme": scrape.scheme,
                    "metrics_path": scrape.path or "/",
                    "scrape_interval": "1m",
                    "scrape_timeout": "30s",
                    "authorization": {
                        "type": "Bearer",
                        "credentials_file": _path(settings, TOKEN_FILE),
                    },
                    "static_configs": [{"targets": [scrape.netloc]}],
                }
            ],
        },
    )


def _with_probes(settings: MonitoringSettings, config: dict[str, object]) -> dict[str, object]:
    if settings.probes:
        config["scrape_configs"].append(_blackbox_job(settings))  # type: ignore[attr-defined]
    return config


def _with_keep_firing(data: dict[str, object]) -> dict[str, object]:
    for group in data["groups"]:  # type: ignore[index]
        for rule in group["rules"]:
            if rule["alert"] not in (WATCHDOG, PORTAL_DOWN):
                rule.setdefault("keep_firing_for", KEEP_FIRING)
    return data


def template_text(base_url: str | None) -> str:
    """Titel und Text für Teams und E-Mail, auf Deutsch."""
    ack = (
        f"\n\n[Im Portal ansehen und quittieren]({base_url}/{MONITORING_APP}/)" if base_url else ""
    )
    return (
        '{{ define "portal.title" }}'
        '{{ if eq .Status "resolved" }}Behoben{{ else }}'
        '{{ if eq .CommonLabels.severity "critical" }}Kritisch'
        '{{ else if eq .CommonLabels.alertname "'
        + WATCHDOG
        + '" }}Lebenszeichen{{ else }}Warnung{{ end }}{{ end }}: '
        '{{ if eq .Status "resolved" }}'
        "{{ if eq (len .Alerts.Resolved) 1 }}{{ range .Alerts.Resolved }}"
        "{{ .Annotations.summary }}{{ end }}{{ else }}{{ len .Alerts.Resolved }} Alarme{{ end }}"
        "{{ else }}"
        "{{ if eq (len .Alerts.Firing) 1 }}{{ range .Alerts.Firing }}"
        "{{ .Annotations.summary }}{{ end }}{{ else }}{{ len .Alerts.Firing }} Alarme{{ end }}"
        "{{ end }}"
        "{{ with .CommonLabels.server }} ({{ . }}){{ end }}"
        "{{ end }}\n"
        '{{ define "portal.text" }}'
        "{{ range .Alerts.Firing }}"
        '- {{ if eq .Labels.severity "critical" }}**kritisch**'
        '{{ else if eq .Labels.severity "warning" }}Warnung{{ else }}Hinweis{{ end }}: '
        "{{ .Annotations.summary }}"
        "{{ if .Annotations.hint }}. {{ .Annotations.hint }}{{ end }}"
        "{{ if .Annotations.url }} [Öffnen]({{ .Annotations.url }}){{ end }}"
        "{{ if .Annotations.runbook_url }} [Runbook]({{ .Annotations.runbook_url }}){{ end }}\n"
        "{{ end }}"
        "{{ range .Alerts.Resolved }}- behoben: {{ .Annotations.summary }}\n{{ end }}"
        + ack
        + "{{ end }}\n"
        + _mail_templates(base_url)
    )


_MAIL_FONT = "font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1f2933"


def _mail_templates(base_url: str | None) -> str:
    """E-Mail (seit 3.50.2): eigener Nur-Text-Teil ohne Markdown und ein HTML-Teil.

    Bis 3.50.1 bekam die E-Mail den Text für Teams; Mailprogramme zeigten ``**kritisch**`` und
    ``[Öffnen](…)`` wörtlich. Den HTML-Teil rendert der Alertmanager mit html/template: Werte aus
    Alarmen werden dort maskiert, Adressen in ``href`` geprüft.
    """
    portal = f"{base_url}/{MONITORING_APP}/" if base_url else ""
    text_ack = f"\nIm Portal ansehen und quittieren: {portal}\n" if portal else ""
    html_ack = (
        '<p style="margin:16px 0 0"><a href="' + html.escape(portal, quote=True) + '">'
        "Im Portal ansehen und quittieren</a></p>"
        if portal
        else ""
    )
    return (
        '{{ define "portal.mail.text" }}'
        "{{ range .Alerts.Firing }}"
        '- {{ if eq .Labels.severity "critical" }}KRITISCH'
        '{{ else if eq .Labels.severity "warning" }}Warnung{{ else }}Hinweis{{ end }}: '
        "{{ .Annotations.summary }}"
        "{{ if .Annotations.hint }}. {{ .Annotations.hint }}{{ end }}"
        "{{ if .Annotations.url }}\n  {{ .Annotations.url }}{{ end }}"
        "{{ if .Annotations.runbook_url }}\n  Runbook: {{ .Annotations.runbook_url }}{{ end }}\n"
        "{{ end }}"
        "{{ range .Alerts.Resolved }}- behoben: {{ .Annotations.summary }}\n{{ end }}"
        + text_ack
        + "{{ end }}\n"
        '{{ define "portal.mail.html" }}'
        f'<div style="{_MAIL_FONT}">'
        '<table role="presentation" cellpadding="0" cellspacing="0"'
        ' style="border-collapse:collapse">'
        "{{ range .Alerts.Firing }}<tr>"
        '<td style="padding:4px 12px 4px 0;vertical-align:top;white-space:nowrap">'
        '{{ if eq .Labels.severity "critical" }}'
        '<strong style="color:#b42318">Kritisch</strong>'
        '{{ else if eq .Labels.severity "warning" }}'
        '<strong style="color:#93570a">Warnung</strong>'
        "{{ else }}<strong>Hinweis</strong>{{ end }}</td>"
        '<td style="padding:4px 0;vertical-align:top">{{ .Annotations.summary }}'
        "{{ if .Annotations.hint }}. {{ .Annotations.hint }}{{ end }}"
        '{{ if .Annotations.url }} <a href="{{ .Annotations.url }}">Öffnen</a>{{ end }}'
        "{{ if .Annotations.runbook_url }}"
        ' <a href="{{ .Annotations.runbook_url }}">Runbook</a>{{ end }}'
        "</td></tr>{{ end }}"
        "{{ range .Alerts.Resolved }}<tr>"
        '<td style="padding:4px 12px 4px 0;vertical-align:top;white-space:nowrap">'
        '<strong style="color:#1a7f37">Behoben</strong></td>'
        '<td style="padding:4px 0;vertical-align:top">{{ .Annotations.summary }}</td>'
        "</tr>{{ end }}"
        "</table>" + html_ack + "</div>"
        "{{ end }}\n"
    )


def _smtp_global(smtp: SmtpConfig, settings: MonitoringSettings) -> dict[str, object]:
    data: dict[str, object] = {
        "smtp_smarthost": f"{smtp.host}:{smtp.port}",
        "smtp_from": smtp.sender,
        "smtp_require_tls": smtp.security == "starttls",
    }
    if smtp.security == "tls":
        data["smtp_force_implicit_tls"] = True
    if smtp.username:
        data["smtp_auth_username"] = smtp.username
    if smtp.password:
        data["smtp_auth_password_file"] = _path(settings, SMTP_PASSWORD_FILE)
    return data


def _configs(
    receiver: Receiver,
    inputs: GenerateInputs,
    rendered: Rendered,
    *,
    prefix: str = "",
    secrets_of: Callable[[Receiver], tuple[str, str]] | None = None,
) -> dict[str, list[dict[str, object]]]:
    settings = inputs.settings
    prefix = prefix or f"ziel-{receiver.id}"
    if receiver.kind == KIND_EMAIL:
        if inputs.smtp is None:
            rendered.problems.append(
                f"Ziel {receiver.name}: E-Mail braucht einen SMTP-Server (Verwaltung → "
                "Anbindungen, Abschnitt Mailserver)."
            )
            return {}
        return {
            "email_configs": [
                {
                    "to": receiver.address,
                    "send_resolved": True,
                    "headers": {"Subject": '{{ template "portal.title" . }}'},
                    # Seit 3.50.2 eigene Vorlagen: Der Text für Teams trägt Markdown.
                    "html": '{{ template "portal.mail.html" . }}',
                    "text": '{{ template "portal.mail.text" . }}',
                }
            ]
        }
    try:
        url, token = (secrets_of or inputs.receiver_secrets)(receiver)
    except Exception as exc:  # SecretError: Schlüsseldatei fehlt oder passt nicht
        rendered.problems.append(
            f"Ziel {receiver.name}: Adresse nicht lesbar ({type(exc).__name__})"
        )
        return {}
    if not url:
        rendered.problems.append(f"Ziel {receiver.name}: keine Adresse hinterlegt")
        return {}
    url_file = _secret_file(prefix, "url")
    rendered.secret_files[url_file] = url
    if receiver.kind == KIND_TEAMS:
        return {
            "msteamsv2_configs": [
                {
                    "send_resolved": True,
                    "webhook_url_file": _path(settings, url_file),
                    "title": '{{ template "portal.title" . }}',
                    "text": '{{ template "portal.text" . }}',
                }
            ]
        }
    config: dict[str, object] = {
        "send_resolved": True,
        "url_file": _path(settings, url_file),
        "timeout": "10s",
    }
    if token:
        token_file = _secret_file(prefix, "token")
        rendered.secret_files[token_file] = token
        config["http_config"] = {
            "authorization": {"type": "Bearer", "credentials_file": _path(settings, token_file)}
        }
    return {"webhook_configs": [config]}


def alertmanager_config(inputs: GenerateInputs, rendered: Rendered) -> dict[str, object]:
    settings = inputs.settings
    receivers: list[dict[str, object]] = [{"name": NULL_RECEIVER}]
    routes: list[dict[str, object]] = []
    watchdog_configs: dict[str, list[dict[str, object]]] = {}
    repeat_critical = f"{settings.repeat_critical_minutes}m"
    repeat_warning = f"{settings.repeat_warning_hours}h"

    active = [r for r in inputs.receivers if r.enabled]
    for receiver in active:
        configs = _configs(receiver, inputs, rendered)
        if not configs:
            continue
        name = receiver_name(receiver)
        receivers.append({"name": name, **configs})
        # Testnachricht nur an dieses Ziel, sofort, jede für sich (nonce) und ohne „Behoben“
        # hinterher: eigener Empfänger mit send_resolved aus.
        quiet = {
            key: [{**config, "send_resolved": False} for config in value]
            for key, value in configs.items()
        }
        receivers.append({"name": f"{name}-test", **quiet})
        routes.append(
            {
                "receiver": f"{name}-test",
                "matchers": [f'alertname="{TEST_ALERT}"', f'receiver_id="{receiver.id}"'],
                "group_by": ["receiver_id", "nonce"],
                "group_wait": "0s",
                "repeat_interval": "24h",
            }
        )
        if receiver.watchdog:
            for key, value in configs.items():
                watchdog_configs.setdefault(key, []).extend(value)

    # Seit 3.44.0: eigene Ziele der Benutzer, jedes mit Testroute; danach die Abonnements.
    personal = inputs.personal
    user_names: dict[int, str] = {}
    for receiver in personal.receivers:
        if not receiver.enabled or inputs.user_receiver_secrets is None:
            continue
        name = user_receiver_name(receiver)
        configs = _configs(
            receiver,
            inputs,
            rendered,
            prefix=name,
            secrets_of=inputs.user_receiver_secrets,
        )
        if not configs:
            continue
        user_names[receiver.id] = name
        receivers.append({"name": name, **configs})
        quiet = {
            key: [{**config, "send_resolved": False} for config in value]
            for key, value in configs.items()
        }
        receivers.append({"name": f"{name}-test", **quiet})
        routes.append(
            {
                "receiver": f"{name}-test",
                "matchers": [
                    f'alertname="{TEST_ALERT}"',
                    f'receiver_id="{test_receiver_id(receiver)}"',
                ],
                "group_by": ["receiver_id", "nonce"],
                "group_wait": "0s",
                "repeat_interval": "24h",
            }
        )
    # Je Ziel ein Block, in dem die erste passende Route gewinnt (routing.once): Wer für einen
    # Server verantwortlich ist und ihn abonniert hat, bekommt den Alarm so nur einmal.
    mine = owner_routes(
        personal, user_names, repeat_critical=repeat_critical, repeat_warning=repeat_warning
    )
    for subscription in personal.active():
        if subscription.user_receiver_id in user_names:
            mine.extend(
                subscription_routes(
                    subscription,
                    user_names[subscription.user_receiver_id],
                    repeat_critical=repeat_critical,
                    repeat_warning=repeat_warning,
                )
            )
    for name in user_names.values():
        block = [route for route in mine if route["receiver"] == name]
        routes.extend(once(block, nowhere=NULL_RECEIVER, group_by=GROUP_BY))

    if watchdog_configs:
        receivers.append({"name": WATCHDOG_RECEIVER, **watchdog_configs})
    routes.append(
        {
            "receiver": WATCHDOG_RECEIVER if watchdog_configs else NULL_RECEIVER,
            "matchers": [f'alertname="{WATCHDOG}"'],
            "group_by": ["alertname"],
            "group_wait": "0s",
            "repeat_interval": "24h",
        }
    )
    for receiver in active:
        name = receiver_name(receiver)
        if not any(r["name"] == name for r in receivers):
            continue
        if receiver.id in personal.monitor_receivers_with_subscriptions():
            # Seit 3.44.0: Ein Ziel mit Abonnements bekommt nur noch, was diese treffen.
            routes.extend(
                once(
                    admin_receiver_routes(
                        personal,
                        receiver,
                        name,
                        repeat_critical=repeat_critical,
                        repeat_warning=repeat_warning,
                    ),
                    nowhere=NULL_RECEIVER,
                    group_by=GROUP_BY,
                )
            )
            continue
        routes.append(
            {
                "receiver": name,
                "matchers": ['source="portal"', 'severity="critical"'],
                "repeat_interval": repeat_critical,
                "continue": True,
            }
        )
        if receiver.min_severity != SEVERITY_CRITICAL:
            routes.append(
                {
                    "receiver": name,
                    "matchers": ['source="portal"', 'severity="warning"'],
                    "repeat_interval": repeat_warning,
                    "continue": True,
                }
            )

    config: dict[str, object] = {
        "global": _smtp_global(inputs.smtp, settings) if inputs.smtp else {},
        "templates": [_path(settings, TEMPLATE_FILE)],
        "route": {
            "receiver": NULL_RECEIVER,
            "group_by": list(GROUP_BY),
            "group_wait": f"{settings.group_wait_seconds}s",
            "group_interval": f"{settings.group_interval_minutes}m",
            "repeat_interval": repeat_warning,
            "routes": routes,
        },
        "inhibit_rules": [
            {
                # Kritisch verdrängt die Warnung derselben Sache.
                "source_matchers": ['severity="critical"'],
                "target_matchers": ['severity="warning"'],
                "equal": ["alertname", "server", "disk", "certificate", "endpoint"],
            },
            {
                # Erreicht Prometheus das Portal nicht, fehlen dessen Daten: keine Flut aus
                # Entwarnungen und neuen Alarmen, nur dieser eine Alarm (und das Lebenszeichen).
                "source_matchers": [f'alertname="{PORTAL_DOWN}"'],
                "target_matchers": [
                    'source="portal"',
                    f'alertname!~"{PORTAL_DOWN}|{WATCHDOG}"',
                ],
                "equal": [],
            },
            {
                # Seit 3.9.0: Ist der Server selbst nicht erreichbar (Heartbeat), sagen seine
                # übrigen Alarme nichts mehr.
                "source_matchers": [f'alertname="{SERVER_DOWN}"'],
                "target_matchers": ['source="portal"', f'alertname!="{SERVER_DOWN}"'],
                "equal": ["server"],
            },
            {
                # Fällt der Server aus, von dem andere abhängen, bleiben deren Prüfungen still.
                "source_matchers": [f'alertname="{PARENT_DOWN}"'],
                "target_matchers": ['source="portal"', f'alertname!="{PARENT_DOWN}"'],
                "equal": ["parent"],
            },
            {
                # Seit 3.10.0: Meldet ein Zulieferer nicht, sagen die letzten Ergebnisse seiner
                # Server nichts mehr.
                "source_matchers": [f'alertname="{COLLECTOR_DOWN}"'],
                "target_matchers": ['source="portal"', f'alertname!="{COLLECTOR_DOWN}"'],
                "equal": ["collector"],
            },
            # Seit 3.67.0: Fällt ein Server in der Kette „Hängt ab von“ aus, schweigen alle
            # Alarme der Server darunter, nicht nur ihre Erreichbarkeit.
            *inhibit_rules(inputs.dependencies),
            # Seit 3.69.0: SAP-Systeme hängen von den Servern ihrer HANA-Datenbanken ab.
            *sap_inhibit_rules(inputs.sap_dependencies),
        ],
        "receivers": receivers,
    }
    if inputs.smtp and inputs.smtp.password:
        rendered.secret_files[SMTP_PASSWORD_FILE] = inputs.smtp.password
    return config


def render_all(inputs: GenerateInputs) -> Rendered:
    rendered = Rendered()
    settings = inputs.settings
    rendered.files[PROMETHEUS_FILE] = _dump(prometheus_config(settings))
    rendered.files[RULES_FILE] = _dump(_with_keep_firing(rule_file(inputs.rules)))
    rendered.files[TEMPLATE_FILE] = template_text(inputs.base_url)
    rendered.files[ALERTMANAGER_FILE] = _dump(alertmanager_config(inputs, rendered))
    if settings.probes:
        # Zieldatei als JSON, wie Prometheus sie für file_sd liest: ohne Kopfzeile.
        rendered.files[TARGETS_FILE] = (
            json.dumps(file_sd(inputs.probes), ensure_ascii=False, indent=1) + "\n"
        )
        rendered.files[BLACKBOX_FILE] = _dump(blackbox_modules(inputs.checks))
    if not any(r.enabled for r in inputs.receivers):
        rendered.problems.append("Kein Ziel eingerichtet: Alarme werden nicht verschickt.")
    return rendered


def _write(path: Path, content: str, *, secret: bool) -> bool:
    """Schreibt nur bei Änderung, atomar über eine Datei daneben; True, wenn geändert."""
    data = content.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if secret else 0o640)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.replace(temporary, path)
    return True


def ensure_scrape_token(settings: MonitoringSettings) -> str:
    """Token, mit dem Prometheus das Portal abfragt; beim ersten Mal erzeugt."""
    path = settings.directory / TOKEN_FILE
    try:
        token = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        token = ""
    if len(token) >= 32:
        return token
    token = secrets.token_urlsafe(48)
    _write(path, token, secret=True)
    return token


def ensure_prometheus_password(settings: MonitoringSettings) -> str:
    """Passwort für die Anmeldung an Prometheus (seit 3.3.0); beim ersten Mal erzeugt."""
    path = settings.directory / PROMETHEUS_PASSWORD_FILE
    try:
        password = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        password = ""
    if len(password) >= 32:
        return password
    password = secrets.token_urlsafe(32)
    _write(path, password, secret=True)
    return password


def read_prometheus_password(settings: MonitoringSettings) -> str:
    try:
        return (settings.directory / PROMETHEUS_PASSWORD_FILE).read_text(encoding="ascii").strip()
    except OSError:
        return ""


def ensure_web_config(settings: MonitoringSettings, read_token: str = "") -> str:
    """Schreibt ``web.yml`` mit den bcrypt-Hashes der Anmeldung; liefert einen Hinweis oder "".

    Zwei Benutzer: ``portal`` mit dem Passwort, das das Portal selbst erzeugt, und ``token`` mit
    dem Lese-Token als Passwort (nur, wenn eines angelegt ist; seit 4.0.0 ein API-Token „nur
    lesen“ für Monitoring). Ein bcrypt-Hash trägt ein
    zufälliges Salz und sähe bei jedem Abgleich anders aus; die Datei bleibt deshalb stehen,
    solange ihre Hashes zu den Passwörtern passen. Prometheus liest sie bei jeder Anfrage neu,
    ein Neuladen ist nicht nötig.
    """
    import bcrypt

    problem = ""
    wanted = {PROMETHEUS_USER: ensure_prometheus_password(settings).encode("ascii")}
    token = read_token.encode("utf-8")
    if len(token) > BCRYPT_MAX_BYTES:
        problem = (
            f"Lese-Token länger als {BCRYPT_MAX_BYTES} Zeichen: Der Benutzer „{READ_USER}“ an "
            "Prometheus ist deshalb aus."
        )
    elif token:
        wanted[READ_USER] = token
    path = settings.directory / WEB_FILE
    try:
        users = load_generated(path)["basic_auth_users"]
        same = set(users) == set(wanted) and all(
            bcrypt.checkpw(password, users[name].encode("ascii"))
            for name, password in wanted.items()
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        same = False
    if not same:
        hashed = {
            name: bcrypt.hashpw(password, bcrypt.gensalt(rounds=10)).decode("ascii")
            for name, password in wanted.items()
        }
        _write(path, _dump({"basic_auth_users": hashed}), secret=False)
    return problem


def prometheus_auth(settings: MonitoringSettings) -> dict[str, str]:
    """Kopfzeile für die eigenen Aufrufe des Portals an Prometheus; leer ohne Passwort."""
    password = read_prometheus_password(settings)
    if not password:
        return {}
    raw = f"{PROMETHEUS_USER}:{password}".encode("ascii")
    return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


def read_scrape_token(settings: MonitoringSettings) -> str:
    try:
        return (settings.directory / TOKEN_FILE).read_text(encoding="ascii").strip()
    except OSError:
        return ""


@dataclass(frozen=True)
class WriteResult:
    prometheus_changed: bool
    alertmanager_changed: bool
    digest: str
    blackbox_changed: bool = False


def write_all(
    settings: MonitoringSettings, rendered: Rendered, *, read_token: str = ""
) -> WriteResult:
    ensure_scrape_token(settings)
    # Vor allen anderen Dateien: Die Installation wartet auf web.yml, bevor sie Prometheus startet.
    problem = ensure_web_config(settings, read_token)
    if problem and problem not in rendered.problems:
        rendered.problems.append(problem)
    base = settings.directory
    changed: set[str] = set()
    for relative, content in rendered.files.items():
        if _write(base / relative, content, secret=False):
            changed.add(relative)
    for relative, content in rendered.secret_files.items():
        if _write(base / relative, content, secret=True):
            changed.add(relative)
    # Secret-Dateien entfernter Ziele aufräumen.
    secret_dir = base / "secrets"
    if secret_dir.is_dir():
        for path in secret_dir.glob("ziel-*"):
            if f"secrets/{path.name}" not in rendered.secret_files:
                path.unlink(missing_ok=True)
                changed.add(f"secrets/{path.name}")
    if SMTP_PASSWORD_FILE not in rendered.secret_files:
        smtp = base / SMTP_PASSWORD_FILE
        if smtp.exists():
            smtp.unlink()
            changed.add(SMTP_PASSWORD_FILE)
    digest = hashlib.sha256(
        "".join(f"{k}\0{v}\0" for k, v in sorted(rendered.files.items())).encode("utf-8")
    ).hexdigest()[:12]
    prometheus = {PROMETHEUS_FILE, RULES_FILE, TOKEN_FILE}
    # Die Zieldatei liest Prometheus von selbst neu; die Module braucht der Blackbox Exporter.
    quiet = {TARGETS_FILE, BLACKBOX_FILE}
    return WriteResult(
        prometheus_changed=bool(changed & prometheus),
        alertmanager_changed=bool(changed - prometheus - quiet),
        digest=digest,
        blackbox_changed=BLACKBOX_FILE in changed,
    )


def reload(url: str, timeout: float = 10.0, headers: dict[str, str] | None = None) -> str:
    """POST auf ``/-/reload``; liefert einen leeren Text oder eine wertfreie Fehlermeldung.

    ``headers`` trägt seit 3.3.0 die Anmeldung für Prometheus (``prometheus_auth``).
    """
    request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
        f"{url}/-/reload", method="POST", data=b"", headers=headers or {}
    )
    try:
        with open_without_redirect(request, timeout=timeout) as response:
            response.read(2048)
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            # Nur der Status: Die Rohmeldung (z. B. der Fehler in der Konfiguration) steht im
            # Protokoll von Prometheus bzw. Alertmanager, nicht im Portal (AGENTS.md).
            return f"HTTP {exc.code}, Einzelheiten im Protokoll des Dienstes"
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        return f"nicht erreichbar ({type(exc).__name__})"
    return ""
