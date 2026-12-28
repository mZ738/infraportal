"""Messwerte der Anwendung „Lizenzen und Zugänge“ für Prometheus und Grafana (seit 3.41.0).

Namen, Zuständige und Server stehen nur in den Reihen betroffener Einträge (Ablauf in der
Frist, fast aufgebraucht, überbucht), nicht für alle: Jede Kombination von Labels ist in
Prometheus eine eigene Reihe. Ausnahme seit 3.42.0: gekauft und genutzt je Lizenz, mit nur
id und name als Labels, für den Verlauf in Grafana. Die Stufe (``level``) rechnet das Portal
aus, weil jeder Eintrag eigene Fristen haben kann.
"""

from __future__ import annotations

from datetime import datetime

from ..db import utc_now
from ..integrations.prometheus.exposition import Family
from .evaluate import LEVEL_OK, Evaluation
from .models import REPORT_OK, REPORT_STALE

KIND_LICENSE, KIND_CREDENTIAL, KIND_POOL = "lizenz", "zugang", "pool"
MAX_SERVERS_LABEL = 200


def _pool(pool_id: int | None) -> str:
    """Label ``pool`` (seit 3.44.0): Kennung wie im Label ``id`` eines Pools, leer ohne Pool. Daran
    hängen Abonnements eines Pools."""
    return f"pool-{pool_id}" if pool_id is not None else ""


def _servers(names: list[str]) -> str:
    text = ", ".join(names)
    return text if len(text) <= MAX_SERVERS_LABEL else text[: MAX_SERVERS_LABEL - 1] + "…"


def license_families(evaluation: Evaluation, now: datetime | None = None) -> list[Family]:
    now = now or utc_now()
    entries = Family(
        "portal_licenses_entries",
        "Einträge je Art (lizenz, zugang) und Stufe (ok, warning, critical)",
    )
    expiring = Family(
        "portal_licenses_expiry_days",
        "Tage bis zum Ablauf eines Eintrags in der Frist (negativ = abgelaufen); level ist"
        " warning oder critical",
    )
    usage = Family(
        "portal_licenses_usage_percent",
        "Genutzt in Prozent des Gekauften für Lizenzen ab der Warnschwelle; level critical heißt"
        " überbucht",
    )
    failures = Family(
        "portal_licenses_fetch_failures",
        "Gescheiterte Abrufe einer automatischen Quelle in Folge (source: ad, azdo; adlock ="
        " Prüfung auf Sperre, seit 3.42.0)",
    )
    # Seit 3.42.0 für alle Lizenzen, mit festen Labels (id, name): Daraus zeichnet Grafana den
    # Verlauf. Eine Lizenz ohne die Zahl hat keine Reihe.
    purchased = Family("portal_licenses_purchased", "Anzahl gekauft je Lizenz")
    used = Family("portal_licenses_used", "Anzahl genutzt je Lizenz")
    for view in evaluation.licenses:
        item = view.item
        if item.purchased is not None:
            purchased.add(item.purchased, id=item.id, name=item.label)
        if item.used is not None:
            used.add(item.used, id=item.id, name=item.label)
    # Seit 3.43.0 auch je Lizenzpool, in denselben Reihen mit kind="pool" und id „pool-<n>“:
    # Die Lizenzen behalten ihre Labels, Grafana zeigt Pools in derselben Auswahl.
    for pool in evaluation.pools:
        labels = {"id": f"pool-{pool.item.id}", "name": pool.item.name, "kind": KIND_POOL}
        if pool.purchased is not None:
            purchased.add(pool.purchased, **labels)
        if pool.used is not None:
            used.add(pool.used, **labels)
    counts: dict[tuple[str, str], int] = {}
    for kind, views in (
        (KIND_LICENSE, evaluation.licenses),
        (KIND_CREDENTIAL, evaluation.credentials),
        (KIND_POOL, evaluation.pools),
    ):
        for level in (LEVEL_OK, "warning", "critical"):
            counts[(kind, level)] = 0
        for view in views:
            counts[(kind, view.level)] += 1
    for (kind, level), count in counts.items():
        entries.add(count, kind=kind, level=level)
    for view in evaluation.due_licenses:
        if view.due.days is None:  # nur bei Stufe ok, die hier nicht vorkommt
            continue
        item = view.item
        expiring.add(
            view.due.days,
            kind=KIND_LICENSE,
            id=item.id,
            name=item.label,
            level=view.due.level,
            responsible=item.responsible,
            servers=_servers([ref.name for ref in item.systems]),
            sachgebiet=item.team,
            pool=_pool(item.pool_id),
            objekt=f"lizenz-{item.id}",
        )
    for view in evaluation.due_credentials:
        if view.due.days is None:  # nur bei Stufe ok, die hier nicht vorkommt
            continue
        item = view.item
        expiring.add(
            view.due.days,
            kind=KIND_CREDENTIAL,
            id=item.id,
            name=item.name,
            level=view.due.level,
            responsible=item.owner,
            servers=_servers([ref.name for ref in item.systems]),
            sachgebiet=item.team,
            objekt=f"zugang-{item.id}",
        )
    for view in evaluation.usage_licenses:
        item = view.item
        usage.add(
            view.usage.percent if view.usage.percent is not None else 0,
            id=item.id,
            name=item.label,
            level=view.usage.level,
            responsible=item.responsible,
            sachgebiet=item.team,
            pool=_pool(item.pool_id),
            objekt=f"lizenz-{item.id}",
        )
    # Seit 3.43.0: Pools ab der Warnschwelle (Mitglieder eines Pools melden keine Auslastung).
    # Abweichendes „gekauft“ der Mitglieder: eigene Reihe, nur für betroffene Pools.
    mismatch = Family(
        "portal_licenses_pool_mismatch",
        "Lizenzpool, dessen Mitglieder verschiedene Werte für gekauft nennen (1); gezählt wird der"
        " höchste",
    )
    for pool in evaluation.pools:
        if pool.usage.level != LEVEL_OK:
            usage.add(
                pool.usage.percent if pool.usage.percent is not None else 0,
                id=f"pool-{pool.item.id}",
                name=pool.item.name,
                level=pool.usage.level,
                responsible=pool.item.responsible,
                kind=KIND_POOL,
                sachgebiet=pool.item.team,
                pool=_pool(pool.item.id),
            )
        if pool.mismatch:
            mismatch.add(
                1,
                id=f"pool-{pool.item.id}",
                name=pool.item.name,
                responsible=pool.item.responsible,
                sachgebiet=pool.item.team,
                pool=_pool(pool.item.id),
            )
    for source, count in sorted(evaluation.failures.items()):
        failures.add(count, source=source)
    # Seit 3.42.0: gesperrte AD-Konten. Eine Reihe nur je gesperrtem Konto (Label-Vielfalt), dazu
    # die Zahl für Kachel und Verlauf.
    locked = Family(
        "portal_licenses_locked",
        "Gesperrtes AD-Konto (1); nur gesperrte, nicht deaktivierte Konten haben eine Reihe",
    )
    locked_count = Family("portal_licenses_locked_accounts", "Zahl der gesperrten AD-Konten")
    for item in evaluation.locked_credentials:
        locked.add(
            1,
            id=item.id,
            name=item.name,
            responsible=item.owner,
            servers=_servers([ref.name for ref in item.systems]),
            sachgebiet=item.team,
            objekt=f"zugang-{item.id}",
        )
    locked_count.add(len(evaluation.locked_credentials))
    # Seit 3.42.0: per API gemeldete Lizenzen. Reihen nur für veraltete Meldungen; dazu die Zahl
    # der gemeldeten Lizenzen je Stand.
    report_age = Family(
        "portal_licenses_report_stale_hours",
        "Stunden seit der letzten Meldung einer per API gemeldeten Lizenz, nur wenn veraltet",
    )
    reports = Family(
        "portal_licenses_reports",
        "Per API gemeldete Lizenzen je Stand (ok, stale)",
    )
    states = {REPORT_OK: 0, REPORT_STALE: 0}
    for view in evaluation.licenses:
        if not view.report:
            continue
        states[view.report] += 1
        item = view.item
        labels = {
            "id": item.id,
            "name": item.label,
            "source": item.source,
            "responsible": item.responsible,
            "sachgebiet": item.team,
            "pool": _pool(item.pool_id),
            "objekt": f"lizenz-{item.id}",
        }
        if view.report == REPORT_STALE:
            hours = (
                round((now - item.reported_at).total_seconds() / 3600, 1)
                if item.reported_at is not None
                else -1
            )
            report_age.add(hours, **labels)
    for state, count in states.items():
        reports.add(count, state=state)
    return [
        entries,
        expiring,
        usage,
        failures,
        purchased,
        used,
        locked,
        locked_count,
        report_age,
        reports,
        mismatch,
    ]
