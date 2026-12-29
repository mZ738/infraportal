"""Rückmeldung zu Aufträgen: Zeigt das AD schon, was beantragt wurde? (docs/ad-berechtigungen.md)

Ein Hintergrundlauf liest die Mitglieder der Gruppen, zu denen es offene Aufträge gibt, und hält
fest, wann er einen Auftrag zum ersten Mal umgesetzt vorfand. Es zählt die direkte Mitgliedschaft:
Nur sie ändert ein Auftrag. Verschickt wird nichts, und ins AD schreibt das Portal auch hier nicht.

Die Last am AD ist begrenzt: nur Aufträge der letzten :data:`WINDOW`, höchstens
:data:`MAX_GROUPS_PER_RUN` Gruppen je Lauf, je Gruppe eine Abfrage für alle ihre Aufträge.
Antwortet eine Domäne nicht, fragt derselbe Lauf dort nicht weiter; der alte Stand bleibt.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from .. import teamscope
from ..db import Database, utc_now
from ..integrations.ldap.directory import AdGroup, AdUser, DirectoryError
from ..jobs import JOB_AD_ORDERS, record_job, run_periodic
from .repository import AdRepository, Order

logger = logging.getLogger("infraportal.adperm.verify")

WINDOW = timedelta(days=14)
"""So lange nach dem Senden prüft das Portal einen Auftrag; länger als jede Schwelle
(``AD_ORDER_LATE_HOURS``, höchstens 240 Stunden)."""
TICK_SECONDS = 30 * 60
LATE_INTERVAL = timedelta(hours=12)
"""Abstand der Prüfungen, sobald ein Auftrag als nicht umgesetzt gilt."""
MAX_GROUPS_PER_RUN = 40

OPEN, DONE, LATE, UNKNOWN = "open", "done", "late", "unknown"


class OrderDirectory(Protocol):
    def find_group(self, name: str, domain: str) -> AdGroup | None: ...

    def members(self, group: str, domain: str) -> list[AdUser]: ...


@dataclass(frozen=True)
class OrderState:
    state: str
    reason: str = ""
    """Nur bei „nicht prüfbar“: warum."""


def order_state(order: Order, late_hours: int, now: datetime) -> OrderState:
    """Was die Liste zu einem Auftrag sagt. „Nicht umgesetzt“ heißt er erst, wenn eine Prüfung
    **nach** der Schwelle ihn nicht vorfand; ohne Antwort des AD bleibt er offen."""
    if order.done_at is not None:
        return OrderState(DONE)
    if not order.domain:
        return OrderState(UNKNOWN, "Domäne nicht eindeutig")
    if order.problem:
        return OrderState(UNKNOWN, order.problem)
    late = order.created_at + timedelta(hours=late_hours)
    if order.checked_at is not None and order.checked_at >= late:
        return OrderState(LATE)
    if order.created_at < now - WINDOW:
        return OrderState(UNKNOWN, "nicht rechtzeitig geprüft")
    return OrderState(OPEN)


def _due(order: Order, late_hours: int, now: datetime) -> bool:
    if order.checked_at is None or order.checked_at < order.created_at + timedelta(
        hours=late_hours
    ):
        return True
    return now - order.checked_at >= LATE_INTERVAL


class OrderCheck:
    def __init__(
        self,
        directory: OrderDirectory,
        repository: AdRepository,
        database: Database,
        late_hours: int,
        *,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._directory = directory
        self._repository = repository
        self._database = database
        self._late_hours = late_hours
        self._now = now

    @teamscope.unrestricted()
    def run(self) -> str:
        ok, summary = self._check()
        record_job(self._database, JOB_AD_ORDERS, ok=ok, summary=summary)
        return summary

    def _check(self) -> tuple[bool, str]:
        now = self._now()
        groups: dict[tuple[str, str], list[Order]] = {}
        for order in self._repository.open_orders(now - WINDOW):
            if order.domain and _due(order, self._late_hours, now):
                key = (order.domain.casefold(), order.ad_group.casefold())
                groups.setdefault(key, []).append(order)
        if not groups:
            return True, "keine offenen Aufträge"
        # Am längsten ungeprüfte Gruppen zuerst: So kommt jede dran, auch über der Obergrenze.
        never = now - 2 * WINDOW
        chosen = sorted(
            groups.values(), key=lambda orders: min(o.checked_at or never for o in orders)
        )[:MAX_GROUPS_PER_RUN]
        failed_domains: dict[str, str] = {}
        done = checked = skipped = 0
        for orders in chosen:
            domain, name = orders[0].domain, orders[0].ad_group
            if domain.casefold() in failed_domains:
                skipped += 1
                continue
            try:
                # members() liefert für eine unbekannte Gruppe eine leere Liste; ohne diese Frage
                # gälte jedes Entfernen als umgesetzt.
                group = self._directory.find_group(name, domain)
                members = self._directory.members(name, domain) if group is not None else []
            except DirectoryError as exc:
                logger.warning("Aufträge der AD-Berechtigungen nicht geprüft: %s", exc)
                failed_domains[domain.casefold()] = str(exc)
                skipped += 1
                continue
            ids = [order.id for order in orders]
            checked += len(ids)
            if group is None:
                self._repository.mark_checked(ids, now, problem="Gruppe im AD nicht gefunden")
                continue
            direct = {user.sam.casefold() for user in members if not user.via}
            finished = [
                order.id
                for order in orders
                if (order.username.casefold() in direct) == (order.action == "ADD")
            ]
            self._repository.mark_checked(ids, now)
            self._repository.mark_done(finished, now)
            done += len(finished)
        text = f"{checked} offene Aufträge geprüft, {done} umgesetzt"
        if skipped:
            text += f", {skipped} Gruppen nicht gelesen"
        return not skipped, text


async def run_order_check(check: OrderCheck) -> None:
    await run_periodic(JOB_AD_ORDERS, check.run, interval=TICK_SECONDS, first_delay=240, log=logger)
