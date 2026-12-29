"""Zugriff auf die API v2 des Alertmanagers und den Zustand von Prometheus (seit 3.0.0).

Nur das Portal spricht mit dem Alertmanager; seine Oberfläche bleibt lokal. Fehlermeldungen
nennen nur Art und Status, keine Antwort des Servers ungefiltert (die Antworten enthalten keine
Secrets, aber Labels aus fremden Daten).
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .. import teamscope
from ..integrations.http import open_without_redirect
from .maintenance_scope import TEAM_LABEL, Scope, from_matchers
from .rules import OCCURRED_ANNOTATION, TEST_ALERT

MAX_RESPONSE = 8 * 1024 * 1024


class BundleError(Exception):
    """Alertmanager oder Prometheus nicht erreichbar oder mit Fehler; Text ohne Secrets.

    ``status`` ist der HTTP-Status der Antwort, 0 ohne Antwort."""

    def __init__(self, text: str, *, status: int = 0) -> None:
        super().__init__(text)
        self.status = status


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.replace("Z", "+00:00")
    # Nanosekunden kürzen, fromisoformat kennt höchstens Mikrosekunden.
    if "." in text:
        head, tail = text.split(".", 1)
        digits = "".join(ch for ch in tail if ch.isdigit())
        zone = tail[len(digits) :]
        text = f"{head}.{digits[:6]}{zone}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


@dataclass(frozen=True)
class Alert:
    fingerprint: str
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: datetime | None
    state: str
    """active, suppressed oder unprocessed."""
    silenced_by: tuple[str, ...]
    inhibited_by: tuple[str, ...]
    began_at: datetime | None = None
    """Frühester Beginn, den das Portal gesehen hat (alertmemory, seit 3.63.0)."""
    receivers: tuple[str, ...] = ()
    """Namen der Empfänger, an die der Alertmanager den Alarm leitet (seit 3.63.0)."""
    claimed_by: str = ""
    """Wer sich des Alarms angenommen hat (alertmemory, seit 3.63.0)."""
    claimed_at: datetime | None = None

    @property
    def name(self) -> str:
        return self.labels.get("alertname", "")

    @property
    def restarted(self) -> bool:
        """Der Alarm begann im Alertmanager später neu, etwa nach einem Neustart des Bündels."""
        return bool(
            self.began_at
            and self.starts_at
            and self.starts_at - self.began_at > timedelta(minutes=1)
        )

    @property
    def occurred_at(self) -> datetime | None:
        """Zeitpunkt des Ereignisses, wenn die Regel ihn als Wert trägt (seit 3.63.0)."""
        try:
            seconds = float(self.annotations.get(OCCURRED_ANNOTATION, ""))
        except ValueError:
            return None
        # 1 steht bei Aufgaben für „Zeitpunkt unbekannt“.
        if not 86400 < seconds < 4102444800:
            return None
        return datetime.fromtimestamp(seconds, UTC)

    @property
    def since(self) -> datetime | None:
        """Für die Spalte „Seit“: das Ereignis, sonst der früheste bekannte Beginn des Alarms."""
        return self.occurred_at or self.began_at or self.starts_at

    @property
    def severity(self) -> str:
        return self.labels.get("severity", "")

    @property
    def summary(self) -> str:
        return self.annotations.get("summary") or self.name

    @property
    def acknowledged(self) -> bool:
        return bool(self.silenced_by)


@dataclass(frozen=True)
class Silence:
    id: str
    matchers: tuple[tuple[str, str, bool], ...]
    """(Name, Wert, ist regulärer Ausdruck)."""
    starts_at: datetime | None
    ends_at: datetime | None
    created_by: str
    comment: str
    state: str
    """active, pending oder expired."""
    unequal: frozenset[str] = frozenset()
    """Seit 4.7.1: Namen der Matcher, die auf Ungleichheit prüfen (``isEqual`` false, etwa
    ``server!="x"``). Das Portal legt solche nie an; sie kommen von Hand aus dem Alertmanager.
    Bis 4.7.0 las das Portal sie wie Gleichheit."""

    @property
    def matcher_text(self) -> str:
        def sign(name: str, regex: bool) -> str:
            if name in self.unequal:
                return "!~" if regex else "!="
            return "=~" if regex else "="

        return ", ".join(
            f"{name}{sign(name, regex)}{value}" for name, value, regex in self.matchers
        )

    @property
    def scope(self) -> Scope | None:
        """Seit 4.6.0: Geltungsbereich, wenn die Stummschaltung eine Wartung ist (ein Server,
        alle Server, ein Sachgebiet); None bei einer Quittierung und (seit 4.7.1) bei jeder
        Stummschaltung mit einem Matcher auf Ungleichheit: Sie gilt nicht für den genannten
        Server, sondern für alle anderen."""
        if self.unequal:
            return None
        return from_matchers(self.matchers)

    @property
    def broad(self) -> str:
        """Seit 4.6.0: „alle Server“ oder „Sachgebiet X“ bei einer Wartung für mehrere Server,
        sonst leer."""
        scope = self.scope
        return scope.title if scope is not None and scope.broad else ""

    @property
    def label(self) -> str:
        """Kurz, wofür die Stummschaltung gilt (Alarm · Server), für Rückverweise (seit 3.57.0)."""
        if self.broad:
            return self.broad
        if self.unequal:
            return self.matcher_text
        wanted = ("alertname", "server", "certificate", "endpoint", "disk")
        values = {name: value for name, value, _ in self.matchers}
        parts = [values[name] for name in wanted if values.get(name)]
        return " · ".join(parts) or self.matcher_text


def _check_id(silence_id: str) -> None:
    if not silence_id or not all(ch.isalnum() or ch == "-" for ch in silence_id):
        raise BundleError("Kennung der Stummschaltung ungültig", status=400)


class ActiveAcks:
    """Aktive Stummschaltungen mit ``#`` im Grund als (Grund, Bezeichnung), für „Weitere
    Einträge, die hierauf verweisen“ auf den Seiten anderer Anwendungen (seit 3.57.0).

    Kurz zwischengespeichert, damit nicht jede Seite den Alertmanager fragt; der Client hat ein
    kurzes Zeitlimit, damit ein ausgefallener Alertmanager keine Seite bremst. Fehler ergeben
    eine leere Liste.

    Die Seiten rendern im Threadpool, also ruft man das hier aus mehreren Threads zugleich. Die
    Sperre hält den Zwischenspeicher zusammen und lässt nur eine Anfrage an den Alertmanager zu;
    die anderen warten und nehmen deren Ergebnis. Sie gehört zum
    Zwischenspeicher und darf mit ihm beim Neuaufbau neu entstehen, daher nicht aus
    ``shared.keep``."""

    def __init__(self, client: AlertmanagerClient, ttl: float = 30.0) -> None:
        self._client = client
        self._ttl = ttl
        self._at: float | None = None
        self._items: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def __call__(self) -> list[tuple[str, str]]:
        with self._lock:
            now = time.monotonic()
            if self._at is not None and now - self._at < self._ttl:
                return self._items
            try:
                silences = self._client.silences()
            except BundleError:
                silences = []
            self._items = [
                (s.comment, s.label) for s in silences if s.state == "active" and "#" in s.comment
            ]
            self._at = time.monotonic()
            return self._items


class AlertmanagerClient:
    def __init__(self, url: str, timeout: float = 10.0) -> None:
        self._url = url.rstrip("/")
        self._timeout = timeout

    def _call(self, method: str, path: str, body: object | None = None) -> object:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
            f"{self._url}{path}",
            method=method,
            data=data,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with open_without_redirect(request, timeout=self._timeout) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
                raise BundleError(
                    f"Alertmanager antwortet mit HTTP {exc.code}", status=exc.code
                ) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise BundleError(f"Alertmanager nicht erreichbar ({type(exc).__name__})") from None
        if len(raw) > MAX_RESPONSE:
            raise BundleError("Antwort des Alertmanagers zu groß")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise BundleError("Antwort des Alertmanagers nicht lesbar") from None

    def status(self) -> dict[str, object]:
        result = self._call("GET", "/api/v2/status")
        return result if isinstance(result, dict) else {}

    def alerts(self) -> list[Alert]:
        """Aktive Alarme; ein auf Sachgebiete Eingeschränkter bekommt nur die seiner Sachgebiete.

        Maßgeblich ist das Label ``sachgebiet`` (seit 3.45.0). Ein Alarm ohne dieses Label
        bleibt ihm verborgen, wie ein Eintrag ohne Sachgebiet.
        """
        scope = teamscope.current()
        result = self._call("GET", "/api/v2/alerts?active=true&silenced=true&inhibited=true")
        alerts: list[Alert] = []
        for item in result if isinstance(result, list) else []:
            status = item.get("status") or {}
            alerts.append(
                Alert(
                    fingerprint=str(item.get("fingerprint", "")),
                    labels={str(k): str(v) for k, v in (item.get("labels") or {}).items()},
                    annotations={
                        str(k): str(v) for k, v in (item.get("annotations") or {}).items()
                    },
                    starts_at=parse_time(item.get("startsAt")),
                    state=str(status.get("state", "")),
                    silenced_by=tuple(status.get("silencedBy") or ()),
                    inhibited_by=tuple(status.get("inhibitedBy") or ()),
                    receivers=tuple(
                        str(r.get("name", ""))
                        for r in item.get("receivers") or ()
                        if isinstance(r, dict)
                    ),
                )
            )
        if scope is not None:
            alerts = [a for a in alerts if scope.allows(a.labels.get(TEAM_LABEL, ""))]
        return alerts

    def silences(self) -> list[Silence]:
        result = self._call("GET", "/api/v2/silences")
        silences: list[Silence] = []
        for item in result if isinstance(result, list) else []:
            silences.append(
                Silence(
                    id=str(item.get("id", "")),
                    matchers=tuple(
                        (str(m.get("name", "")), str(m.get("value", "")), bool(m.get("isRegex")))
                        for m in item.get("matchers") or ()
                    ),
                    # Fehlt ``isEqual`` (ältere Alertmanager), gilt Gleichheit.
                    unequal=frozenset(
                        str(m.get("name", ""))
                        for m in item.get("matchers") or ()
                        if m.get("isEqual") is False
                    ),
                    starts_at=parse_time(item.get("startsAt")),
                    ends_at=parse_time(item.get("endsAt")),
                    created_by=str(item.get("createdBy", "")),
                    comment=str(item.get("comment", "")),
                    state=str((item.get("status") or {}).get("state", "")),
                )
            )
        return silences

    def create_silence(
        self,
        matchers: dict[str, str],
        *,
        hours: float,
        created_by: str,
        comment: str,
        starts_at: datetime | None = None,
        regex: Collection[str] = (),
    ) -> str:
        """``regex`` nennt die Matcher, deren Wert ein regulärer Ausdruck ist (seit 4.6.0, für
        Wartungen aller Server oder eines Sachgebiets); alle anderen vergleichen auf Gleichheit."""
        start = starts_at or datetime.now(UTC)
        body = {
            "matchers": [
                {"name": k, "value": v, "isRegex": k in regex, "isEqual": True}
                for k, v in sorted(matchers.items())
            ],
            "startsAt": _iso(start),
            "endsAt": _iso(start + timedelta(hours=hours)),
            "createdBy": created_by,
            "comment": comment,
        }
        result = self._call("POST", "/api/v2/silences", body)
        return str(result.get("silenceID", "")) if isinstance(result, dict) else ""

    def expire_silence(self, silence_id: str) -> None:
        _check_id(silence_id)
        self._call("DELETE", f"/api/v2/silence/{silence_id}")

    def silence_ended(self, silence_id: str) -> bool:
        """Wirkt die Stummschaltung nicht mehr (abgelaufen, aufgehoben oder unbekannt)?"""
        try:
            _check_id(silence_id)
            current = self._call("GET", f"/api/v2/silence/{silence_id}")
        except BundleError as exc:
            if exc.status in (400, 404, 422):  # keine gültige oder keine bekannte Kennung
                return True
            raise
        status = current.get("status") if isinstance(current, dict) else None
        return isinstance(status, dict) and status.get("state") == "expired"

    def update_comment(self, silence_id: str, comment: str) -> str:
        """Seit 3.57.0: Grund einer aktiven oder geplanten Stummschaltung ändern."""
        return self._change(silence_id, comment=comment)

    def update_end(self, silence_id: str, ends_at: datetime) -> str:
        """Ende einer laufenden Stummschaltung ändern."""
        return self._change(silence_id, endsAt=_iso(ends_at))

    def _change(self, silence_id: str, **changes: str) -> str:
        """Die Stummschaltung geht so zurück, wie der Alertmanager sie liefert (Matcher, Beginn
        und Ende unverändert, auch in voller Genauigkeit), nur mit ``changes``; dann ändert er
        sie an Ort und Stelle. Liefert die Kennung danach (der Alertmanager darf eine neue
        vergeben)."""
        _check_id(silence_id)
        current = self._call("GET", f"/api/v2/silence/{silence_id}")
        if not isinstance(current, dict):
            raise BundleError("Stummschaltung nicht gefunden")
        state = str((current.get("status") or {}).get("state", ""))
        if state == "expired":
            raise BundleError("Stummschaltung ist schon abgelaufen")
        body = {
            "id": silence_id,
            "matchers": current.get("matchers") or [],
            "startsAt": current.get("startsAt"),
            "endsAt": current.get("endsAt"),
            "createdBy": current.get("createdBy", ""),
            "comment": current.get("comment", ""),
            **changes,
        }
        result = self._call("POST", "/api/v2/silences", body)
        return str(result.get("silenceID", "")) if isinstance(result, dict) else silence_id

    def send_test(self, receiver_id: int | str, receiver_name: str, created_by: str) -> None:
        now = datetime.now(UTC)
        self._call(
            "POST",
            "/api/v2/alerts",
            [
                {
                    "labels": {
                        "alertname": TEST_ALERT,
                        "receiver_id": str(receiver_id),
                        "severity": "warning",
                        "source": "portal-test",
                        "nonce": now.strftime("%Y%m%d%H%M%S"),
                    },
                    "annotations": {
                        "summary": f"Testnachricht an {receiver_name}",
                        "hint": f"Ausgelöst von {created_by} im Portal. Keine Handlung nötig.",
                    },
                    "startsAt": _iso(now),
                    "endsAt": _iso(now + timedelta(minutes=5)),
                }
            ],
        )


@dataclass(frozen=True)
class PrometheusState:
    version: str
    reload_ok: bool | None
    last_reload: datetime | None
    portal_up: bool | None
    portal_error: str


def probe_results(
    url: str, timeout: float = 10.0, headers: dict[str, str] | None = None
) -> dict[tuple[str, str, str], tuple[bool, float | None]]:
    """Letztes Ergebnis je Prüfung (seit 3.9.0): (Server, Art, Name) -> (erfolgreich, Sekunden)."""

    def query(expression: str) -> list[dict]:
        request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
            f"{url.rstrip('/')}/api/v1/query?" + urllib.parse.urlencode({"query": expression}),
            headers=headers or {},
        )
        try:
            with open_without_redirect(request, timeout=timeout) as resp:
                data = json.loads(resp.read(MAX_RESPONSE))
        except urllib.error.HTTPError as exc:
            with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
                raise BundleError(f"Prometheus antwortet mit HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            raise BundleError(f"Prometheus nicht erreichbar ({type(exc).__name__})") from None
        result = ((data.get("data") or {}) if isinstance(data, dict) else {}).get("result")
        return result if isinstance(result, list) else []

    def key(item: dict) -> tuple[str, str, str]:
        labels = item.get("metric") or {}
        return (
            str(labels.get("server", "")),
            str(labels.get("check", "")),
            str(labels.get("probe", "")),
        )

    def value(item: dict) -> float | None:
        try:
            return float(item["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    durations = {key(item): value(item) for item in query('probe_duration_seconds{job="blackbox"}')}
    return {
        key(item): (value(item) == 1.0, durations.get(key(item)))
        for item in query('probe_success{job="blackbox"}')
    }


def prometheus_state(
    url: str, timeout: float = 10.0, headers: dict[str, str] | None = None
) -> PrometheusState:
    def get(path: str) -> dict:
        request = urllib.request.Request(  # noqa: S310 - Adresse aus der Installation
            f"{url.rstrip('/')}{path}", headers=headers or {}
        )
        try:
            with open_without_redirect(request, timeout=timeout) as resp:
                data = json.loads(resp.read(MAX_RESPONSE))
        except urllib.error.HTTPError as exc:
            with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
                raise BundleError(f"Prometheus antwortet mit HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            raise BundleError(f"Prometheus nicht erreichbar ({type(exc).__name__})") from None
        return (data.get("data") or {}) if isinstance(data, dict) else {}

    build = get("/api/v1/status/buildinfo")
    config = get("/api/v1/status/runtimeinfo")
    targets = get("/api/v1/targets?state=active")
    portal = [
        t
        for t in targets.get("activeTargets", [])
        if (t.get("labels") or {}).get("job") == "portal"
    ]
    return PrometheusState(
        version=str(build.get("version", "")),
        reload_ok=config.get("reloadConfigSuccess"),
        last_reload=parse_time(config.get("lastConfigTime")),
        portal_up=(portal[0].get("health") == "up") if portal else None,
        # Fehlertexte nennen den Typ, nie die Rohmeldung (AGENTS.md): nur ob es einen gibt.
        portal_error="ja" if portal and portal[0].get("lastError") else "",
    )
