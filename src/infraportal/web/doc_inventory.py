"""Verbindet die Dokumentation mit den Servern: für die Doku-Lücken der Pflegeliste.

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“);
dieses Modul der Oberfläche gibt der Dokumentation Server, ihre Angaben und die Namen der
Software-Produkte. Gelesen wird über ``Database.connect``: Wer auf Teams eingeschränkt ist,
bekommt nur die Server seiner Teams.
"""

from __future__ import annotations

from ..db import Database
from ..docs.gaps import Inventory, InventorySource, ServerFact
from ..firewall.queries import server_facts
from ..systems.queries import system_names


def doc_inventory(database: Database) -> InventorySource:
    def read() -> Inventory:
        facts = [ServerFact(**fact) for fact in server_facts(database)]
        known = {fact.system_id for fact in facts}
        with database.connect() as conn:
            software = conn.execute("SELECT id, name FROM software_products").fetchall()
        # Ein System ohne Server im Portal hat keine Angaben, aber eine Seite.
        facts += [
            ServerFact(name, system_id)
            for system_id, name in system_names(database).items()
            if system_id not in known
        ]
        return Inventory(tuple(facts), {row["id"]: row["name"] for row in software})

    return read
