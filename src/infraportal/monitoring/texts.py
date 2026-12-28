"""Monitoring: Feldnamen und Meldungen der Seiten (eigenes Modul seit 3.66.0, damit
``web/app.py`` unter der Grenze für Oberflächenmodule bleibt)."""

from __future__ import annotations

FIELD_TITLES = {
    "name": "Name",
    "kind": "Art",
    "address": "E-Mail-Adressen",
    "url": "Adresse",
    "min_severity": "Stufe",
    "server": "Server",
    "start": "Beginn",
    "hours": "Dauer",
    "comment": "Grund",
    "rhythm": "Rhythmus",
    "weekdays": "Wochentage",
    "nth": "Woche im Monat",
    "offset_days": "Tage nach dem Patchday",
    "start_time": "Uhrzeit",
    "duration": "Dauer",
    "valid_from": "Gilt ab",
    "valid_until": "Gilt bis",
    "alertname": "Alarmart",
    "target": "Ziel",
}
FLASH = {
    "acked": ("success", "Der Alarm ist quittiert; seine Ziele bekommen einen Hinweis."),
    "ack_failed": (
        "error",
        "Der Alarm ist nicht mehr aktiv oder der Alertmanager antwortet nicht.",
    ),
    "ack_reason": ("error", "Unbegrenzt quittieren geht nur mit einem Grund."),
    "claimed": ("success", "Der Alarm ist angenommen; seine Ziele bekommen einen Hinweis."),
    "released": ("success", "Der Alarm ist abgegeben; seine Ziele bekommen einen Hinweis."),
    "claim_failed": ("error", "Das ging nicht: Der Alarm ist nicht mehr aktiv oder vergeben."),
    "expired": ("success", "Die Stummschaltung ist aufgehoben."),
    "comment_changed": ("success", "Der Grund ist geändert."),
    "comment_bad": ("error", "Bitte einen Grund mit höchstens 300 Zeichen angeben."),
    "comment_failed": (
        "error",
        "Der Grund ließ sich nicht ändern: Die Stummschaltung ist abgelaufen oder der "
        "Alertmanager antwortet nicht.",
    ),
    "maintenance": ("success", "Die Wartung ist eingeplant."),
    "runbook_saved": ("success", "Das Runbook ist gespeichert; die Regeln sind abgeglichen."),
    "runbook_removed": ("success", "Das Runbook ist entfernt; die Regeln sind abgeglichen."),
    "plan_added": ("success", "Das Wartungsfenster ist angelegt."),
    "plan_saved": (
        "success",
        "Das Wartungsfenster ist gespeichert; künftige Termine sind neu eingeplant.",
    ),
    "plan_deleted": (
        "success",
        "Das Wartungsfenster ist gelöscht; künftige Termine sind aufgehoben, ein laufender "
        "endet wie geplant.",
    ),
    "plan_skipped": ("success", "Der Termin ist ausgesetzt."),
    "plan_resumed": ("success", "Der Termin ist wieder eingeplant."),
    "added": ("success", "Das Ziel ist angelegt."),
    "saved": ("success", "Das Ziel ist gespeichert."),
    "deleted": ("success", "Das Ziel ist gelöscht."),
    "test_sent": (
        "success",
        "Die Testnachricht ist an den Alertmanager übergeben; sie kommt nach wenigen Sekunden an.",
    ),
    "test_failed": (
        "error",
        "Die Testnachricht ließ sich nicht übergeben, oder das Ziel ist im Alertmanager nicht "
        "eingerichtet. Hinweise unter Zustand.",
    ),
    "test_disabled": ("error", "Das Ziel ist aus; eine Testnachricht ginge nirgendwohin."),
    "confirm_delete": ("error", "Zum Löschen bitte „Wirklich löschen“ ankreuzen."),
    "synced": ("success", "Die Konfiguration ist abgeglichen."),
    "push_deleted": ("success", "Die gemeldete Prüfung ist gelöscht."),
    "team_saved": ("success", "Das {TERM.one} ist gespeichert."),
    "sync_failed": ("error", "Beim Abgleich gab es Fehler; siehe unten."),
}
BULK_DONE = {
    "bulk_ack": (
        "1 Alarm ist quittiert; seine Ziele bekommen einen Hinweis.",
        "{} Alarme sind quittiert; ihre Ziele bekommen je einen Hinweis.",
    ),
    "bulk_claim": (
        "1 Alarm ist angenommen; seine Ziele bekommen einen Hinweis.",
        "{} Alarme sind angenommen; ihre Ziele bekommen je einen Hinweis.",
    ),
    "bulk_release": (
        "1 Alarm ist abgegeben; seine Ziele bekommen einen Hinweis.",
        "{} Alarme sind abgegeben; ihre Ziele bekommen je einen Hinweis.",
    ),
    "bulk_clear": (
        "1 Alarm ist als geklärt markiert; er endet mit der nächsten Auswertung. Seine Ziele"
        " bekommen einen Hinweis.",
        "{} Alarme sind als geklärt markiert; sie enden mit der nächsten Auswertung. Ihre Ziele"
        " bekommen je einen Hinweis.",
    ),
}
"""Seit 5.0.0: Meldung nach einer Aktion über mehrere Alarme (Einzahl, Mehrzahl)."""
