"""Verbindet Lizenzen und Zugänge mit Server / Systeme: unter welchem Konto Dienste und geplante
Aufgaben laufen.

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“);
dieses Modul der Oberfläche gibt „Lizenzen und Zugänge“ das Inventar. Gelesen wird über
``Database.connect``: Wer auf Teams eingeschränkt ist, bekommt nur die Server seiner Teams. Ob
jemand die Anwendung „Server / Systeme“ überhaupt öffnen darf, prüft die Seite.
"""

from __future__ import annotations

from ..config import SYSTEMS_APP, Settings
from ..db import Database, from_db_timestamp
from ..licenses.accounts import SERVICE, TASK, AccountUse, Inventory, InventorySource

_SERVICES = (
    "SELECT system_id, name, display_name AS title, status AS state, start_type, account"
    " FROM system_services WHERE account <> ''"
)
_TASKS = (
    "SELECT system_id, path AS name, path AS title, state, enabled, account"
    " FROM system_tasks WHERE account <> ''"
)
_STATES = {
    "Running": "läuft",
    "Stopped": "steht",
    "Failed": "gescheitert",
    "Ready": "bereit",
    "Disabled": "ausgeschaltet",
    "Queued": "wartet",
}


def account_inventory(settings: Settings, database: Database) -> InventorySource | None:
    """None ohne die Anwendung „Server / Systeme“."""
    if not settings.is_enabled(SYSTEMS_APP):
        return None

    def read() -> Inventory:
        with database.connect() as conn:
            systems = {
                row["id"]: row
                for row in conn.execute(
                    "SELECT id, name, fqdn, last_report_at, tasks_reported FROM systems"
                    " WHERE os_family = 'windows' AND report_count > 0"
                )
            }
            found = [(SERVICE, row) for row in conn.execute(_SERVICES)]
            found += [(TASK, row) for row in conn.execute(_TASKS)]
        uses = []
        for kind, row in found:
            system = systems.get(row["system_id"])
            if system is None:
                continue
            state = _STATES.get(row["state"]) or row["state"]
            if kind == SERVICE and row["start_type"] == "Disabled":
                state = "deaktiviert"
            if kind == TASK and not row["enabled"]:
                state = "ausgeschaltet"
            names = {
                name.casefold().split(".", 1)[0] for name in (system["name"], system["fqdn"])
            } | {system["name"].casefold(), system["fqdn"].casefold()}
            uses.append(
                AccountUse(
                    server_id=system["id"],
                    server=system["name"],
                    server_names=frozenset(names - {""}),
                    kind=kind,
                    name=row["name"],
                    title=row["title"] or row["name"],
                    state=state,
                    account=row["account"],
                    reported_at=from_db_timestamp(system["last_report_at"]),
                )
            )
        return Inventory(
            tuple(uses),
            len(systems),
            tuple(sorted(row["name"] for row in systems.values() if not row["tasks_reported"])),
        )

    return read
