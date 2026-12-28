"""Runbook-Link (seit 3.66.0): Wo steht, was bei einem Alarm zu tun ist?

Je Alarmart (Name der Regel, etwa ``LaufwerkVoll``) gibt es eine Vorgabe; je Server kann ein
anderes Ziel gelten. Ziel ist ein Dokument des Portals (``#docs/12``, auch ``#docs/12#abschnitt``)
oder eine https-Adresse.

Das Portal schreibt daraus die Annotation ``runbook_url`` in die Regeln von Prometheus; die
Abweichungen je Server löst eine Vorlage über das Label ``server`` auf. So tragen Alarmliste,
Benachrichtigungen (E-Mail, Teams, Webhook) und Grafana denselben Link, ohne dass jemand im
Portal nachschlagen muss.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .. import teamscope
from ..db import Database, to_db_timestamp, utc_now

ANNOTATION = "runbook_url"
MAX_TARGET = 500
_DOC = re.compile(r"#docs/([0-9]{1,9})(#[A-Za-z0-9_\-.]{1,100})?")
_FORBIDDEN = set('{}"<>\\ \t\r\n`')


def check_target(raw: str) -> str:
    """Ziel prüfen und in Normalform liefern; ValueError mit Text für das Formular."""
    target = raw.strip()
    if not target:
        raise ValueError("Bitte ein Ziel angeben.")
    if len(target) > MAX_TARGET:
        raise ValueError(f"Höchstens {MAX_TARGET} Zeichen.")
    if _DOC.fullmatch(target):
        return target
    if target.startswith("#"):
        raise ValueError("Ein Dokument des Portals als #docs/Nummer angeben, etwa #docs/12.")
    parts = urlsplit(target)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("Eine Adresse muss mit https:// beginnen.")
    if _FORBIDDEN & set(target):
        raise ValueError('Die Adresse enthält Leerzeichen oder Zeichen wie { } " < >.')
    return target


def resolve(target: str, base_url: str | None) -> str:
    """Ziel als Adresse: ``#docs/12`` wird zur Seite des Dokuments im Portal."""
    found = _DOC.fullmatch(target)
    if not found:
        return target
    path = f"/docs/{found.group(1)}{found.group(2) or ''}"
    return f"{base_url.rstrip('/')}{path}" if base_url else path


@dataclass(frozen=True)
class ServerRunbook:
    system_id: int
    server: str
    alertname: str
    target: str
    updated_by: str


@dataclass(frozen=True)
class Runbooks:
    """Alles, was die Regeln brauchen: Vorgabe und Abweichungen je Alarmart."""

    defaults: dict[str, str]
    servers: dict[str, dict[str, str]]
    """Alarmart -> Server -> Ziel."""

    def annotation(self, alertname: str, base_url: str | None) -> str:
        """Wert der Annotation ``runbook_url``; leer, wenn es für die Alarmart nichts gibt.

        Mit Abweichungen je Server eine Vorlage, die Prometheus beim Auslösen auflöst.
        """
        default = self.defaults.get(alertname, "")
        special = self.servers.get(alertname, {})
        if not special:
            return resolve(default, base_url) if default else ""
        text = ""
        for index, (server, target) in enumerate(sorted(special.items())):
            keyword = "if" if index == 0 else "else if"
            # json.dumps ergibt eine Zeichenkette, die auch Go-Vorlagen lesen; Ziele enthalten
            # keine Zeichen, die die Vorlage brechen (check_target).
            text += f"{{{{ {keyword} eq $labels.server {json.dumps(server)} }}}}"
            text += resolve(target, base_url)
        if default:
            text += "{{ else }}" + resolve(default, base_url)
        return text + "{{ end }}"


class RunbookRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def defaults(self) -> dict[str, tuple[str, str]]:
        """Alarmart -> (Ziel, zuletzt geändert von)."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT alertname, target, updated_by FROM runbook_defaults")
            return {r["alertname"]: (r["target"], r["updated_by"]) for r in rows}

    def servers(self, system_id: int | None = None) -> list[ServerRunbook]:
        query = (
            "SELECT r.system_id, s.name AS server, r.alertname, r.target, r.updated_by"
            " FROM runbook_servers r JOIN systems s ON s.id = r.system_id"
        )
        args: tuple = ()
        if system_id is not None:
            query += " WHERE r.system_id = ?"
            args = (system_id,)
        with self._db.connect() as conn:
            rows = conn.execute(query + " ORDER BY s.name COLLATE NOCASE, r.alertname", args)
            return [
                ServerRunbook(
                    r["system_id"], r["server"], r["alertname"], r["target"], r["updated_by"]
                )
                for r in rows
            ]

    @teamscope.unrestricted()
    def everything(self) -> Runbooks:
        """Für die Regeln: alle Einträge, ohne Einschränkung auf Sachgebiete."""
        special: dict[str, dict[str, str]] = {}
        for item in self.servers():
            special.setdefault(item.alertname, {})[item.server] = item.target
        return Runbooks({k: v for k, (v, _) in self.defaults().items()}, special)

    def set_default(self, alertname: str, target: str, *, by: str) -> None:
        with self._db.transaction() as conn:
            if target:
                conn.execute(
                    "INSERT INTO runbook_defaults (alertname, target, updated_by, updated_at)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (alertname) DO UPDATE SET"
                    " target = excluded.target, updated_by = excluded.updated_by,"
                    " updated_at = excluded.updated_at",
                    (alertname, target, by, to_db_timestamp(utc_now())),
                )
            else:
                conn.execute("DELETE FROM runbook_defaults WHERE alertname = ?", (alertname,))

    def set_server(self, system_id: int, alertname: str, target: str, *, by: str) -> None:
        with self._db.transaction() as conn:
            if target:
                conn.execute(
                    "INSERT INTO runbook_servers"
                    " (system_id, alertname, target, updated_by, updated_at)"
                    " VALUES (?, ?, ?, ?, ?) ON CONFLICT (system_id, alertname) DO UPDATE SET"
                    " target = excluded.target, updated_by = excluded.updated_by,"
                    " updated_at = excluded.updated_at",
                    (system_id, alertname, target, by, to_db_timestamp(utc_now())),
                )
            else:
                conn.execute(
                    "DELETE FROM runbook_servers WHERE system_id = ? AND alertname = ?",
                    (system_id, alertname),
                )
