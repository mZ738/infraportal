"""Inhalt der Wochenübersicht (seit 3.44.0, docs/benachrichtigungen.md).

Je Abonnement „wöchentlich“ ein oder zwei Abschnitte:

- **Offene Alarme** des Bereichs aus dem Alertmanager, gefiltert wie eine Route
  (``routing.matches``) und nach Schweregrad. Das deckt alle Bereiche ab, auch Support-Ende,
  Patchday, Push-Prüfungen und Automic, die selbst Alarme sind.
- **Vorschau**, was in den nächsten Wochen kommt bzw. sich geändert hat: Ablauf von Lizenzen und
  Zugängen (90 Tage), Ablauf von Zertifikaten (60 Tage), Änderungen an AD-Gruppen (7 Tage).

Die Einträge der Vorschau tragen dieselben Labels wie ihre Alarme, damit dieselben Filter gelten.
"""

from __future__ import annotations

import html
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..certificates.repository import Repository as CertificateRepository
from ..db import Database, from_db_timestamp, to_db_timestamp
from ..monitoring.alertmanager import Alert
from ..monitoring.receivers import SEVERITY_CRITICAL
from ..monitoring.rules import AREA_AD, AREA_CERTIFICATES, AREA_LICENSES, TEST_ALERT
from ..team_term import TERM
from .areas import AREAS
from .routing import LabelValue, matches
from .store import Subscription

LICENSE_DAYS = 90
CERTIFICATE_DAYS = 60
AD_DAYS = 7
MAX_LINES = 50
"""Höchstens so viele Zeilen je Abschnitt; der Rest steht als Zahl darunter."""


@dataclass(frozen=True)
class Line:
    text: str
    link: str = ""
    severity: str = ""


@dataclass(frozen=True)
class RefLink:
    """Ein aufgelöster ``#``-Verweis einer Nachricht (seit 3.64.0, ``notifications/refs.py``)."""

    token: str
    """Schreibweise im Text, z. B. ``#docs/12``."""
    label: str
    """Art des Ziels, z. B. „Dokument“."""
    name: str
    link: str
    """Adresse im Portal; leer ohne ``PORTAL_BASE_URL``."""


@dataclass(frozen=True)
class Section:
    area: str
    title: str
    lines: tuple[Line, ...]
    more: int = 0


@dataclass(frozen=True)
class Upcoming:
    """Ein Eintrag der Vorschau mit den Labels, nach denen Abonnements filtern."""

    area: str
    heading: str
    labels: dict[str, LabelValue]
    line: Line
    sort: str = ""


@dataclass
class Facts:
    """Was einmal je Lauf gelesen wird und für alle Ziele gilt."""

    alerts: list[Alert] | None = None
    """None = Alertmanager nicht gefragt oder nicht erreichbar."""
    alert_problem: str = ""
    upcoming: list[Upcoming] = field(default_factory=list)


def _days(when: date, today: date) -> str:
    diff = (when - today).days
    if diff == 0:
        return "heute"
    if diff == 1:
        return "morgen"
    return f"in {diff} Tagen"


def _link(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}{path}" if base_url else ""


def collect_upcoming(
    database: Database,
    *,
    today: date,
    now: datetime,
    base_url: str,
    enabled: Callable[[str], bool],
    certificate_skip_statuses: Sequence[str] = (),
) -> list[Upcoming]:
    """Vorschau aus den eigenen Tabellen; nur Bereiche, deren Anwendung läuft."""
    items: list[Upcoming] = []
    with database.connect() as conn:
        if enabled(AREAS[AREA_LICENSES].app):
            items += _licenses(conn, today, base_url)
        if enabled(AREAS[AREA_AD].app):
            items += _ad_changes(conn, now, base_url)
    if enabled(AREAS[AREA_CERTIFICATES].app):
        items += _certificates(database, now, base_url, certificate_skip_statuses)
    return items


def _licenses(conn: sqlite3.Connection, today: date, base_url: str) -> list[Upcoming]:
    until = (today + timedelta(days=LICENSE_DAYS)).isoformat()
    heading = f"Ablauf in den nächsten {LICENSE_DAYS} Tagen"
    items: list[Upcoming] = []
    for row in conn.execute(
        "SELECT id, product, ends_on, pool_id, team FROM licenses"
        " WHERE ends_on IS NOT NULL AND ends_on >= ? AND ends_on <= ?",
        (today.isoformat(), until),
    ):
        ends = date.fromisoformat(row["ends_on"])
        labels: dict[str, LabelValue] = {"bereich": AREA_LICENSES, "objekt": f"lizenz-{row['id']}"}
        if row["pool_id"]:
            labels["pool"] = f"pool-{row['pool_id']}"
        if row["team"]:
            labels["sachgebiet"] = row["team"]
        items.append(
            Upcoming(
                AREA_LICENSES,
                heading,
                labels,
                Line(
                    f"Lizenz {row['product']}: läuft ab am {ends:%d.%m.%Y} ({_days(ends, today)})",
                    _link(base_url, f"/licenses/licenses/{row['id']}"),
                ),
                row["ends_on"],
            )
        )
    for row in conn.execute(
        "SELECT id, name, expires_on, team FROM credentials"
        " WHERE expires_on IS NOT NULL AND expires_on >= ? AND expires_on <= ?"
        " AND missing = 0 AND disabled = 0",
        (today.isoformat(), until),
    ):
        ends = date.fromisoformat(row["expires_on"][:10])
        labels = {"bereich": AREA_LICENSES, "objekt": f"zugang-{row['id']}"}
        if row["team"]:
            labels["sachgebiet"] = row["team"]
        items.append(
            Upcoming(
                AREA_LICENSES,
                heading,
                labels,
                Line(
                    f"Zugang {row['name']}: läuft ab am {ends:%d.%m.%Y} ({_days(ends, today)})",
                    _link(base_url, f"/licenses/credentials/{row['id']}"),
                ),
                row["expires_on"][:10],
            )
        )
    return items


def _ad_changes(conn: sqlite3.Connection, now: datetime, base_url: str) -> list[Upcoming]:
    since = to_db_timestamp(now - timedelta(days=AD_DAYS))
    heading = f"Änderungen der letzten {AD_DAYS} Tage"
    items: list[Upcoming] = []
    for row in conn.execute(
        "SELECT c.at, c.kind, c.sam, c.display_name, g.id AS group_id, g.domain, g.name, g.team"
        " FROM adwatch_changes c JOIN adwatch_groups g ON g.id = c.group_id"
        " WHERE c.at >= ? ORDER BY c.at",
        (since,),
    ):
        at = from_db_timestamp(row["at"])
        who = row["sam"] + (f" ({row['display_name']})" if row["display_name"] else "")
        what = "aufgenommen" if row["kind"] == "added" else "entfernt"
        labels: dict[str, LabelValue] = {
            "bereich": AREA_AD,
            "domain": row["domain"],
            "group": row["name"],
        }
        if row["team"]:
            labels["sachgebiet"] = row["team"]
        items.append(
            Upcoming(
                AREA_AD,
                heading,
                labels,
                Line(
                    f"{row['domain']}\\{row['name']}: {who} {what} am {at:%d.%m.%Y}",
                    _link(base_url, f"/adwatch/gruppen/{row['group_id']}"),
                ),
                row["at"],
            )
        )
    return items


def _certificates(
    database: Database, now: datetime, base_url: str, skip_statuses: Sequence[str]
) -> list[Upcoming]:
    repository = CertificateRepository(database)
    horizon = now + timedelta(days=CERTIFICATE_DAYS)
    certificates = [
        cert
        for cert in repository.active_certificates_expiring_before(horizon, skip_statuses)
        if cert.not_after >= now
    ]
    servers: dict[int, set[str]] = {}
    if certificates:
        with database.connect() as conn:
            for row in conn.execute("SELECT certificate_id, system_id FROM certificate_systems"):
                servers.setdefault(row["certificate_id"], set()).add(str(row["system_id"]))
    heading = f"Ablauf in den nächsten {CERTIFICATE_DAYS} Tagen"
    items: list[Upcoming] = []
    for cert in certificates:
        labels: dict[str, LabelValue] = {
            "bereich": AREA_CERTIFICATES,
            "certificate_id": str(cert.id),
            "server_id": frozenset(servers.get(cert.id, set())),
        }
        if cert.metadata.team:
            labels["sachgebiet"] = cert.metadata.team
        if cert.metadata.tenant_list:
            labels["mandanten"] = frozenset(cert.metadata.tenant_list)
        ends = cert.not_after.date()
        items.append(
            Upcoming(
                AREA_CERTIFICATES,
                heading,
                labels,
                Line(
                    f"{cert.display_name}: läuft ab am {ends:%d.%m.%Y} ({_days(ends, now.date())})",
                    _link(base_url, f"/certmanager/certificates/{cert.id}"),
                ),
                cert.not_after.isoformat(),
            )
        )
    return items


def _filters(subscription: Subscription) -> str:
    parts = []
    if subscription.objects:
        parts.append(f"{len(subscription.objects)} ausgewählte Einträge")
    if subscription.team:
        parts.append(f"{TERM.one} {subscription.team}")
    if subscription.tenants:
        parts.append("Mandanten " + ", ".join(subscription.tenants))
    if subscription.min_severity == SEVERITY_CRITICAL:
        parts.append("nur kritisch")
    return f" ({'; '.join(parts)})" if parts else ""


def _cap(area: str, title: str, lines: list[Line]) -> Section:
    return Section(area, title, tuple(lines[:MAX_LINES]), max(0, len(lines) - MAX_LINES))


def sections_for(subscription: Subscription, facts: Facts) -> list[Section]:
    area = AREAS.get(subscription.area)
    if area is None:
        return []
    suffix = _filters(subscription)
    result: list[Section] = []
    if facts.alerts is None:
        if facts.alert_problem:
            result.append(
                Section(
                    area.key,
                    f"{area.title}: offene Alarme{suffix}",
                    (Line(f"nicht verfügbar: {facts.alert_problem}"),),
                )
            )
    else:
        wanted = (
            {"critical"}
            if subscription.min_severity == SEVERITY_CRITICAL
            else {"critical", "warning"}
        )
        found = [
            alert
            for alert in facts.alerts
            if alert.severity in wanted and matches(subscription, alert.labels)
        ]
        found.sort(key=lambda a: (a.severity != "critical", a.summary.casefold()))
        if found:
            lines = [
                Line(
                    ("kritisch: " if alert.severity == "critical" else "Warnung: ")
                    + alert.summary
                    + (" (quittiert)" if alert.acknowledged else ""),
                    alert.annotations.get("url", ""),
                    alert.severity,
                )
                for alert in found
            ]
            result.append(_cap(area.key, f"{area.title}: offene Alarme{suffix}", lines))
    by_heading: dict[str, list[Upcoming]] = {}
    for item in facts.upcoming:
        if item.area == area.key and matches(subscription, item.labels):
            by_heading.setdefault(item.heading, []).append(item)
    for heading, items in by_heading.items():
        items.sort(key=lambda u: u.sort)
        result.append(_cap(area.key, f"{area.title}: {heading}{suffix}", [u.line for u in items]))
    return result


def portal_alerts(alerts: Sequence[Alert]) -> list[Alert]:
    """Abonnierbare Alarme: vom Portal, mit Bereich, keine Testnachricht."""
    return [
        alert
        for alert in alerts
        if alert.labels.get("source") == "portal"
        and alert.labels.get("bereich")
        and alert.name != TEST_ALERT
        and alert.state in ("active", "suppressed")
    ]


# --- Darstellung -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Digest:
    title: str
    intro: str
    sections: tuple[Section, ...]
    base_url: str = ""
    links: tuple[Line, ...] = ()
    """Seit 3.47.0 (Aufgaben): Verweise unter den Abschnitten, z. B. „Meine Aufgaben“."""
    footer: str = "Abonnements ändern"
    """Text des Verweises auf Mein Konto → Benachrichtigungen am Ende."""
    kind: str = "portal.weekly"
    """``type`` der Nachricht an einen Webhook."""
    period: str = "week"
    """Name des Schlüssels für Woche bzw. Tag in der Nachricht an einen Webhook."""
    intro_parts: tuple[Line, ...] = ()
    """Seit 3.64.0: der einleitende Text in Stücken, ein aufgelöster ``#``-Verweis als Stück mit
    Link. Leer heißt: ``intro`` gilt, wie es ist."""
    refs: tuple[RefLink, ...] = ()
    """Seit 3.64.0: die aufgelösten ``#``-Verweise der Nachricht, jeder einmal."""

    def _other_refs(self) -> list[RefLink]:
        """Verweise, die nicht schon im einleitenden Text verlinkt sind (Titel, Zeilen)."""
        inline = {part.link for part in self.intro_parts if part.link}
        return [ref for ref in self.refs if ref.link and ref.link not in inline]

    @property
    def empty(self) -> bool:
        return not any(section.lines for section in self.sections)

    def text(self) -> str:
        out = [self.title, "", self.intro, ""]
        for section in self.sections:
            out.append(section.title)
            for line in section.lines:
                out.append(f"- {line.text}" + (f" <{line.link}>" if line.link else ""))
            if section.more:
                out.append(f"- … und {section.more} weitere")
            out.append("")
        for line in self.links:
            out.append(f"{line.text}: {line.link}" if line.link else line.text)
        if self.links:
            out.append("")
        linked = [ref for ref in self.refs if ref.link]
        if linked:
            out.append("Verweise")
            out.extend(f"- {ref.label}: {ref.name} <{ref.link}>" for ref in linked)
            out.append("")
        if self.base_url:
            out.append(f"{self.footer}: {self.base_url.rstrip('/')}/account/notifications")
        return "\n".join(out).rstrip() + "\n"

    def html(self) -> str:
        esc = html.escape
        out = [
            '<!doctype html><html lang="de"><body style="font-family:sans-serif">',
            f'<h1 style="font-size:1.2em">{esc(self.title)}</h1><p>{self._intro_html()}</p>',
        ]
        for section in self.sections:
            out.append(f'<h2 style="font-size:1.05em">{esc(section.title)}</h2><ul>')
            for line in section.lines:
                text = esc(line.text)
                if line.link:
                    text = f'<a href="{esc(line.link, quote=True)}">{text}</a>'
                out.append(f"<li>{text}</li>")
            if section.more:
                out.append(f"<li>… und {section.more} weitere</li>")
            out.append("</ul>")
        for line in self.links:
            text = esc(line.text)
            if line.link:
                text = f'<a href="{esc(line.link, quote=True)}">{text}</a>'
            out.append(f"<p>{text}</p>")
        others = self._other_refs()
        if others:
            out.append(
                "<p>Verweise: "
                + ", ".join(
                    f'<a href="{esc(ref.link, quote=True)}">{esc(ref.label)}: {esc(ref.name)}</a>'
                    for ref in others
                )
                + "</p>"
            )
        if self.base_url:
            link = esc(f"{self.base_url.rstrip('/')}/account/notifications", quote=True)
            out.append(f'<p><a href="{link}">{esc(self.footer)}</a></p>')
        out.append("</body></html>")
        return "".join(out)

    def _intro_html(self) -> str:
        esc = html.escape
        if not self.intro_parts:
            return esc(self.intro)
        return "".join(
            f'<a href="{esc(part.link, quote=True)}">{esc(part.text)}</a>'
            if part.link
            else esc(part.text)
            for part in self.intro_parts
        )

    def _intro_md(self) -> str:
        if not self.intro_parts:
            return self.intro
        return "".join(
            f"[{_md(part.text)}]({part.link})" if part.link else part.text
            for part in self.intro_parts
        )

    def teams(self) -> dict[str, object]:
        """Nachricht für einen Teams-Workflow: Adaptive Card wie beim Alertmanager."""
        body: list[dict[str, object]] = [
            {
                "type": "TextBlock",
                "text": self.title,
                "weight": "Bolder",
                "size": "Medium",
                "wrap": True,
            },
            {"type": "TextBlock", "text": self._intro_md(), "wrap": True},
        ]
        for section in self.sections:
            body.append(
                {
                    "type": "TextBlock",
                    "text": section.title,
                    "weight": "Bolder",
                    "wrap": True,
                    "spacing": "Medium",
                }
            )
            lines = [
                f"- [{_md(line.text)}]({line.link})" if line.link else f"- {_md(line.text)}"
                for line in section.lines
            ]
            if section.more:
                lines.append(f"- … und {section.more} weitere")
            body.append({"type": "TextBlock", "text": "\n".join(lines), "wrap": True})
        for line in self.links:
            text = f"[{_md(line.text)}]({line.link})" if line.link else _md(line.text)
            body.append({"type": "TextBlock", "text": text, "wrap": True, "spacing": "Medium"})
        others = self._other_refs()
        if others:
            text = "Verweise: " + ", ".join(
                f"[{_md(ref.label)}: {_md(ref.name)}]({ref.link})" for ref in others
            )
            body.append({"type": "TextBlock", "text": text, "wrap": True, "spacing": "Medium"})
        card = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.4",
            "body": body,
            "msteams": {"width": "Full"},
        }
        return {
            "type": "message",
            "attachments": [
                {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}
            ],
        }

    def webhook(self, week: str, owner: str) -> dict[str, object]:
        payload: dict[str, object] = {
            "version": "1",
            "type": self.kind,
            self.period: week,
            "owner": owner,
            "title": self.title,
            # Seit 3.63.1: der einleitende Text, wie ihn E-Mail und Teams zeigen. Bei den
            # Hinweisen zu einem Alarm stehen nur dort Person, Zeitpunkt, Dauer und Grund.
            "text": self.intro,
            "sections": [
                {
                    "area": section.area,
                    "title": section.title,
                    "items": [
                        {"text": line.text, "link": line.link, "severity": line.severity}
                        for line in section.lines
                    ],
                    "more": section.more,
                }
                for section in self.sections
            ],
        }
        links: list[dict[str, str]] = [
            {"text": line.text, "link": line.link} for line in self.links
        ]
        # Seit 3.64.0: Die Texte bleiben, wie sie geschrieben wurden; aufgelöste #-Verweise
        # kommen mit Schreibweise, Name und Adresse dazu.
        links += [
            {"text": f"{ref.label}: {ref.name}", "link": ref.link, "ref": ref.token}
            for ref in self.refs
        ]
        if links:
            payload["links"] = links
        return payload


def _md(text: str) -> str:
    """Zeichen, die Markdown in Teams als Auszeichnung liest, entwerten."""
    return "".join(f"\\{ch}" if ch in "\\*_[]()#`>" else ch for ch in text)
