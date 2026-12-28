"""Was das Serverformular der Seite danach mitgibt: Rücksprungziel und DNS-Hinweis.

Das Formular selbst gehört dem Firewall-Management (``firewall/web/serverform.py``), hängt aber
meist in Server / Systeme. Beide Anwendungen lesen die Parameter ``back`` und ``dns`` der
Adresse; die Werte stehen hier, damit Server / Systeme dafür nichts aus dem Firewall-Management
importiert (Vertrag „anwendungen“).
"""

from __future__ import annotations

DNS_HINTS = {
    "mismatch": "Laut DNS zeigt der Name auf eine andere Adresse als die eingetragene.",
    "unknown": "Der Name ließ sich per DNS nicht auflösen.",
}
"""Text zum Parameter ``dns`` nach dem Speichern (leer: Der Name passt zur Adresse)."""

BACK_FIREWALL = "firewall"
BACK_CERTIFICATES = "certificates"
BACK_TARGETS = (BACK_FIREWALL, BACK_CERTIFICATES)
"""Woher der Aufruf kam: Danach richten sich Zurück-Link und Ziel nach dem Speichern."""
