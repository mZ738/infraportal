"""Patch-Stand und Speicherplatz-Prognose für alle Server auf einmal (seit 2.1.0)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo

from .. import teamscope
from ..forecast import Forecast, Sample, forecast
from .models import SystemRecord
from .patchstate import PatchState, TopRevision, assess, top_revisions
from .repositories import SystemRepository
from .updates import UpdateCount


@dataclass(frozen=True)
class HealthSettings:
    """Schwellen aus Verwaltung → Server / Systeme."""

    patch_grace_days: int = 14
    uptime_warn_days: int = 45
    forecast_window_days: int = 30
    forecast_warn_days: int = 30
    forecast_jump_percent: int = 10


@dataclass(frozen=True)
class Health:
    patch: PatchState
    forecasts: dict[str, Forecast] = field(default_factory=dict)
    """Prognose je Laufwerk (Name des Laufwerks)."""

    @property
    def soonest(self) -> tuple[str, Forecast] | None:
        """Das Laufwerk, das zuerst voll ist; None ohne eine Prognose in Tagen."""
        dated = [(name, f) for name, f in self.forecasts.items() if f.days is not None]
        return min(dated, key=lambda item: item[1].days or 0) if dated else None

    def filling(self, within_days: int) -> bool:
        soonest = self.soonest
        return soonest is not None and (soonest[1].days or 0) <= within_days


class HealthService:
    def __init__(
        self, repository: SystemRepository, settings: HealthSettings, *, zone: tzinfo = UTC
    ) -> None:
        self._repository = repository
        self.settings = settings
        self._zone = zone
        """Zeitzone des Portals: „Heute“ für den Patchday ist der Tag dort (bis 4.11.0 UTC)."""

    def assess(self, systems: list[SystemRecord], now: datetime) -> dict[int, Health]:
        """Stand je Server; ``systems`` sind alle Server, weil der Vergleich über alle geht.
        Für einen auf Teams Eingeschränkten sind es nur seine; verglichen wird trotzdem mit
        allen, sonst hinge der Patch-Stand eines Servers davon ab, wer ihn ansieht."""
        if teamscope.current() is None:
            tops = top_revisions(systems, self._repository.revision_first_seen(), now)
        else:
            tops = self._all_tops(now)
        since = now - timedelta(days=self.settings.forecast_window_days)
        return self._assess(systems, tops, self._repository.disk_history(since), now)

    def assess_one(self, system: SystemRecord, now: datetime) -> Health:
        """Stand eines Servers für seine Seite (seit 2.5.1): Der Vergleich der Revisionen
        braucht von den übrigen Servern nur Build und Revision, die Prognose nur die
        Messungen dieses Servers. Ergebnis wie ``assess(alle)[system.id]``."""
        tops = self._all_tops(now)
        since = now - timedelta(days=self.settings.forecast_window_days)
        history = self._repository.disk_history(since, system.id)
        return self._assess([system], tops, history, now)[system.id]

    def _all_tops(self, now: datetime) -> dict[str, TopRevision]:
        with teamscope.unrestricted():
            return top_revisions(
                self._repository.revisions(), self._repository.revision_first_seen(), now
            )

    def _assess(
        self,
        systems: list[SystemRecord],
        tops: dict,
        history: dict[int, dict[str, list[Sample]]],
        now: datetime,
    ) -> dict[int, Health]:
        settings = self.settings
        # Seit 3.59.0: offene Updates aus dem SCCM-Client, nur für Server, die sie melden.
        open_updates = self._repository.update_counts(now)
        nothing_open = UpdateCount()
        today = now.astimezone(self._zone).date()
        result: dict[int, Health] = {}
        for system in systems:
            patch = assess(
                system,
                tops.get(system.os_build),
                now,
                grace_days=settings.patch_grace_days,
                uptime_warn_days=settings.uptime_warn_days,
                updates=open_updates.get(system.id, nothing_open)
                if system.updates_reported
                else None,
                today=today,
            )
            samples = history.get(system.id, {})
            forecasts = {
                disk.name: forecast(
                    samples.get(disk.name, ()),
                    now,
                    window_days=settings.forecast_window_days,
                    jump_percent=settings.forecast_jump_percent,
                )
                for disk in system.disks
            }
            result[system.id] = Health(patch, forecasts)
        return result


__all__ = ["Health", "HealthService", "HealthSettings", "Sample"]
