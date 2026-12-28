"""Werte von Einstellungen, die der Kern und eine Anwendung gemeinsam brauchen.

Ein Blatt ohne Importe aus dem Paket: ``runtime_settings`` beschreibt die Einstellungen und liest
``config``, das die ``config``-Module der Anwendungen bündelt. Eine Anwendung kann deshalb nichts
aus ``runtime_settings`` holen, ohne einen Zyklus zu bilden, und ``runtime_settings`` soll keine
Anwendung importieren. Was beide Seiten brauchen, steht hier genau einmal.
"""

from __future__ import annotations

MONITOR_NOTIFY_OLD = ("email", "webhook", "all")
"""Werte von ``MONITOR_NOTIFY`` bis 3.21. Seit 3.0.0 meldet der Alertmanager an die Ziele des
Monitorings, die Wahl des Wegs hatte keine Wirkung mehr; jeder dieser Werte heißt „ein“."""

DEFAULT_AUTO_PATTERNS = (
    # Annahme, nicht an echten Daten geprüft: So nennt
    # Tenable die Familien und Plugins, die der regelmäßige Patchlauf erledigt.
    "family:Windows : Microsoft Bulletins",
    "family:Red Hat Local Security Checks",
    "name:Microsoft Edge (Chromium)*",
    "name:Security Updates for Microsoft Office*",
    "name:RHEL *",
    "name:KB*",
)
"""Vorgabe von ``VULN_AUTO_PATTERNS``: Funde, die der regelmäßige Patchlauf erledigt."""
