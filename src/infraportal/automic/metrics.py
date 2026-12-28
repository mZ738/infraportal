"""Messwerte der Anwendung „Automic“ für Prometheus und Grafana (seit 3.40.0).

Objektnamen stehen nur in den Reihen betroffener Läufe und Jobs (Fehler, Hänger, Ausbleiben),
nicht für alle Läufe: Jede Kombination von Labels ist in Prometheus eine
eigene Reihe.
"""

from __future__ import annotations

from collections.abc import Callable

from ..integrations.prometheus.exposition import Family
from .agents import AgentServer
from .config import AutomicSettings
from .evaluate import Evaluation

REASON_AUTH = "anmeldung"
REASON_REACH = "erreichbarkeit"


def _server_labels(
    server_of: Callable[[str], AgentServer | None] | None, agent: str
) -> dict[str, object]:
    """Seit 4.13.0: ``server`` und ``server_id``, wenn der Agent zu einem Server gehört.

    Über ``server_id`` gehört der Alarm zum Server (Baustein „Alarme meiner Server“, Zustellung
    an Person und Vertretung). Ohne Zuordnung fehlen beide Labels: Die Reihe ist dann dieselbe
    wie vor 4.13.0."""
    server = server_of(agent) if server_of is not None else None
    return {"server": server.name, "server_id": server.id} if server is not None else {}


def automic_families(
    evaluation: Evaluation,
    settings: AutomicSettings,
    server_of: Callable[[str], AgentServer | None] | None = None,
) -> list[Family]:
    """``server_of`` (seit 4.13.0): Agent → Server, wie ``ServerIndex.find``; ``None`` = keine
    Zuordnung."""
    configured = Family("portal_automic_configured", "1, wenn die Anbindung an Automic steht")
    configured.add(1 if settings.enabled else 0)
    if not settings.enabled:
        return [configured]
    fetch_ok = Family(
        "portal_automic_fetch_ok", "1, wenn der letzte Abruf aus Automic gelang, sonst 0"
    )
    failures = Family(
        "portal_automic_fetch_failures",
        "Gescheiterte Abrufe aus Automic in Folge; reason ist anmeldung (HTTP 401/403) oder"
        " erreichbarkeit",
    )
    last_fetch = Family(
        "portal_automic_last_fetch_timestamp_seconds",
        "Letzter gelungener Abruf aus Automic als Unixzeit",
    )
    last_activation = Family(
        "portal_automic_last_activation_timestamp_seconds",
        "Letzte Aktivierung eines Laufs im Mandanten als Unixzeit (Grundlage der Stille)",
    )
    runs = Family(
        "portal_automic_runs_last_day",
        "Läufe der letzten 24 Stunden je Typ und Zustand (ok, failed, running, other)",
    )
    hour = Family(
        "portal_automic_runs_last_hour",
        "Aktivierungen der letzten Stunde je Typ und Zustand",
    )
    failed = Family(
        "portal_automic_run_failed",
        "Fehlgeschlagener oder blockierter Lauf (1), bis ein späterer Lauf desselben Objekts"
        " gelingt",
    )
    failed_at = Family(
        "portal_automic_run_failed_timestamp_seconds",
        "Ende (sonst Aktivierung) eines fehlgeschlagenen oder blockierten Laufs als Unixzeit;"
        " daraus nimmt der Alarm den Zeitpunkt des Ereignisses",
    )
    overdue = Family(
        "portal_automic_run_overdue_seconds",
        "Laufzeit eines Laufs über seiner Grenze (Schätzung mal Faktor oder feste Grenze);"
        " limit_seconds ist die Grenze",
    )
    absent = Family(
        "portal_automic_job_absent_seconds",
        "Sekunden seit der letzten Aktivierung eines Jobs, der über seinen gelernten Takt hinaus"
        " ausbleibt",
    )
    watched = Family(
        "portal_automic_jobs_watched", "Jobs mit gelerntem Takt (Grundlage des Ausbleibens)"
    )
    unusual = Family(
        "portal_automic_run_unusual_seconds",
        "Laufzeit eines Laufs weit außerhalb der eigenen Statistik (seit 3.67.0); kind = lang"
        " (läuft noch) oder kurz (jüngster gelungener Lauf), median_seconds aus den letzten"
        " 30 gelungenen Läufen",
    )
    fetch_ok.add(1 if evaluation.failures_in_a_row == 0 and evaluation.fetched else 0)
    if evaluation.failures_in_a_row:
        failures.add(
            evaluation.failures_in_a_row,
            reason=REASON_AUTH if evaluation.auth_failed else REASON_REACH,
        )
    else:
        failures.add(0, reason=REASON_REACH)
    if evaluation.last_success is not None:
        last_fetch.add(int(evaluation.last_success.timestamp()))
    if evaluation.last_activation is not None:
        last_activation.add(int(evaluation.last_activation.timestamp()))
    for (kind, state), count in sorted(evaluation.counts.items()):
        runs.add(count, type=kind or "none", state=state)
    for (kind, state), count in sorted(evaluation.last_hour.items()):
        hour.add(count, type=kind or "none", state=state)
    for run in evaluation.failed:
        failed.add(
            1,
            name=run.name,
            type=run.type,
            run_id=run.run_id,
            status=run.status,
            status_text=run.status_text,
            sachgebiet=settings.team_of(run.name),
            **_server_labels(server_of, run.agent),
        )
        failed_at.add(int((run.end_time or run.activation_time).timestamp()), run_id=run.run_id)
    for item in evaluation.overdue:
        overdue.add(
            int(item.elapsed.total_seconds()),
            name=item.run.name,
            type=item.run.type,
            run_id=item.run.run_id,
            limit_seconds=int(item.limit.total_seconds()),
            sachgebiet=settings.team_of(item.run.name),
            **_server_labels(server_of, item.run.agent),
        )
    for job in evaluation.absent:
        absent.add(
            int(job.since.total_seconds()),
            name=job.name,
            type=job.type,
            usual_seconds=int(job.median.total_seconds()),
            sachgebiet=settings.team_of(job.name),
            **_server_labels(server_of, job.agent),
        )
    watched.add(evaluation.watched)
    for item in evaluation.unusual:
        unusual.add(
            item.seconds,
            name=item.run.name,
            type=item.run.type,
            run_id=item.run.run_id,
            kind=item.kind,
            median_seconds=int(item.profile.median),
            sachgebiet=settings.team_of(item.run.name),
            **_server_labels(server_of, item.run.agent),
        )
    return [
        configured,
        fetch_ok,
        failures,
        last_fetch,
        last_activation,
        runs,
        hour,
        failed,
        failed_at,
        overdue,
        absent,
        watched,
        unusual,
    ]
