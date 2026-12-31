"""Suche über alle Anwendungen: Arten von Treffern und die Abfrage (seit 3.24.0).

Durchsucht werden die gespeicherten Daten des Portals, nicht
live das AD oder Azure DevOps. Jeder sieht nur Treffer aus Anwendungen, die er öffnen darf.
Personen stehen in keiner der durchsuchten Tabellen als Suchziel.

Seit 3.47.0 ein eigenes Modul neben der Seite (``web/search.py``): Die Vorschläge für
``#``-Verweise der Anwendung Aufgaben (``tasklinks.py``) suchen mit denselben Arten. ``Hit.ref``
nennt dafür den Verweis ohne ``#`` (z. B. ``systems/12``); leer, wenn es für die Art keinen gibt.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

from .config import (
    AD_APP,
    ADWATCH_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    FIREWALL_APP,
    GIT_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SAPPACKAGES_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
)
from .dates import field_day

MAX_TERM = 100
MIN_TERM = 2
MAX_WORDS = 6
PER_KIND = 8
"""So viele Treffer je Art; mehr heißt: Suche verfeinern oder in der Anwendung suchen."""
NEWS = "news"
"""``Kind.app`` der Neuigkeiten. Sie sind keine Anwendung: Was jemand findet, sagt die
Bedingung, die der Aufrufer von :func:`find` aus ``news.Scope.where`` mitgibt; ohne sie
(Vorschläge für Verweise) gibt es keine Treffer."""
NEWS_TITLE = "Neuigkeiten"


@dataclass(frozen=True)
class Hit:
    title: str
    detail: str
    href: str
    external: bool = False
    ref: str = ""
    """Verweis für Aufgaben ohne ``#`` (``tasklinks.py``); leer, wenn die Art keinen hat."""


@dataclass(frozen=True)
class Kind:
    """Eine Art von Treffern: woher, wie beschriftet, wohin der Treffer führt."""

    app: str
    label: str
    table: str
    """FROM-Teil der Abfrage, mit JOIN falls nötig."""
    columns: tuple[str, ...]
    """Spalten, in denen gesucht wird."""
    select: str
    order: str
    build: Callable[[dict[str, object]], Hit]
    where: str = ""
    owner: str = ""
    """Spalte mit dem Benutzernamen, wenn jeder nur seine eigenen Einträge findet (seit 4.7.0)."""


@dataclass
class Section:
    app: str
    title: str
    href: str
    kinds: list[tuple[str, list[Hit], bool]] = field(default_factory=list)
    """(Art, Treffer, gibt es mehr?)"""

    @property
    def count(self) -> int:
        return sum(len(hits) for _, hits, _ in self.kinds)


def _text(row: dict[str, object], *names: str) -> str:
    """Die gefüllten Spalten, mit „ · “ verbunden."""
    return " · ".join(str(row[name]) for name in names if row.get(name) not in (None, ""))


def like_pattern(word: str) -> str:
    """Ein Wort als LIKE-Muster; %, _ und der Rückstrich der Eingabe sind Text."""
    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _package_item_href(row: dict[str, object]) -> str:
    """Ein Punkt der SAP Package Bereitstellung in seiner Checkliste. Die Liste sieht auch
    „Nur-Lesen“, das Formular des Punkts (Ziel des Verweises) nur „Benutzer“. „-“ ist dort
    die Auswahl „ohne System“ (``sappackages.models.NO_SYSTEM``)."""
    query = urlencode({"list": str(row["checklist"]), "system": str(row["system"] or "-")})
    return f"/{SAPPACKAGES_APP}/?{query}#punkt-{row['id']}"


def kinds(
    work_item_url: Callable[[str, int], str], topic_titles: Mapping[str, str] | None = None
) -> tuple[Kind, ...]:
    """``topic_titles``: Titel je Thema der Neuigkeiten (Kennung der Anwendung oder
    ``portal``) für die Zeile unter dem Treffer; ohne steht dort die Kennung."""
    topics = dict(topic_titles or {})
    return (
        Kind(
            SYSTEMS_APP,
            "Server",
            "systems",
            ("name", "fqdn", "os_name"),
            "id, name, fqdn, os_name",
            "name COLLATE NOCASE",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "fqdn", "os_name"),
                f"/systems/systems/{r['id']}",
                ref=f"systems/{r['id']}",
            ),
        ),
        Kind(
            SYSTEMS_APP,
            "Adresse",
            "system_addresses a JOIN systems s ON s.id = a.system_id",
            ("a.ip_address",),
            "s.id AS id, s.name AS name, a.ip_address AS ip",
            "a.ip_address",
            lambda r: Hit(
                str(r["ip"]),
                f"Server {r['name']}",
                f"/systems/systems/{r['id']}",
                ref=f"systems/{r['id']}",
            ),
        ),
        Kind(
            FIREWALL_APP,
            "Server",
            "servers",
            ("name", "description", "applications", "team", "products"),
            "id, name, description, team",
            "name COLLATE NOCASE",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "description", "team"),
                f"/firewall/servers/{r['id']}",
                ref=f"firewall/servers/{r['id']}",
            ),
        ),
        Kind(
            FIREWALL_APP,
            "Adresse",
            "server_addresses a JOIN servers s ON s.id = a.server_id",
            ("a.ip_address", "a.network", "a.vlan"),
            "s.id AS id, s.name AS name, a.ip_address AS ip, a.vlan AS vlan",
            "a.ip_address",
            lambda r: Hit(
                str(r["ip"]),
                _text(
                    {
                        "server": f"Server {r['name']}",
                        "vlan": f"VLAN {r['vlan']}" if r["vlan"] else "",
                    },
                    "server",
                    "vlan",
                ),
                f"/firewall/servers/{r['id']}",
                ref=f"firewall/servers/{r['id']}",
            ),
        ),
        Kind(
            FIREWALL_APP,
            "Regel",
            "firewall_rules f JOIN servers s ON s.id = f.server_id",
            ("f.peer", "f.description", "f.ports", "f.ticket_reference"),
            "s.id AS id, f.id AS rule_id, s.name AS name, f.peer AS peer, f.protocol AS protocol,"
            " f.ports AS ports, f.description AS description",
            "s.name COLLATE NOCASE, f.id",
            lambda r: Hit(
                f"{r['name']} ↔ {r['peer']}",
                _text(
                    {**r, "port": f"{r['protocol']} {r['ports']}".strip()}, "port", "description"
                ),
                f"/firewall/servers/{r['id']}",
                ref=f"firewall/rules/{r['rule_id']}",
            ),
        ),
        Kind(
            CERTIFICATES_APP,
            "Zertifikat",
            "certificates",
            (
                "common_name",
                "subject",
                "label",
                "serial_number",
                "fingerprint_sha256",
                "issuer_common_name",
            ),
            "id, common_name, label, issuer_common_name, not_after",
            "not_after DESC",
            lambda r: Hit(
                str(r["common_name"] or r["label"] or f"Zertifikat {r['id']}"),
                _text(
                    {**r, "until": f"gültig bis {field_day(str(r['not_after'])[:10])}"},
                    "label",
                    "issuer_common_name",
                    "until",
                ),
                f"/certmanager/certificates/{r['id']}",
                ref=f"certmanager/certificates/{r['id']}",
            ),
        ),
        Kind(
            SOFTWARE_APP,
            "Produkt",
            "software_products",
            ("name", "folder"),
            "id, name, folder",
            "name COLLATE NOCASE",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "folder"),
                f"/software/products/{r['id']}",
                ref=f"software/products/{r['id']}",
            ),
            where="ignored = 0",
        ),
        # Seit 3.47.0 („Verweise per #“): Lizenzen, Lizenzpools und
        # Zugänge, mit den Spalten, die auch die Listen der Anwendung durchsuchen.
        Kind(
            LICENSES_APP,
            "Lizenz",
            "licenses",
            ("product", "vendor", "license_number", "responsible", "team", "tenants"),
            "id, product, vendor, team, ends_on",
            "product COLLATE NOCASE, id",
            lambda r: Hit(
                str(r["product"]),
                _text(
                    {**r, "until": f"bis {r['ends_on']}" if r["ends_on"] else ""},
                    "vendor",
                    "team",
                    "until",
                ),
                f"/licenses/licenses/{r['id']}",
                ref=f"licenses/licenses/{r['id']}",
            ),
        ),
        Kind(
            LICENSES_APP,
            "Lizenzpool",
            "license_pools",
            ("name", "responsible", "team"),
            "id, name, team",
            "name COLLATE NOCASE, id",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "team"),
                f"/licenses/pools/{r['id']}",
                ref=f"licenses/pools/{r['id']}",
            ),
        ),
        Kind(
            LICENSES_APP,
            "Zugang",
            "credentials",
            ("name", "service", "owner", "team"),
            "id, name, service, team, expires_on",
            "name COLLATE NOCASE, id",
            lambda r: Hit(
                str(r["name"]),
                _text(
                    {**r, "until": f"läuft ab {r['expires_on']}" if r["expires_on"] else ""},
                    "service",
                    "team",
                    "until",
                ),
                f"/licenses/credentials/{r['id']}",
                ref=f"licenses/credentials/{r['id']}",
            ),
        ),
        Kind(
            SAP_APP,
            "SAP-System",
            "sap_systems",
            ("sid", "description", "environment", "CAST(id AS TEXT)"),
            "id, sid, description, environment",
            "sid",
            lambda r: Hit(
                str(r["sid"]),
                _text(r, "description", "environment"),
                f"/sap/systems/{quote(str(r['sid']), safe='')}",
                ref=f"sap/{r['id']}",
            ),
        ),
        Kind(
            SAP_APP,
            "Datenbank",
            "sap_databases d JOIN sap_systems s ON s.id = d.system_id",
            ("d.host", "d.db_name", "d.label"),
            "s.sid AS sid, d.host AS host, d.db_name AS db_name, d.label AS label",
            "s.sid, d.host",
            lambda r: Hit(
                str(r["db_name"] or r["label"] or r["host"]),
                _text({**r, "system": f"System {r['sid']}"}, "system", "host"),
                f"/sap/systems/{quote(str(r['sid']), safe='')}",
            ),
        ),
        Kind(
            VULNERABILITIES_APP,
            "Schwachstelle",
            "vuln_plugins",
            ("name", "cve", "CAST(plugin_id AS TEXT)", "family"),
            "plugin_id, name, cve, family",
            "severity DESC, name COLLATE NOCASE",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "cve", "family"),
                f"/vulnerabilities/plugins/{r['plugin_id']}",
                ref=f"vulnerabilities/plugins/{r['plugin_id']}",
            ),
        ),
        Kind(
            VULNERABILITIES_APP,
            "Host",
            "vuln_hosts",
            ("name", "dns_name", "netbios_name", "ip", "CAST(id AS TEXT)"),
            "id, name, dns_name, ip, os",
            "name COLLATE NOCASE",
            lambda r: Hit(
                str(r["name"] or r["dns_name"] or r["ip"]),
                _text(r, "ip", "os"),
                f"/vulnerabilities/hosts/{r['id']}",
                ref=f"vulnerabilities/hosts/{r['id']}",
            ),
        ),
        Kind(
            TICKETBOARD_APP,
            "Liegengebliebenes Ticket",
            "board_tickets",
            ("title", "CAST(id AS TEXT)", "project"),
            "id, title, project, state",
            "changed_at",
            lambda r: Hit(
                f"{r['id']} {r['title']}",
                _text(r, "project", "state"),
                work_item_url(str(r["project"]), int(str(r["id"]))),
                external=True,
            ),
        ),
        Kind(
            TICKETS_APP,
            "Angelegte Aufgabe",
            "ticket_orders",
            ("title", "CAST(work_item_id AS TEXT)", "project", "tenants"),
            "work_item_id, title, project, created_at",
            "created_at DESC",
            lambda r: Hit(
                f"{r['work_item_id']} {r['title']}",
                _text(
                    {**r, "at": f"angelegt {field_day(str(r['created_at'])[:10])}"}, "project", "at"
                ),
                work_item_url(str(r["project"]), int(str(r["work_item_id"]))),
                external=True,
            ),
            # Seit 4.7.0 wie die Seite „Angelegt“: jeder die selbst angelegten, Admins alle.
            owner="username",
        ),
        # Seit 3.47.0: Aufgaben, damit ``#tasks/…`` Vorschläge bekommt. Nur der Titel, nicht
        # Beschreibung und Kommentare.
        Kind(
            TASKS_APP,
            "Aufgabe",
            "tasks",
            ("title", "CAST(id AS TEXT)", "team", "tenants"),
            "id, title, team, status",
            "status = 'erledigt', updated_at DESC, id DESC",
            lambda r: Hit(
                str(r["title"]),
                _text({**r, "state": _TASK_STATES.get(str(r["status"]), "")}, "team", "state"),
                f"/tasks/{r['id']}",
                ref=f"tasks/{r['id']}",
            ),
        ),
        # Seit 3.52.0: Dokumente nach Name, Pfad und Schlagwort (der Text folgt mit der Suche
        # der Anwendung). Fehlende und archivierte nicht.
        Kind(
            DOCS_APP,
            "Dokument",
            "docs",
            ("title", "path", "tags", "CAST(id AS TEXT)"),
            "id, title, path, team",
            "updated_at DESC, id DESC",
            lambda r: Hit(
                str(r["title"]), str(r["path"]), f"/docs/{r['id']}", ref=f"docs/{r['id']}"
            ),
            where="missing_since IS NULL AND archived_at IS NULL",
        ),
        # Seit 3.56.0: Git-Repositories nach Name, Beschreibung und Sachgebiet; archivierte nicht.
        Kind(
            GIT_APP,
            "Git-Repository",
            "git_repos",
            ("name", "description", "team", "CAST(id AS TEXT)"),
            "id, name, description, team",
            "name COLLATE NOCASE",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "team", "description"),
                f"/git/r/{r['name']}/",
                ref=f"git/{r['id']}",
            ),
            where="archived_at IS NULL",
        ),
        # Seit 3.57.0: Merge Requests nach Titel, Branch und Nummer; zuerst die offenen.
        Kind(
            GIT_APP,
            "Merge Request",
            "git_merge_requests m JOIN git_repos r ON r.id = m.repo_id",
            ("m.title", "m.source", "r.name", "'!' || m.number", "CAST(m.id AS TEXT)"),
            "m.id AS id, m.number AS number, m.title AS title, m.state AS state, r.name AS repo",
            "m.state <> 'open', m.updated_at DESC",
            lambda r: Hit(
                f"!{r['number']} {r['title']}",
                _text({**r, "state": _MR_STATES.get(str(r["state"]), "")}, "repo", "state"),
                f"/git/r/{r['repo']}/merge_requests/{r['number']}",
                ref=f"git/mr/{r['id']}",
            ),
        ),
        # Dateien der Repositories nach Pfad und Repository, nicht nach Inhalt: der Stand auf main.
        Kind(
            GIT_APP,
            "Git-Datei",
            "git_files f JOIN git_repos r ON r.id = f.repo_id",
            ("f.path", "r.name", "CAST(f.id AS TEXT)"),
            "f.id AS id, f.path AS path, r.name AS repo, r.team AS team",
            "f.path COLLATE NOCASE, r.name COLLATE NOCASE",
            lambda r: Hit(
                str(r["path"]),
                _text(r, "repo", "team"),
                f"/git/files/{r['id']}",
                ref=f"git/files/{r['id']}",
            ),
            where="f.gone_at IS NULL AND r.archived_at IS NULL",
        ),
        # Gemeldete Prüfungen des Monitorings: nach Name, meldendem Skript und Sachgebiet.
        # Der gemeldete Text wechselt mit jeder Meldung und wird nicht durchsucht.
        Kind(
            MONITORING_APP,
            "Gemeldete Prüfung",
            "push_checks",
            ("name", "collector", "team", "CAST(id AS TEXT)"),
            "id, name, collector, team",
            "name COLLATE NOCASE",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "collector", "team"),
                f"/monitoring/push/{r['id']}",
                ref=f"monitoring/push/{r['id']}",
            ),
        ),
        # Beobachtete Gruppen des AD-Gruppen-Wächters: die gespeicherte Zeile, nicht das AD.
        # Mitglieder und Änderungen (Personen) durchsucht die Suche nicht.
        Kind(
            ADWATCH_APP,
            "Beobachtete Gruppe",
            "adwatch_groups",
            ("name", "domain", "team", "CAST(id AS TEXT)"),
            "id, name, domain, team",
            "name COLLATE NOCASE, domain",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "domain", "team"),
                f"/adwatch/gruppen/{r['id']}",
                ref=f"adwatch/gruppen/{r['id']}",
            ),
        ),
        # Gruppen aus der Auswahl der AD-Berechtigungen (Mandant → Applikation → Gruppe). Der
        # Treffer öffnet das Auftragsformular mit dieser Auswahl. Aufträge (Personen) nicht.
        Kind(
            AD_APP,
            "AD-Gruppe",
            "ad_groups g JOIN ad_applications a ON a.id = g.application_id"
            " JOIN ad_tenants t ON t.id = a.tenant_id",
            ("g.name", "a.name", "t.name", "CAST(g.id AS TEXT)"),
            "g.id AS id, g.name AS name, a.id AS application_id, a.name AS application,"
            " t.id AS tenant_id, t.name AS tenant",
            "g.name COLLATE NOCASE, g.id",
            lambda r: Hit(
                str(r["name"]),
                _text(r, "tenant", "application"),
                f"/adperm/?tenant={r['tenant_id']}&application={r['application_id']}"
                f"&group={r['id']}",
                ref=f"adperm/groups/{r['id']}",
            ),
        ),
        # Punkte der Checklisten der SAP Package Bereitstellung; offene zuerst.
        Kind(
            SAPPACKAGES_APP,
            "Punkt",
            "sap_package_items i JOIN sap_package_lists l ON l.key = i.checklist",
            ("i.title", "i.system", "i.tenants", "l.name", "CAST(i.id AS TEXT)"),
            "i.id AS id, i.title AS title, i.checklist AS checklist, i.system AS system,"
            " i.status AS status, l.name AS list",
            "i.status = 'erledigt', i.due_on IS NULL, i.due_on, i.id",
            lambda r: Hit(
                str(r["title"]),
                _text(
                    {**r, "state": _PACKAGE_STATES.get(str(r["status"]), "")},
                    "list",
                    "system",
                    "state",
                ),
                _package_item_href(r),
                ref=f"sappackages/{r['id']}",
            ),
        ),
        # Neuigkeiten nach Titel und Text. Wer was sieht, bringt ``find`` mit (``NEWS``).
        Kind(
            NEWS,
            "Beitrag",
            "news_posts",
            ("title", "body"),
            "id, topic, title, published_at",
            "published_at IS NOT NULL, COALESCE(published_at, updated_at) DESC, id DESC",
            lambda r: Hit(
                str(r["title"]),
                _text(
                    {
                        "topic": topics.get(str(r["topic"]), str(r["topic"])),
                        "at": f"veröffentlicht {field_day(str(r['published_at'])[:10])}"
                        if r["published_at"]
                        else "Entwurf",
                    },
                    "topic",
                    "at",
                ),
                f"/news?thema={quote(str(r['topic']), safe='')}#beitrag-{r['id']}",
            ),
        ),
    )


_MR_STATES = {"open": "offen", "merged": "gemergt", "closed": "geschlossen"}

_PACKAGE_STATES = {"offen": "Offen", "in_arbeit": "In Arbeit", "erledigt": "Erledigt"}
"""Wie ``sappackages.models.STATUS_TITLES``."""

_TASK_STATES = {
    "offen": "Offen",
    "in_arbeit": "In Arbeit",
    "wartet": "Wartet",
    "erledigt": "Erledigt",
}


def find(
    conn: sqlite3.Connection,
    all_kinds: tuple[Kind, ...],
    words: list[str],
    apps: Collection[str],
    per_kind: int = PER_KIND,
    *,
    owner: str | None = None,
    news: tuple[str, Sequence[object]] | None = None,
) -> list[tuple[Kind, list[Hit], bool]]:
    """Je Art die Treffer und ob es mehr gibt; jedes Wort muss in einer der Spalten stehen.

    ``apps`` sind die Anwendungen, die der Benutzer öffnen darf. Die Einschränkung nach
    Sachgebiet bringt die Verbindung mit (``teamscope``). Ohne Wörter die ersten Einträge.
    ``owner`` ist der Benutzername dessen, der sucht; None (Admin, Vorschläge für Verweise)
    lässt Arten mit eigener Spalte ``Kind.owner`` ungefiltert. ``news`` ist die Bedingung
    samt Werten, unter der jemand Neuigkeiten sieht (``news.Scope.where``); ohne sie gibt
    es keine Treffer der Art ``NEWS``."""
    found: list[tuple[Kind, list[Hit], bool]] = []
    for kind in all_kinds:
        seen: tuple[object, ...] = ()
        if kind.app == NEWS:
            if news is None:
                continue
        elif kind.app not in apps:
            continue
        haystack = " || ' ' || ".join(f"coalesce({column}, '')" for column in kind.columns)
        clauses = [f"({haystack}) LIKE ? ESCAPE '\\'" for _ in words]
        if kind.where:
            clauses.append(kind.where)
        if kind.app == NEWS and news is not None:
            # Fester Text mit Platzhaltern aus news.Scope.where, die Werte als Parameter.
            clauses.append(f"({news[0]})")
            seen = tuple(news[1])
        mine: tuple[str, ...] = ()
        if kind.owner and owner is not None:
            clauses.append(f"{kind.owner} = ? COLLATE NOCASE")
            mine = (owner,)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT {kind.select} FROM {kind.table}{where}"  # noqa: S608
            f" ORDER BY {kind.order} LIMIT ?",
            (*(like_pattern(word) for word in words), *seen, *mine, per_kind + 1),
        ).fetchall()
        # Ohne Anbindung an Azure DevOps gibt es keine Adresse für ein Ticket.
        hits = [hit for hit in (kind.build(dict(row)) for row in rows[:per_kind]) if hit.href]
        if hits:
            found.append((kind, hits, len(rows) > per_kind))
    return found
