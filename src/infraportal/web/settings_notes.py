"""Hinweise an den Gruppen der Einstellungen (seit 3.19.0): wer eine Anbindung nutzt, was eine
Gruppe braucht und wo Verwandtes steht.

Geteilte Anbindungen (Azure DevOps, AD-Zugang, Mailserver) stehen einmal unter „Anbindungen“;
damit dort sichtbar ist, welche Anwendung sie nutzt, und umgekehrt an der Anwendung, woher die
Verbindung kommt, trägt jede betroffene Gruppe einen Verweis.
"""

from __future__ import annotations

from ..config import (
    AD_APP,
    ADCOMPARE_APP,
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    LICENSES_APP,
    MONITORING_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
    Settings,
)
from ..runtime_settings import (
    GROUP_AD,
    GROUP_AD_ACCESS,
    GROUP_AD_LOGIN,
    GROUP_ADCOMPARE_TICKETS,
    GROUP_AUTOMIC_CONN,
    GROUP_AUTOMIC_FETCH,
    GROUP_AZDO,
    GROUP_CERT_TICKETS,
    GROUP_DNS,
    GROUP_FIREWALL_TICKETS,
    GROUP_FORECAST,
    GROUP_INV_LINUX,
    GROUP_INV_WINDOWS,
    GROUP_INVENTORY,
    GROUP_LIC_AD,
    GROUP_LIC_AZDO,
    GROUP_MAIL,
    GROUP_MON_THRESHOLDS,
    GROUP_NOTIFY,
    GROUP_SOFTWARE,
    GROUP_SOFTWARE_ACCOUNT,
    GROUP_TASKS_DAILY,
    GROUP_TICKETS,
    GROUP_TICKETS_TASK,
    GROUP_VULN_CONN,
    GROUP_VULN_FETCH,
    PAGE_CONNECTIONS,
    PAGE_SECURITY,
)

Note = dict[str, object]
"""``{"label": "Wird verwendet von", "links": [(Text, Adresse), ...]}``"""


def setting_url(tab: str, key: str = "") -> str:
    """Adresse einer Seite der Einstellungen, mit ``key`` auf die Einstellung gesprungen."""
    if tab == AD_APP:
        # Die Einstellungen stehen dort im Reiter "Einstellungen"; die Sprungmarke öffnet ihn.
        return "/admin/adperm#einstellungen" if key else "/admin/adperm"
    query = [f"app={tab}"] if tab else []
    if key:
        query.append(f"focus={key}")
    return "/admin/settings" + ("?" + "&".join(query) if query else "") + (f"#{key}" if key else "")


AD_TLS_WARNING = (
    "Die Zertifikatsprüfung zum AD ist aus (AD_TLS_VERIFY): Die Verbindungen zu den"
    " Domänencontrollern sind nicht gegen einen Angreifer im Netz geschützt, der sich als"
    " Domänencontroller ausgibt. Bitte „Zertifikat der Domänencontroller prüfen“ einschalten und"
    " bei einer eigenen CA die CA-Datei angeben."
)


def ad_tls_warning(settings: Settings) -> str:
    """Warnung, wenn das AD ohne Zertifikatsprüfung genutzt wird, sonst leer.

    Genutzt wird es mit eingerichtetem AD-Zugang (Anwendungen) oder mit der Anmeldung über das
    AD; beide prüfen das Zertifikat nach ``AD_TLS_VERIFY`` (adauth.py,
    integrations/ldap/directory.py).
    """
    if settings.ad.tls_verify or not (settings.ad.configured or settings.ad_login.enabled):
        return ""
    return AD_TLS_WARNING


def group_notes(settings: Settings) -> dict[str, list[Note]]:
    """Hinweise je Gruppe; genannt werden nur eingeschaltete Anwendungen."""
    titles = {app.id: app.title for app in settings.apps}

    def apps(*ids: str) -> list[tuple[str, str]]:
        return [(titles[app_id], setting_url(app_id)) for app_id in ids if app_id in titles]

    def note(label: str, links: list[tuple[str, str]]) -> list[Note]:
        return [{"label": label, "links": links}] if links else []

    azure = [("Anbindungen → Azure DevOps", setting_url(PAGE_CONNECTIONS, "AZDO_URL"))]
    access = [("Anbindungen → AD-Zugang", setting_url(PAGE_CONNECTIONS, "AD_BIND_USER"))]
    receivers = (
        [("Monitoring → Ziele", f"/{MONITORING_APP}/receivers")] if MONITORING_APP in titles else []
    )
    notes: dict[str, list[Note]] = {
        GROUP_AZDO: note(
            "Wird verwendet von",
            apps(CERTIFICATES_APP, FIREWALL_APP, TICKETS_APP, TICKETBOARD_APP, LICENSES_APP),
        ),
        GROUP_AD_ACCESS: note(
            "Wird verwendet von",
            [
                ("Anmeldung mit dem AD-Konto", setting_url(PAGE_SECURITY, "AUTH_AD_ENABLED")),
                *apps(AD_APP, ADCOMPARE_APP, ADWATCH_APP, LICENSES_APP),
            ],
        ),
        GROUP_MAIL: note("Wird verwendet von", receivers),
        GROUP_DNS: note("Wird verwendet von", apps(SYSTEMS_APP, CERTIFICATES_APP)),
        GROUP_CERT_TICKETS: note("Verbindung", azure),
        GROUP_FIREWALL_TICKETS: note("Verbindung", azure),
        GROUP_ADCOMPARE_TICKETS: note("Verbindung", azure),
        GROUP_TICKETS: note("Verbindung", azure),
        GROUP_TICKETS_TASK: note("Verbindung", azure),
        GROUP_NOTIFY: note("Wohin die Meldungen gehen", receivers),
        GROUP_AD_LOGIN: note("Braucht", access),
        GROUP_AD: note("Braucht", access),
        # Seit 3.36.0 stehen die Zugänge einzelner Anwendungen unter „Anbindungen“.
        GROUP_VULN_CONN: note("Wird verwendet von", apps(VULNERABILITIES_APP)),
        GROUP_AUTOMIC_CONN: note("Wird verwendet von", apps(AUTOMIC_APP))
        + note(
            "Verbindung prüfen",
            [(f"{titles[AUTOMIC_APP]} → Abrufe", f"/{AUTOMIC_APP}/fetches")]
            if AUTOMIC_APP in titles
            else [],
        ),
        GROUP_AUTOMIC_FETCH: note(
            "Verbindung",
            [
                (
                    f"Anbindungen → {GROUP_AUTOMIC_CONN}",
                    setting_url(PAGE_CONNECTIONS, "AUTOMIC_URL"),
                )
            ],
        ),
        # Seit 3.41.0: Lizenzen und Zugänge lesen mit dem AD-Zugang und der Azure-DevOps-Anbindung.
        GROUP_LIC_AD: note("Braucht", access),
        GROUP_LIC_AZDO: note("Verbindung", azure),
        GROUP_INV_WINDOWS: note("Wird verwendet von", apps(SYSTEMS_APP, SOFTWARE_APP)),
        GROUP_INV_LINUX: note("Wird verwendet von", apps(SYSTEMS_APP)),
        GROUP_SOFTWARE_ACCOUNT: note("Wird verwendet von", apps(SOFTWARE_APP)),
        GROUP_VULN_FETCH: note(
            "Verbindung",
            [(f"Anbindungen → {GROUP_VULN_CONN}", setting_url(PAGE_CONNECTIONS, "VULN_SC_URL"))],
        ),
        GROUP_INVENTORY: note(
            "Braucht",
            [
                (
                    f"Anbindungen → {GROUP_INV_WINDOWS}",
                    setting_url(PAGE_CONNECTIONS, "INVENTORY_USER"),
                ),
                (
                    f"Anbindungen → {GROUP_INV_LINUX}",
                    setting_url(PAGE_CONNECTIONS, "INVENTORY_SSH_USER"),
                ),
            ],
        ),
        GROUP_SOFTWARE: note(
            "Braucht",
            [
                (
                    f"Anbindungen → {GROUP_SOFTWARE_ACCOUNT}",
                    setting_url(PAGE_CONNECTIONS, "SOFTWARE_SHARE_USER"),
                )
            ],
        ),
    }
    if MONITORING_APP in titles and SYSTEMS_APP in titles:
        notes[GROUP_FORECAST] = note(
            "Siehe auch",
            [
                (
                    f"{titles[MONITORING_APP]} → {GROUP_MON_THRESHOLDS}",
                    setting_url(MONITORING_APP, "MONITORING_FORECAST_CRITICAL_DAYS"),
                )
            ],
        )
        notes[GROUP_MON_THRESHOLDS] = note(
            "Siehe auch",
            [
                (
                    f"{titles[SYSTEMS_APP]} → {GROUP_FORECAST}",
                    setting_url(SYSTEMS_APP, "SYSTEMS_FORECAST_WARN_DAYS"),
                )
            ],
        )
    if TASKS_APP in titles:
        # Seit 3.47.0: Die Aufgaben schicken an die persönlichen Ziele der Anwendung Monitoring.
        notes[GROUP_TASKS_DAILY] = (
            note(
                "Wohin die Nachrichten gehen (Standardziel jeder Person, dort auch abschaltbar)",
                [("Mein Konto → Benachrichtigungen", "/account/notifications")],
            )
            if MONITORING_APP in titles
            else note(
                "Benachrichtigungen aus: Anwendung Monitoring ist abgeschaltet. Einschalten unter",
                [("Verwaltung → Anwendungen", "/admin/apps")],
            )
        )
    return {group: found for group, found in notes.items() if found}
