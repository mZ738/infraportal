"""Ein Automic im Speicher: beantwortet die Abfragen der Anwendung wie die AE REST API.

Aufbau der Antworten: ``total``,
``data``, ``hasmore``, ``limitreached``; Blättern mit ``start_at_run_id``; Felder klein mit
Unterstrich; Zeiten als ``2026-12-03T01:00:00Z``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from infraportal.automic.config import AutomicSettings

TOKEN = "automic-test-token-" + "x" * 12
URL = "https://automic.example.test/ae/api/v1"
SETTINGS = AutomicSettings(url=URL, client=100, token=TOKEN)
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def stamp(moment: datetime | None) -> str | None:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def row(
    run_id: int,
    name: str = "JOBS.BEISPIEL",
    *,
    type: str = "JOBS",
    status: int = 1900,
    activation: datetime = NOW - timedelta(hours=1),
    start: datetime | None = None,
    end: datetime | bool | None = True,
    estimated: int = 0,
    status_text: str = "ENDED_OK - ended normally",
    agent: str = "AGENT01",
) -> dict:
    """Eine Ausführung wie in der Antwort der Instanz; ``end=True`` heißt 5 Minuten nach Start."""
    started = start or activation
    if end is True:
        end = started + timedelta(minutes=5)
    return {
        "name": name,
        "type": type,
        "run_id": run_id,
        "status": status,
        "status_icon": "x",
        "status_text": status_text,
        "runtime": 300 if end else 0,
        "start_type": "",
        "activation_time": stamp(activation),
        "start_time": stamp(started),
        "end_time": stamp(end) if end else None,
        "agent": agent,
        "platform_text": "Windows",
        "hirarchical_parent": 0,
        "parent": 0,
        "reference_run_id": 0,
        "user": "AUTOMIC/BEISPIEL",
        "estimated_runtime": estimated,
        "activator": 0,
        "priority": 0,
        "return_code": 0 if status == 1900 else 1,
        "queue": "CLIENT_QUEUE",
    }


@dataclass
class FakeAutomic:
    """Transport der Anwendung (``AutomicClient.transport``) ohne Netz."""

    runs: list[dict] = field(default_factory=list)
    status: int = 200
    """Statt einer Antwort dieser HTTP-Status (401, 403, 500)."""
    body: bytes | None = None
    """Statt einer Antwort genau diese Bytes."""
    started_run_id: int = 0
    requests: list[tuple[str, str, dict[str, str], bytes | None]] = field(default_factory=list)
    reports: dict[int, dict[str, list[str] | None]] = field(default_factory=dict)
    """Seit 3.50.0: je run_id die Reports, Typ → Seiten; ``None`` heißt extern (is_db false)."""

    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
        verify: bool,
    ) -> tuple[int, bytes]:
        self.requests.append((method, url, dict(headers), body))
        if self.status != 200:
            return self.status, b""
        if self.body is not None:
            return 200, self.body
        parts = urlsplit(url)
        if "/reports" in parts.path:
            return self.report(parts.path, parse_qs(parts.query))
        if method == "POST":
            return 200, json.dumps({"run_id": self.started_run_id}).encode()
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        return 200, json.dumps(self.page(query)).encode()

    def report(self, path: str, query: dict[str, list[str]]) -> tuple[int, bytes]:
        """Wie die Referenz 24.4: Liste mit type, is_db, is_xml; Seiten mit Nummer > start_at."""
        pieces = path.split("/")
        at = pieces.index("executions")
        found = self.reports.get(int(pieces[at + 1]), {})
        if pieces[-1] == "reports":
            rows = [
                {"type": kind, "is_db": pages is not None, "is_xml": False, "end_timestamp": None}
                for kind, pages in found.items()
            ]
            return 200, json.dumps(rows).encode()
        pages = found.get(pieces[-1])
        if pages is None:
            return 404, b""
        start = int(query.get("start_at", ["1"])[0])
        size = int(query.get("max_results", ["1"])[0])
        rows = [
            {"page": number, "content": text}
            for number, text in enumerate(pages, start=1)
            if number > start
        ][:size]
        return 200, json.dumps(rows).encode()

    def page(self, query: dict[str, str]) -> dict:
        size = int(query.get("max_results", "50"))
        option = query.get("time_frame_option")
        rows = sorted(self.runs, key=lambda r: (r["activation_time"], r["run_id"]), reverse=True)
        if option in ("activation", "end"):
            key = "activation_time" if option == "activation" else "end_time"
            low, high = query["time_frame_from"], query["time_frame_to"]
            rows = [r for r in rows if r[key] and low <= r[key] <= high]
        if "start_at_run_id" in query:
            # Die nächste Seite beginnt nach der run_id des letzten Eintrags.
            after = int(query["start_at_run_id"])
            index = next(i for i, r in enumerate(rows) if r["run_id"] == after)
            rows = rows[index + 1 :]
        chunk = rows[:size]
        return {
            "total": len(rows),
            "data": chunk,
            "hasmore": len(rows) > size,
            "limitreached": False,
        }

    def queries(self) -> list[dict[str, str]]:
        return [
            {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
            for method, url, _h, _b in self.requests
            if method == "GET"
        ]
