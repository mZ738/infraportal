"""Angaben für die Seite Info. Enthält nie Secrets, nur ob etwas eingerichtet ist."""

from __future__ import annotations

import platform
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import __version__
from .apitokens import has_tokens
from .build_info import handbook_path, read_build_info
from .config import Settings
from .db import Database, latest_schema_version, sqlite_is_current, utc_now
from .jobs import JOB_TITLES, JobRun, last_runs

# Release-Notizen zeigt das Portal selbst, mit Sprung zur
# installierten Version.
RELEASE_URL = "/info/changes#v{version}"
HANDBOOK_URL = "/info/betriebshandbuch.pdf"


@dataclass(frozen=True)
class Integration:
    title: str
    state: str
    active: bool


@dataclass(frozen=True)
class JobLine:
    title: str
    run: JobRun | None


@dataclass(frozen=True)
class PortalInfo:
    version: str
    release_url: str
    handbook_url: str | None
    commit: str | None
    build_date: str | None
    python: str
    sqlite: str
    sqlite_current: bool
    schema: int
    schema_latest: int
    database_bytes: int
    uptime: str
    apps: tuple[str, ...]
    integrations: tuple[Integration, ...]
    jobs: tuple[JobLine, ...]


def _database_size(path: Path) -> int:
    total = 0
    for candidate in (path, Path(f"{path}-wal")):
        if candidate.is_file():
            total += candidate.stat().st_size
    return total


def format_uptime(seconds: float) -> str:
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days} Tage, {hours} Std."
    if hours:
        return f"{hours} Std., {minutes} Min."
    return f"{minutes} Min."


def _integrations(settings: Settings, api_enabled: bool) -> tuple[Integration, ...]:
    certificates = settings.certificates
    tickets = certificates.tickets
    devops = settings.azure_devops is not None
    backup = settings.backup

    def line(title: str, state: str | None) -> Integration:
        return Integration(title, state or "aus", state is not None)

    return (
        line("Azure DevOps", "eingerichtet" if devops else None),
        line(
            "Tickets für Zertifikate",
            ("automatisch" if tickets.auto else "von Hand") if devops and tickets.project else None,
        ),
        line(
            "Tickets für Firewall-Regeln",
            "eingerichtet" if devops and settings.firewall_tickets.project else None,
        ),
        line(
            "Monitoring (Prometheus, Alertmanager)",
            "eingerichtet" if settings.monitoring.enabled else None,
        ),
        line("API für Skripte", "an" if api_enabled else None),
        line(
            "Backup",
            f"alle {backup.interval_hours} Std., {backup.keep} aufbewahrt" if backup else None,
        ),
    )


def collect_info(settings: Settings, database: Database, started_at: datetime) -> PortalInfo:
    build = read_build_info()
    runs = last_runs(database)
    return PortalInfo(
        version=__version__,
        release_url=RELEASE_URL.format(version=__version__),
        handbook_url=HANDBOOK_URL if handbook_path() else None,
        commit=build.commit,
        build_date=build.date,
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        sqlite_current=sqlite_is_current(),
        schema=database.schema_version(),
        schema_latest=latest_schema_version(),
        database_bytes=_database_size(settings.database_path),
        uptime=format_uptime((utc_now() - started_at).total_seconds()),
        apps=tuple(app.title for app in settings.apps),
        integrations=_integrations(settings, has_tokens(database)),
        jobs=tuple(JobLine(title, runs.get(job)) for job, title in JOB_TITLES.items()),
    )
