"""Alarmregeln für Prometheus aus den Einstellungen des Portals (seit 3.0.0).

Die Schwellen stehen nur im Portal; diese Datei macht daraus die Regeldatei. Schweregrade:
kritisch sind ein
stehender Dienst, ein abgelaufenes Zertifikat auf dem Server, der ausgeschaltete
Echtzeitschutz, wenig freier Platz unter der kritischen Schwelle und eine sichere Prognose unter
der kritischen Frist. Alles andere ist eine Warnung.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..config import (
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SYSTEMS_APP,
    VULNERABILITIES_APP,
)
from . import metrics as m
from .config import MonitoringSettings
from .runbooks import ANNOTATION, Runbooks

SEVERITY_WARNING = "warning"
SEVERITY_CRITICAL = "critical"
WATCHDOG = "Watchdog"
TEST_ALERT = "PortalTest"
SERVER_DOWN = "ServerNichtErreichbar"
PARENT_DOWN = "ElternServerNichtErreichbar"
COLLECTOR_DOWN = "ZuliefererMeldetNicht"


def _probe(check: str, value: str = "== 0") -> str:
    """Ergebnis einer Prüfung aus beiden Wegen: Blackbox Exporter (automatisch) und Zulieferer
    (extern, seit 3.10.0). Dieselben Labels, deshalb eine Regel für beide."""
    return (
        f'probe_success{{job="blackbox",check="{check}"}} {value}'
        f' or portal_probe_success{{check="{check}"}} {value}'
    )


SOURCE_LABEL = "portal"
_MISMATCH = "(last_over_time(portal_endpoint_certificate_mismatch[7d]) == 1)"
MISMATCH_EXPR = (
    f"{_MISMATCH} * on(endpoint) group_left(sachgebiet) portal_endpoint_team"
    f" or ({_MISMATCH} unless on(endpoint) portal_endpoint_team)"
)
"""Label ``source`` an jeder Regel: daran erkennt die Anwendung „Monitoring“ ihre Alarme."""


@dataclass(frozen=True)
class RuleInputs:
    settings: MonitoringSettings
    base_url: str | None
    forecast_warn_days: int
    systems: bool
    certificates: bool
    endpoints: bool
    certificate_critical_days: int = 1
    """Kleinste Stufe aus NOTIFY_THRESHOLDS_DAYS: bis dahin kritisch, darüber Warnung."""
    probes: bool = False
    """Regeln der Erreichbarkeit (seit 3.9.0): Blackbox Exporter und, seit 3.10.0, Zulieferer."""
    vulnerability_fetch_days: int = 0
    """Alarm, wenn so viele Tage kein Abruf der Schwachstellen gelang (seit 3.8.0); 0 = keiner,
    auch wenn die Anwendung aus ist."""
    ad_groups: bool = False
    """Regeln des AD-Gruppen-Wächters (seit 3.25.0): Anwendung an, Warnung an, Gruppen da."""
    automic: bool = False
    """Regeln der Anwendung Automic (seit 3.40.0): Anwendung an und Anbindung eingetragen."""
    automic_silence_minutes: int = 0
    """Stille im Mandanten ab so vielen Minuten; 0 = keine Regel."""
    licenses: bool = False
    """Regeln der Anwendung Lizenzen und Zugänge (seit 3.41.0): Anwendung an."""
    licenses_failures: int = 0
    """Alarm, wenn eine automatische Quelle so oft in Folge scheitert; 0 = keiner."""
    push_checks: bool = True
    """Regeln der Push-Prüfungen (seit 3.42.0): gehören zur Anwendung Monitoring selbst."""
    sap: bool = False
    """Regeln der Anwendung SAP (seit 3.45.0): Anwendung an."""
    runbooks: Runbooks | None = None
    """Runbook-Links je Alarmart und Server (seit 3.66.0); None = keine."""


OCCURRED_ANNOTATION = "occurred"


def _rule(
    name: str,
    expr: str,
    severity: str | None,
    summary: str,
    hint: str,
    *,
    url: str = "",
    for_: str = "",
    occurred: bool | str = False,
) -> dict[str, object]:
    labels: dict[str, str] = {"source": SOURCE_LABEL}
    if severity:
        labels["severity"] = severity
    annotations = {"summary": summary, "hint": hint}
    if occurred:
        # Seit 3.63.0: Der Wert der Regel ist der Zeitpunkt des Ereignisses (Unix-Sekunden).
        # Die Anwendung zeigt ihn unter „Seit“ statt des Beginns des Alarms, der bei jedem
        # Neustart von Prometheus neu beginnt.
        # Als Text: eine Vorlage, die den Zeitpunkt aus einer anderen Reihe liest, wenn der
        # Wert der Regel etwas anderes bedeutet.
        annotations[OCCURRED_ANNOTATION] = occurred if isinstance(occurred, str) else "{{ $value }}"
    if url:
        annotations["url"] = url
    rule: dict[str, object] = {
        "alert": name,
        "expr": expr,
        "labels": labels,
        "annotations": annotations,
    }
    if for_:
        rule["for"] = for_
    return rule


def _occurred_from(metric: str, *labels: str) -> str:
    """Vorlage für die Annotation: der Wert der Reihe ``metric`` mit denselben ``labels``."""
    selector = ",".join(f"{label}=%q" for label in labels)
    values = " ".join(f"$labels.{label}" for label in labels)
    return (
        f'{{{{ with printf "{metric}{{{selector}}}" {values} | query }}}}'
        "{{ . | first | value }}{{ end }}"
    )


def _server_url(base_url: str | None) -> str:
    return f"{base_url}/{SYSTEMS_APP}/systems/{{{{ $labels.server_id }}}}" if base_url else ""


def _finding(check: str, name: str, severity: str, summary: str, hint: str, url: str) -> dict:
    return _rule(
        name,
        f'portal_system_finding{{check="{check}"}} == 1',
        severity,
        summary,
        hint,
        url=url,
    )


def _load_expr(metric: str, operator: str, resource: str, level: str) -> str:
    """Wert gegen die Schwelle desselben Servers (seit 3.60.0).

    Die Schwelle steht je Server als Reihe da (Vorgabe oder eigene; keine Reihe = Auslastung des
    Servers wird nicht überwacht). Sachgebiet und Mandanten kommen von ``portal_system_info``
    (Wert 1), damit Abonnements wie bei den übrigen Alarmen filtern.
    """
    threshold = f'portal_system_load_threshold_ratio{{resource="{resource}",level="{level}"}}'
    return (
        f"({metric} {operator} on(server_id) group_left() {threshold})"
        " * on(server_id) group_left(sachgebiet, mandanten) portal_system_info"
    )


def _minutes(value: int) -> str:
    return f"{value}m" if value else ""


SERVICE_WAITING_FOR = "5m"
"""Haltezeit von „Dienst wartet auf Voraussetzung“: Ein gerade begonnener Start der
Voraussetzung von Hand soll nicht sofort melden."""

CPU_DYNAMIC = "CpuAuslastungUngewoehnlich"
CPU_DYNAMIC_MIN_DISTANCE = 0.15
"""Mindestabstand zum Mittel (15 Prozentpunkte): Ein Server mit fast gleichbleibender Last hat
kaum Streuung und meldete sonst schon bei einer kleinen Änderung."""


def cpu_dynamic_rule(settings: MonitoringSettings, url: str) -> dict[str, object] | None:
    """Warnung „ungewöhnlich hoch“ gegenüber dem Verlauf desselben Servers (seit 3.60.0).

    Über dem Mittel der letzten 7 Tage plus ``cpu_dynamic_factor`` Standardabweichungen, um
    mindestens ``CPU_DYNAMIC_MIN_DISTANCE`` darüber und über der Untergrenze. Erst mit Verlauf:
    mindestens 72 Stunden mit einem Wert in den 7 Tagen.
    Server, deren Auslastung nicht überwacht wird, haben keine Schwellen-Reihe und fallen heraus.
    """
    if not settings.cpu_dynamic_factor:
        return None
    cpu = "portal_system_cpu_usage_ratio"
    threshold = 'portal_system_load_threshold_ratio{resource="cpu",level="warning"}'
    expr = (
        f"({cpu} > {settings.cpu_dynamic_min_percent / 100:g}"
        f" and {cpu} > avg_over_time({cpu}[7d])"
        f" + {settings.cpu_dynamic_factor} * stddev_over_time({cpu}[7d])"
        f" and {cpu} > avg_over_time({cpu}[7d]) + {CPU_DYNAMIC_MIN_DISTANCE:g}"
        f" and count_over_time({cpu}[7d:1h]) >= 72"
        f" and on(server_id) {threshold})"
        " * on(server_id) group_left(sachgebiet, mandanten) portal_system_info"
    )
    return _rule(
        CPU_DYNAMIC,
        expr,
        SEVERITY_WARNING,
        "CPU von {{ $labels.server }} ungewöhnlich hoch: {{ $value | humanizePercentage }},"
        " deutlich über dem Mittel der letzten 7 Tage",
        "Mit dem Verlauf des Servers vergleichen (Grafana); die Warnung lernt aus den letzten"
        " 7 Tagen und lässt sich unter Verwaltung → Monitoring abschalten.",
        url=url,
        for_=_minutes(settings.cpu_dynamic_minutes),
    )


def system_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    s = inputs.settings
    url = _server_url(inputs.base_url)
    warn_ratio = s.disk_warn_percent / 100
    critical_ratio = s.disk_critical_percent / 100
    rules = [
        _finding(
            m.CHECK_SERVICE,
            "DienstSteht",
            SEVERITY_CRITICAL,
            "Ein automatisch startender Dienst steht auf {{ $labels.server }}",
            "Dienst auf der Serverseite nachsehen und starten oder als Ausnahme eintragen.",
            url,
        ),
        _finding(
            m.CHECK_CERT_EXPIRED,
            "ZertifikatAufServerAbgelaufen",
            SEVERITY_CRITICAL,
            "Abgelaufenes Zertifikat auf {{ $labels.server }}",
            "Zertifikat erneuern oder entfernen; Liste auf der Serverseite.",
            url,
        ),
        _finding(
            m.CHECK_CERT_EXPIRING,
            "ZertifikatAufServerLaeuftAb",
            SEVERITY_WARNING,
            "Zertifikat auf {{ $labels.server }} läuft bald ab oder fehlt im Inventar",
            "Zertifikat ins Inventar übernehmen oder erneuern.",
            url,
        ),
        _finding(
            m.CHECK_DEFENDER_REALTIME,
            "DefenderEchtzeitschutzAus",
            SEVERITY_CRITICAL,
            "Defender-Echtzeitschutz ist aus auf {{ $labels.server }}",
            "Echtzeitschutz einschalten oder den Grund klären.",
            url,
        ),
        _finding(
            m.CHECK_DEFENDER,
            "DefenderBefund",
            SEVERITY_WARNING,
            "Defender meldet einen Befund auf {{ $labels.server }} (z. B. alte Signaturen)",
            "Signaturen aktualisieren; Details auf der Serverseite.",
            url,
        ),
        # Seit 3.60.0: Der automatische Start wartet auf eine Voraussetzung, die nicht läuft und
        # die das Portal nicht gerade selbst startet. Auch für Dienste mit Start „manuell“, die
        # „Dienst steht“ nicht meldet.
        _rule(
            "DienstWartetAufVoraussetzung",
            "portal_system_service_waiting"
            " * on(server_id) group_left(sachgebiet, mandanten) portal_system_info",
            SEVERITY_WARNING,
            "Dienst {{ $labels.service }} auf {{ $labels.server }} wird nicht gestartet:"
            " Voraussetzung läuft nicht",
            "Es läuft nicht: {{ $labels.requirement }}. Das Portal startet den Dienst erst, wenn"
            " die Voraussetzung läuft. Stand der letzten Abfrage der Server.",
            url=url,
            for_=SERVICE_WAITING_FOR,
        ),
        # Seit 3.1.0 je Aufgabe ein Alarm mit Name, Ergebnis und letzter Ausführung (der Wert der
        # Reihe ist die Unixzeit; 1 = unbekannt).
        _rule(
            "GeplanteAufgabeFehlgeschlagen",
            "portal_system_task_failed > 0",
            SEVERITY_WARNING,
            "Geplante Aufgabe {{ $labels.task }} fehlgeschlagen auf {{ $labels.server }}",
            "Ergebnis {{ $labels.result }}"
            "{{ if $labels.result_text }} ({{ $labels.result_text }}){{ end }}"
            "{{ if gt $value 1.0 }}, letzte Ausführung {{ $value | humanizeTimestamp }}{{ end }}."
            " Das ist der Stand der letzten Abfrage des Servers. Geklärt? Dann auf der Seite des"
            " Servers bei der Aufgabe „Als geklärt markieren“; der nächste Fehllauf meldet sich"
            " wieder.",
            url=url,
            occurred=True,
        ),
        _rule(
            "UnerwarteterNeustart",
            # Der Befund bleibt die Bedingung; der Wert ist der Zeitpunkt des jüngsten Ereignisses.
            f'(portal_system_finding{{check="{m.CHECK_RESTART}"}} == 1)'
            " * on(server_id) group_left() portal_system_restart_timestamp_seconds",
            SEVERITY_WARNING,
            "Unerwarteter Neustart von {{ $labels.server }} (Ereignis 41/6008)",
            "Zuletzt {{ $value | humanizeTimestamp }} (UTC). Ursache im Ereignisprotokoll des"
            " Servers klären. Der Alarm endet 7 Tage nach dem Ereignis oder sobald es auf der"
            " Seite des Servers als geklärt markiert ist; ein neuer Neustart meldet sich wieder.",
            url=url,
            occurred=True,
        ),
        _finding(
            m.CHECK_SUPPORT,
            "SupportEnde",
            SEVERITY_WARNING,
            "Support-Ende des Betriebssystems naht oder ist erreicht auf {{ $labels.server }}",
            "Ablösung des Betriebssystems planen.",
            url,
        ),
        # Seit 3.72.0: Laufzeiten (PHP, Java, .NET). Ausnahmen der Verwaltung und „als geklärt
        # markieren“ am Server gelten auch hier: Der Befund fehlt dann in der Metrik.
        _finding(
            m.CHECK_RUNTIME_ENDED,
            "LaufzeitOhneSupport",
            SEVERITY_WARNING,
            "Laufzeit ohne Support auf {{ $labels.server }} (PHP, Java oder .NET)",
            "Welche Laufzeit es ist, steht auf der Seite des Servers unter „Anwendungen“."
            " Aktualisieren oder ablösen; ist das geplant, dort „Als geklärt markieren“.",
            url,
        ),
        _finding(
            m.CHECK_RUNTIME_ENDING,
            "LaufzeitSupportEndet",
            SEVERITY_WARNING,
            "Support einer Laufzeit endet bald auf {{ $labels.server }} (PHP, Java oder .NET)",
            "Welche Laufzeit es ist und wann der Support endet, steht auf der Seite des Servers"
            " unter „Anwendungen“. Wechsel auf einen neueren Zweig planen.",
            url,
        ),
        _rule(
            "LaufwerkFastVoll",
            f"portal_system_disk_free_ratio < {warn_ratio:g}",
            SEVERITY_WARNING,
            "Laufwerk {{ $labels.disk }} auf {{ $labels.server }} hat weniger als "
            f"{s.disk_warn_percent} % frei",
            "Platz schaffen oder das Laufwerk vergrößern.",
            url=url,
        ),
        _rule(
            "LaufwerkFastVoll",
            f"portal_system_disk_free_ratio < {critical_ratio:g}",
            SEVERITY_CRITICAL,
            "Laufwerk {{ $labels.disk }} auf {{ $labels.server }} hat weniger als "
            f"{s.disk_critical_percent} % frei",
            "Sofort Platz schaffen oder das Laufwerk vergrößern.",
            url=url,
        ),
        _rule(
            "LaufwerkLaeuftVoll",
            f"portal_system_disk_forecast_days <= {inputs.forecast_warn_days}",
            SEVERITY_WARNING,
            "Laufwerk {{ $labels.disk }} auf {{ $labels.server }} ist in etwa "
            "{{ $value }} Tagen voll",
            "Wachstum prüfen und rechtzeitig Platz schaffen.",
            url=url,
        ),
        _rule(
            "LaufwerkLaeuftVoll",
            f'portal_system_disk_forecast_days{{uncertain="false"}} <= {s.forecast_critical_days}',
            SEVERITY_CRITICAL,
            "Laufwerk {{ $labels.disk }} auf {{ $labels.server }} ist in etwa "
            "{{ $value }} Tagen voll",
            "Jetzt Platz schaffen oder das Laufwerk vergrößern.",
            url=url,
        ),
        # Seit 3.60.0: Auslastung. Die Schwelle je Server ist selbst eine Reihe.
        _rule(
            "CpuAuslastungHoch",
            _load_expr("portal_system_cpu_usage_ratio", ">", "cpu", "warning"),
            SEVERITY_WARNING,
            "CPU von {{ $labels.server }} im Mittel bei {{ $value | humanizePercentage }}",
            "Prozesse auf dem Server ansehen; Schwelle je Server auf der Serverseite.",
            url=url,
            for_=_minutes(s.cpu_warn_minutes),
        ),
        _rule(
            "CpuAuslastungHoch",
            _load_expr("portal_system_cpu_usage_ratio", ">", "cpu", "critical"),
            SEVERITY_CRITICAL,
            "CPU von {{ $labels.server }} im Mittel bei {{ $value | humanizePercentage }}",
            "Prozesse auf dem Server ansehen; Schwelle je Server auf der Serverseite.",
            url=url,
            for_=_minutes(s.cpu_critical_minutes),
        ),
        _rule(
            "ArbeitsspeicherKnapp",
            _load_expr("portal_system_memory_available_ratio", "<", "memory", "warning"),
            SEVERITY_WARNING,
            "Arbeitsspeicher von {{ $labels.server }}: nur noch "
            "{{ $value | humanizePercentage }} verfügbar",
            "Speicherverbrauch auf dem Server ansehen; Schwelle je Server auf der Serverseite.",
            url=url,
            for_=_minutes(s.memory_warn_minutes),
        ),
        _rule(
            "ArbeitsspeicherKnapp",
            _load_expr("portal_system_memory_available_ratio", "<", "memory", "critical"),
            SEVERITY_CRITICAL,
            "Arbeitsspeicher von {{ $labels.server }}: nur noch "
            "{{ $value | humanizePercentage }} verfügbar",
            "Speicherverbrauch auf dem Server ansehen; Schwelle je Server auf der Serverseite.",
            url=url,
            for_=_minutes(s.memory_critical_minutes),
        ),
        _rule(
            "PatchdayFehlt",
            "portal_system_patch_missing == 1",
            SEVERITY_WARNING,
            "Auf {{ $labels.server }} fehlt der letzte Patchday",
            "Updates installieren; Patch-Stand auf der Serverseite.",
            url=url,
        ),
        _rule(
            "MeldungBleibtAus",
            "portal_system_report_stale == 1",
            SEVERITY_WARNING,
            "Von {{ $labels.server }} kommt seit 7 Tagen keine Meldung oder Abfrage",
            "Abfrage bzw. Sammelskript prüfen.",
            url=url,
        ),
        _rule(
            "AbfrageScheitert",
            "portal_system_inventory_failed == 1",
            SEVERITY_WARNING,
            "Die Abfrage von {{ $labels.server }} durch das Portal scheitert",
            "Fehler auf der Serverseite ansehen (Konto, Netz, Hostschlüssel).",
            url=url,
        ),
    ]
    dynamic = cpu_dynamic_rule(s, url)
    if dynamic is not None:
        rules.append(dynamic)
    return rules


CERTIFICATE_RENEWAL_MISSING = "ZertifikatErneuerungAusgeblieben"


def certificate_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    base = inputs.base_url
    url = f"{base}/{CERTIFICATES_APP}/certificates/{{{{ $labels.certificate_id }}}}" if base else ""
    # Die Stufe ist kein Label: Sonst endete beim Wechsel von 30 auf 14 Tage eine Reihe (falsche
    # Entwarnung) und eine Quittierung griffe nicht mehr. Der Wert
    # ist die Zahl der Tage bis zum Ablauf, negativ = abgelaufen.
    critical = inputs.certificate_critical_days
    summary = (
        "Zertifikat {{ $labels.certificate }} "
        "{{ if le $value 0.0 }}ist abgelaufen{{ else }}läuft in {{ $value }} Tagen ab{{ end }}"
    )
    hint = "Zertifikat erneuern und im Inventar ersetzen."
    rules = [
        _rule(
            CERTIFICATE_RENEWAL_MISSING,
            # Jede Reihe ist ein Befund; der Wert sind die Tage bis zum Ablauf (seit 3.68.0).
            "portal_certificate_renewal_missing",
            SEVERITY_CRITICAL,
            "Zertifikat {{ $labels.certificate }}: Erneuerung per {{ $labels.erneuerung }}"
            " ausgeblieben"
            "{{ if le $value 0.0 }}, abgelaufen{{ else }}, läuft in {{ $value }} Tagen ab{{ end }}",
            "Erneuerung ({{ $labels.erneuerung }}) prüfen: Client, Vorlage, Berechtigung. Das"
            " neue Zertifikat danach im Inventar als Ersatz hochladen.",
            url=url,
        ),
        _rule(
            "ZertifikatLaeuftAb",
            f"portal_certificate_due > {critical}",
            SEVERITY_WARNING,
            summary,
            hint,
            url=url,
        ),
        _rule(
            "ZertifikatLaeuftAb",
            f"portal_certificate_due <= {critical}",
            SEVERITY_CRITICAL,
            summary,
            hint,
            url=url,
        ),
    ]
    if inputs.endpoints:
        monitor_url = f"{base}/{CERTIFICATES_APP}/monitoring" if base else ""
        rules.append(
            _rule(
                "AdresseLiefertAnderesZertifikat",
                # Letzter Wert der letzten 7 Tage: ohne neues Urteil bleibt der Stand. Das
                # Sachgebiet kommt aus einer eigenen Reihe (seit 3.45.0), Adressen ohne eines
                # schlagen ohne Label an.
                MISMATCH_EXPR,
                SEVERITY_WARNING,
                "{{ $labels.endpoint }} liefert ein anderes oder unbekanntes Zertifikat",
                "Zertifikat an der Adresse tauschen oder das neue ins Inventar aufnehmen.",
                url=monitor_url,
            )
        )
    return rules


def probe_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    """Seit 3.9.0: Erreichbarkeit aus dem Blackbox Exporter."""
    url = _server_url(inputs.base_url)
    hint_down = (
        "Server, Netz und Firewall prüfen. Solange der Server nicht erreichbar ist, bleiben"
        " seine übrigen Alarme still."
    )
    down = _rule(
        SERVER_DOWN,
        _probe("heartbeat"),
        SEVERITY_CRITICAL,
        "{{ $labels.server }} ist nicht erreichbar ({{ $labels.probe }})",
        hint_down,
        url=url,
        for_="3m",
    )
    # Derselbe Ausfall noch einmal mit dem Namen des Servers im Label „parent“: Der
    # Alertmanager unterdrückt damit die Alarme aller Server, die von ihm abhängen. Ohne Stufe
    # und deshalb ohne eigene Nachricht.
    parent = _rule(
        PARENT_DOWN,
        'label_replace(probe_success{job="blackbox",check="heartbeat"} == 0,'
        ' "parent", "$1", "server", "(.+)")'
        ' or label_replace(portal_probe_success{check="heartbeat"} == 0,'
        ' "parent", "$1", "server", "(.+)")',
        "none",
        "{{ $labels.parent }} ist nicht erreichbar; abhängige Server bleiben still",
        hint_down,
        for_="3m",
    )
    return [
        down,
        parent,
        _rule(
            "PortNichtErreichbar",
            _probe("port"),
            SEVERITY_CRITICAL,
            "{{ $labels.probe }} auf {{ $labels.server }} antwortet nicht",
            "Dienst hinter dem Port und die Firewall prüfen.",
            url=url,
            for_="3m",
        ),
        _rule(
            "HttpPruefungScheitert",
            _probe("http"),
            SEVERITY_CRITICAL,
            "{{ $labels.probe }} ({{ $labels.server }}) antwortet nicht wie erwartet",
            "Statuscode außerhalb 2xx, Suchwort fehlt, Zertifikat ungültig oder keine Antwort."
            " Adresse im Browser aufrufen.",
            url=url,
            for_="3m",
        ),
        _rule(
            "HttpLangsam",
            'avg_over_time(probe_duration_seconds{job="blackbox",check="http"}[5m]) > 2'
            ' and on (instance, server) probe_success{job="blackbox",check="http"} == 1',
            SEVERITY_WARNING,
            "{{ $labels.probe }} ({{ $labels.server }}) antwortet seit 5 Minuten langsamer"
            " als 2 Sekunden",
            "Last und Abhängigkeiten der Anwendung prüfen.",
            url=url,
            for_="5m",
        ),
        _rule(
            "HttpZertifikatLaeuftAb",
            'probe_ssl_earliest_cert_expiry{job="blackbox",check="http"} - time() < 3 * 86400',
            SEVERITY_CRITICAL,
            "Das Zertifikat von {{ $labels.probe }} läuft in weniger als 3 Tagen ab",
            "Zertifikat erneuern.",
            url=url,
        ),
        _rule(
            "HttpZertifikatLaeuftAb",
            'probe_ssl_earliest_cert_expiry{job="blackbox",check="http"} - time() < 20 * 86400',
            SEVERITY_WARNING,
            "Das Zertifikat von {{ $labels.probe }} läuft in weniger als 20 Tagen ab",
            "Zertifikat erneuern.",
            url=url,
        ),
        _rule(
            "PingFehlt",
            _probe("ping"),
            SEVERITY_WARNING,
            "{{ $labels.server }} antwortet nicht auf Ping",
            "Nur ein Hinweis: Ob der Server ausgefallen ist, sagt der Heartbeat. ICMP kann"
            " gesperrt sein.",
            url=url,
            for_="3m",
        ),
        _rule(
            "PruefungFlattert",
            'changes(probe_success{job="blackbox"}[30m]) >= 4'
            " or changes(portal_probe_success[30m]) >= 4",
            SEVERITY_WARNING,
            "{{ $labels.probe }} auf {{ $labels.server }} wechselt ständig zwischen erreichbar"
            " und nicht erreichbar",
            "Mindestens vier Wechsel in 30 Minuten: Netz, Last oder ein Neustart in Schleife.",
            url=url,
        ),
        _rule(
            "PrueferNichtErreichbar",
            'up{job="blackbox"} == 0',
            SEVERITY_WARNING,
            "Die Prüfung {{ $labels.probe }} von {{ $labels.server }} liefert kein Ergebnis",
            "Unbekannt, nicht ausgefallen: Der Blackbox Exporter des Bündels antwortet nicht."
            " Aufgabe bzw. Container prüfen.",
            for_="5m",
        ),
        _rule(
            COLLECTOR_DOWN,
            "time() - portal_collector_last_seen_timestamp_seconds"
            f" > {inputs.settings.collector_stale_seconds}",
            SEVERITY_CRITICAL,
            "Der Zulieferer {{ $labels.collector }} meldet keine Ergebnisse mehr",
            "Unbekannt, nicht ausgefallen: Seine Server werden gerade nicht geprüft. Auf dem"
            " Verwaltungsrechner die geplante Aufgabe des Heartbeat-Laufs, das Netz zum Portal"
            " und das API-Token prüfen.",
        ),
    ]


def vulnerability_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    """Seit 3.8.0: Der Abruf aus dem Security Center gelingt seit Tagen nicht."""
    days = inputs.vulnerability_fetch_days
    url = f"{inputs.base_url}/{VULNERABILITIES_APP}/runs" if inputs.base_url else ""
    return [
        _rule(
            "SchwachstellenAbrufScheitert",
            f"portal_vulnerabilities_fetch_age_seconds > {days * 86400}",
            SEVERITY_WARNING,
            f"Seit mehr als {days} Tag{'en' if days != 1 else ''} gelang kein Abruf der"
            " Schwachstellen aus dem Security Center",
            "Seite „Abrufe“ der Anwendung Schwachstellen ansehen und „Verbindung prüfen“:"
            " Adresse, API-Schlüssel, Zertifikat, Erreichbarkeit. Die angezeigten Funde sind"
            " so alt wie der letzte gelungene Abruf.",
            url=url,
        )
    ]


def ad_group_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    """Seit 3.25.0: Mitglieder einer beobachteten AD-Gruppe haben sich geändert. Die Warnung
    nennt Gruppe und Domäne, keine Personen; sie endet, wenn das Fenster abgelaufen ist."""
    url = f"{inputs.base_url}/{ADWATCH_APP}/" if inputs.base_url else ""
    return [
        _rule(
            "AdGruppeGeaendert",
            "portal_ad_group_changes > 0",
            SEVERITY_WARNING,
            "Mitglieder der AD-Gruppe {{ $labels.group }} ({{ $labels.domain }}) haben sich"
            " geändert: {{ $value }} Änderung(en)",
            "Im AD-Gruppen-Wächter nachsehen, wer dazukam oder wegfiel, und ob die Änderung"
            " beauftragt war. Geklärt? Dann dort an der Gruppe „Als geklärt markieren“; die"
            " nächste Änderung meldet sich wieder.",
            url=url,
            occurred=_occurred_from(
                "portal_ad_group_last_change_timestamp_seconds", "domain", "group"
            ),
        ),
        _rule(
            "AdGruppeNichtPruefbar",
            "portal_ad_group_check_failed == 1",
            SEVERITY_WARNING,
            "Die AD-Gruppe {{ $labels.group }} ({{ $labels.domain }}) lässt sich nicht prüfen",
            "Der Grund steht im AD-Gruppen-Wächter an der Gruppe: Name der Gruppe, AD-Zugang,"
            " Erreichbarkeit der Domäne. Bis dahin bleiben Änderungen unbemerkt.",
            url=url,
            for_="2h",
        ),
    ]


AUTOMIC_FAILED = "AutomicJobFehler"
AUTOMIC_OVERDUE = "AutomicJobLaeuftZuLange"
AUTOMIC_SILENCE = "AutomicStille"
AUTOMIC_ABSENT = "AutomicJobBleibtAus"
AUTOMIC_UNREACHABLE = "AutomicNichtErreichbar"
AUTOMIC_LONGER = "AutomicJobLaeuftLaengerAlsSonst"
AUTOMIC_SHORTER = "AutomicJobKuerzerAlsSonst"


def automic_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    """Seit 3.40.0: fehlgeschlagene, hängende und ausbleibende Läufe,
    Stille im Mandanten und ein Abruf, der scheitert. Die Grenzen rechnet das Portal; die Regeln
    prüfen nur, ob es eine Reihe gibt."""
    url = f"{inputs.base_url}/{AUTOMIC_APP}/" if inputs.base_url else ""
    rules = [
        _rule(
            AUTOMIC_FAILED,
            "portal_automic_run_failed == 1",
            SEVERITY_CRITICAL,
            "Automic: {{ $labels.name }} ({{ $labels.type }}) ist fehlgeschlagen oder blockiert,"
            " Status {{ $labels.status }} {{ $labels.status_text }}",
            "Lauf {{ $labels.run_id }} in der AWI ansehen (Report, Rückgabecode). Die Meldung"
            " endet, sobald ein späterer Lauf desselben Objekts gelingt oder der Fehllauf in"
            " der Anwendung Automic als geklärt markiert ist.",
            url=url,
            occurred=_occurred_from("portal_automic_run_failed_timestamp_seconds", "run_id"),
        ),
        _rule(
            AUTOMIC_OVERDUE,
            "portal_automic_run_overdue_seconds > 0",
            SEVERITY_WARNING,
            "Automic: {{ $labels.name }} ({{ $labels.type }}) läuft länger als erwartet",
            "Lauf {{ $labels.run_id }} in der AWI ansehen: wartet er auf etwas, hängt der Agent?"
            " Die Grenze ist die Schätzung von Automic mal Faktor oder eine feste Grenze.",
            url=url,
        ),
        _rule(
            AUTOMIC_LONGER,
            'portal_automic_run_unusual_seconds{kind="lang"} > 0',
            SEVERITY_WARNING,
            "Automic: {{ $labels.name }} ({{ $labels.type }}) läuft deutlich länger als sonst",
            "Lauf {{ $labels.run_id }} ansehen. Üblich sind etwa {{ $labels.median_seconds }}"
            " Sekunden (Median der letzten 30 gelungenen Läufe); gemeldet wird weit außerhalb"
            " der Streuung (3 Quartilsabstände).",
            url=url,
        ),
        _rule(
            AUTOMIC_SHORTER,
            'portal_automic_run_unusual_seconds{kind="kurz"} > 0',
            SEVERITY_WARNING,
            "Automic: {{ $labels.name }} ({{ $labels.type }}) war deutlich kürzer als sonst",
            "Lauf {{ $labels.run_id }} endete ohne Fehler, aber viel früher als üblich (etwa"
            " {{ $labels.median_seconds }} Sekunden): hat er seine Arbeit getan? Report ansehen."
            " Die Meldung endet mit dem nächsten unauffälligen Lauf.",
            url=url,
        ),
        _rule(
            AUTOMIC_ABSENT,
            "portal_automic_job_absent_seconds > 0",
            SEVERITY_WARNING,
            "Automic: {{ $labels.name }} ({{ $labels.type }}) wurde deutlich länger als üblich"
            " nicht gestartet",
            "Zeitplan, Kalender und Ereignisse des Jobs in Automic prüfen, z. B. nach einem"
            " Update oder einer Änderung am Zeitplan. Der übliche Abstand ist aus den Läufen der"
            " letzten Wochen gelernt.",
            url=url,
            for_="10m",
        ),
        _rule(
            AUTOMIC_UNREACHABLE,
            "portal_automic_fetch_failures >= 3",
            SEVERITY_CRITICAL,
            "Automic: Abruf scheitert {{ $value }}-mal in Folge ({{ $labels.reason }})",
            "Bei „anmeldung“: Token und Rechte des Automic-Benutzers prüfen. Sonst: Erreichbarkeit"
            " von Automic, Adresse und Zertifikat. In der Anwendung Automic „Verbindung prüfen“."
            " Bis dahin meldet das Portal keine Fehler aus Automic.",
            url=url,
        ),
    ]
    if inputs.automic_silence_minutes > 0:
        seconds = inputs.automic_silence_minutes * 60
        rules.insert(
            2,
            _rule(
                AUTOMIC_SILENCE,
                f"(time() - portal_automic_last_activation_timestamp_seconds > {seconds})"
                " and on() portal_automic_fetch_ok == 1",
                SEVERITY_CRITICAL,
                f"Automic: seit mehr als {inputs.automic_silence_minutes} Minuten wurde im"
                " Mandanten kein Lauf gestartet",
                "Läuft die Automation Engine, sind die Zeitpläne aktiv (etwa nach einem Update)?"
                " Geplante Wartung von Automic als Wartungsfenster im Monitoring eintragen.",
                url=url,
            ),
        )
    return rules


LICENSE_EXPIRES = "LizenzLaeuftAb"
CREDENTIAL_EXPIRES = "ZugangLaeuftAb"
LICENSE_NEARLY_FULL = "LizenzFastAufgebraucht"
LICENSE_OVERBOOKED = "LizenzUeberbucht"
LICENSE_SOURCE_FAILS = "ZugangQuelleScheitert"
CREDENTIAL_LOCKED = "ZugangGesperrt"
LICENSE_REPORT_STALE = "LizenzMeldungVeraltet"
LICENSE_POOL_MISMATCH = "LizenzpoolUneinheitlich"
PUSH_CHECK_FAILS = "PruefungMeldetFehler"
PUSH_CHECK_STALE = "PruefungVeraltet"


def license_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    """Seit 3.41.0: Ablauf von Lizenzen und Zugängen, Auslastung der
    Lizenzen, scheiternde Quellen. Fristen und Stufe rechnet das Portal je Eintrag (eigene Fristen
    möglich); die Regeln prüfen nur die Stufe."""
    url = f"{inputs.base_url}/{LICENSES_APP}/" if inputs.base_url else ""
    servers = "{{ if $labels.servers }} Server: {{ $labels.servers }}.{{ end }}"
    who = "{{ if $labels.responsible }} Zuständig: {{ $labels.responsible }}.{{ end }}"
    rules: list[dict[str, object]] = []
    for name, kind, title, hint in (
        (
            LICENSE_EXPIRES,
            "lizenz",
            "Lizenz {{ $labels.name }}",
            "Verlängern oder kündigen; danach das neue Ende in der Lizenz eintragen.",
        ),
        (
            CREDENTIAL_EXPIRES,
            "zugang",
            "Zugang {{ $labels.name }}",
            "Erneuern und dort eintragen, wo er genutzt wird; bei einem Zugang von Hand das neue"
            " Ablaufdatum im Portal eintragen.",
        ),
    ):
        for severity in (SEVERITY_WARNING, SEVERITY_CRITICAL):
            rules.append(
                _rule(
                    name,
                    f'portal_licenses_expiry_days{{kind="{kind}",level="{severity}"}}',
                    severity,
                    f"{title}: "
                    "{{ if lt $value 0.0 }}abgelaufen ({{ $value }} Tage)"
                    "{{ else }}läuft in {{ $value }} Tagen ab{{ end }}",
                    hint + who + servers,
                    url=url,
                )
            )
    # Seit 3.43.0 auch Lizenzpools (Label kind="pool"); ihre Mitglieder melden keine Auslastung.
    what = '{{ if eq $labels.kind "pool" }}Lizenzpool{{ else }}Lizenz{{ end }}'
    rules.append(
        _rule(
            LICENSE_NEARLY_FULL,
            'portal_licenses_usage_percent{level="warning"}',
            SEVERITY_WARNING,
            what + " {{ $labels.name }}: {{ $value }} % genutzt",
            "Nachkaufen oder Nutzung prüfen." + who,
            url=url,
        )
    )
    rules.append(
        _rule(
            LICENSE_OVERBOOKED,
            'portal_licenses_usage_percent{level="critical"}',
            SEVERITY_CRITICAL,
            # Seit 3.42.0 ohne Labels used/purchased (jede Änderung hätte eine neue Reihe
            # angelegt); die Zahlen stehen in portal_licenses_used/_purchased.
            what + " {{ $labels.name }} überbucht: {{ $value }} % genutzt",
            "Nachkaufen oder Nutzung zurückfahren; danach die Zahlen in der Lizenz eintragen."
            + who,
            url=url,
        )
    )
    rules.append(
        _rule(
            LICENSE_POOL_MISMATCH,
            "portal_licenses_pool_mismatch == 1",
            SEVERITY_WARNING,
            "Lizenzpool {{ $labels.name }}: Mitglieder nennen verschiedene Werte für gekauft",
            "Ein Pool teilt sich einen Bestand; das Portal rechnet mit dem höchsten Wert. Die Zahl"
            " in den Lizenzen angleichen oder die abweichende Lizenz aus dem Pool nehmen." + who,
            url=url,
        )
    )
    # Seit 3.42.0: gesperrtes AD-Konto (eigener Prüflauf alle paar Minuten). Die Entwarnung kommt
    # von selbst: Ist das Konto entsperrt, verschwindet seine Reihe.
    rules.append(
        _rule(
            CREDENTIAL_LOCKED,
            "portal_licenses_locked == 1",
            SEVERITY_CRITICAL,
            "AD-Konto {{ $labels.name }} gesperrt",
            "Zu viele falsche Kennwörter: Wo das Konto genutzt wird, steht das alte Kennwort"
            " vermutlich noch (Dienst, Aufgabe, Anbindung). Ursache beheben, dann im AD entsperren."
            + who
            + servers,
            url=url,
        )
    )
    # Seit 3.42.0: Lizenzen, deren Zahlen ein Skript per API meldet. Die Reihe gibt es nur,
    # solange die Meldung ausbleibt (Frist LICENSES_REPORT_STALE_MINUTES).
    rules.append(
        _rule(
            LICENSE_REPORT_STALE,
            "portal_licenses_report_stale_hours",
            SEVERITY_WARNING,
            "Lizenz {{ $labels.name }}: seit {{ $value }} Stunden keine Meldung",
            "Das Skript, das die Zahlen meldet (Herkunft {{ $labels.source }}), läuft nicht oder"
            " erreicht das Portal nicht; die Zahlen sind auf dem alten Stand. Ob es selbst einen"
            " Fehler meldet, zeigt Monitoring unter „Gemeldete Prüfungen“." + who,
            url=url,
        )
    )
    if inputs.licenses_failures > 0:
        rules.append(
            _rule(
                LICENSE_SOURCE_FAILS,
                f"portal_licenses_fetch_failures >= {inputs.licenses_failures}",
                SEVERITY_WARNING,
                "Lizenzen und Zugänge: Abruf aus {{ $labels.source }} scheitert {{ $value }}-mal"
                " in Folge",
                "Den Grund zeigt die Anwendung unter „Abrufe“: AD-Zugang oder Azure-DevOps-"
                "Anbindung, Erreichbarkeit. Bis dahin bleiben Abläufe dieser Quelle auf dem alten"
                " Stand. Quelle adlock: die Prüfung auf Sperre der AD-Konten.",
                url=url,
            )
        )
    return rules


def push_check_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    """Seit 3.42.0: Push-Prüfungen. Der gemeldete Stand ist der Schweregrad; „veraltet“ ist
    kritisch, weil dann niemand mehr sagt, ob der überwachte Lauf noch klappt."""
    url = f"{inputs.base_url}/{MONITORING_APP}/push" if inputs.base_url else ""
    titles = {SEVERITY_WARNING: "Warnung", SEVERITY_CRITICAL: "kritisch"}
    rules = [
        _rule(
            PUSH_CHECK_FAILS,
            f'portal_push_check_problem{{status="{severity}"}} == 1',
            severity,
            "Prüfung {{ $labels.name }}: {{ if $labels.message }}{{ $labels.message }}"
            f"{{{{ else }}}}{titles[severity]}{{{{ end }}}}",
            "Gemeldet von {{ $labels.collector }}. Ursache beim überwachten Lauf beheben; die"
            " Entwarnung kommt mit der nächsten Meldung „ok“.",
            url=url,
        )
        for severity in (SEVERITY_WARNING, SEVERITY_CRITICAL)
    ]
    rules.append(
        _rule(
            PUSH_CHECK_STALE,
            "portal_push_check_stale_minutes",
            SEVERITY_CRITICAL,
            "Prüfung {{ $labels.name }}: seit {{ $value }} Minuten keine Meldung",
            "Erwartet alle {{ $labels.expected }} Minuten von {{ $labels.collector }}. Läuft das"
            " meldende Skript (Aufgabenplanung, Konto, Erreichbarkeit des Portals)? Wird die"
            " Prüfung nicht mehr gebraucht, in Monitoring unter „Gemeldete Prüfungen“ löschen.",
            url=url,
        )
    )
    return rules


API_TOKEN_EXPIRES = "ApiTokenLaeuftAb"  # noqa: S105 - Name eines Alarms
API_TOKEN_WARN_DAYS = 14
"""Wie ``apitokens.WARN_DAYS``; ein Test hält beide gleich."""


BACKUP_FAILED = "PortalBackupGescheitert"
BACKUP_OVERDUE = "PortalBackupUeberfaellig"
JOB_FAILING = "PortalLaufScheitert"
JOB_FAILURES = 3
"""So oft muss ein Hintergrundlauf in Folge scheitern, bis er meldet."""


def operation_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    url = f"{inputs.base_url}/{MONITORING_APP}/status" if inputs.base_url else ""
    runs = f"{inputs.base_url}/info#laeufe" if inputs.base_url else ""
    return [
        _rule(
            "PortalNichtAbfragbar",
            'up{job="portal"} == 0',
            SEVERITY_CRITICAL,
            "Prometheus erreicht das Portal nicht",
            "Portal und seine Aufgabe bzw. seinen Container prüfen.",
            url=url,
            for_="3m",
        ),
        _rule(
            API_TOKEN_EXPIRES,
            f"portal_api_token_expiry_timestamp_seconds - time() < {API_TOKEN_WARN_DAYS * 86400}",
            SEVERITY_WARNING,
            "Das API-Token des Clients {{ $labels.client }} läuft in weniger als"
            f" {API_TOKEN_WARN_DAYS} Tagen ab oder ist abgelaufen",
            "Auf der Seite API im Reiter „Tokens“ ein neues Token für den Client anlegen, im"
            " Skript eintragen und das alte sperren oder löschen. Ein abgelaufenes Token lehnt"
            " die API mit 401 ab.",
            url=f"{inputs.base_url}/api?tab=tokens" if inputs.base_url else "",
        ),
        _rule(
            BACKUP_FAILED,
            'portal_backup_problem{reason="failed"} == 1',
            SEVERITY_WARNING,
            "Das Backup des Portals ist gescheitert",
            "Das Portal versucht es stündlich erneut. Ursache unter Info, Reiter „Letzte Läufe“:"
            " Speicherplatz und Schreibrecht im Backup-Ordner prüfen.",
            url=runs,
        ),
        _rule(
            BACKUP_OVERDUE,
            'portal_backup_problem{reason="overdue"} == 1',
            SEVERITY_CRITICAL,
            "Seit mehr als zwei Takten gibt es kein neues Backup des Portals",
            "Unter Info, Reiter „Letzte Läufe“, steht der letzte Versuch. Ohne neuen Versuch läuft"
            " der Zeitplan nicht: Protokoll des Portals prüfen. Bis dahin von Hand sichern.",
            url=runs,
            for_="30m",
        ),
        _rule(
            JOB_FAILING,
            f"portal_job_failures >= {JOB_FAILURES}",
            SEVERITY_WARNING,
            "Hintergrundlauf „{{ $labels.title }}“ scheitert, {{ $value }} Mal in Folge",
            "Unter Info, Reiter „Letzte Läufe“, steht die Ursache des letzten Versuchs,"
            " Einzelheiten im Protokoll des Portals.",
            url=runs,
            for_="15m",
        ),
        _rule(
            WATCHDOG,
            "vector(1)",
            "none",
            "Überwachung läuft",
            "Diese Nachricht kommt einmal am Tag. Bleibt sie aus, ist Prometheus, Alertmanager "
            "oder der Versand gestört.",
            url=url,
        ),
    ]


SAP_BAD = "SapFehler"
SAP_WARN = "SapWarnung"
SAP_STALE = "SapBerichtBleibtAus"


def sap_rules(inputs: RuleInputs) -> list[dict[str, object]]:
    """Seit 3.45.0: Befunde der Anwendung SAP. Die Stufe je Prüfung rechnet das Portal
    (``portal_sap_problem``); eine Regel je Stufe, die Prüfung steht im Label ``title``."""
    url = f"{inputs.base_url}/{SAP_APP}/systems/{{{{ $labels.sid }}}}" if inputs.base_url else ""
    where = "SAP {{ $labels.sid }}, {{ $labels.datenbank }}"
    return [
        _rule(
            SAP_BAD,
            'portal_sap_problem{level="bad"} == 1',
            SEVERITY_CRITICAL,
            where + ": {{ $labels.title }}",
            "Auf der Seite des Systems steht, was die Prüfung fand. Nicht erreichbar, DB nicht"
            " aktiv, Replikation mit Fehler, Backup gescheitert oder zu alt.",
            url=url,
        ),
        _rule(
            SAP_WARN,
            'portal_sap_problem{level="warn"} == 1',
            SEVERITY_WARNING,
            where + ": {{ $labels.title }}",
            "Auf der Seite des Systems steht, was die Prüfung fand; auch eine gescheiterte"
            " Abfrage des Skripts zählt als Warnung.",
            url=url,
        ),
        _rule(
            SAP_STALE,
            "portal_sap_database_stale == 1",
            SEVERITY_WARNING,
            where + ": kein Bericht seit drei Intervallen",
            "Läuft hana-abfrage.py noch per Zeitplan, und erreicht es das Portal? Fehler des"
            " Skripts stehen in seiner Ausgabe bzw. im Ereignisprotokoll.",
            url=url,
        ),
    ]


AREA_LICENSES = "lizenzen"
AREA_CERTIFICATES = "zertifikate"
AREA_AUTOMIC = "automic"
AREA_PUSH = "push"
AREA_SERVER = "server"
AREA_SECURITY = "sicherheit"
AREA_AD = "ad"
AREA_SAP = "sap"
AREA_TITLES = {
    AREA_LICENSES: "Lizenzen und Zugänge",
    AREA_CERTIFICATES: "Zertifikate",
    AREA_AUTOMIC: "Automic",
    # „Monitoring“ statt „Push-Prüfungen“: Den Namen verstand beim Abonnieren niemand.
    AREA_PUSH: "Monitoring",
    AREA_SERVER: "Server",
    AREA_SECURITY: "Sicherheit",
    AREA_AD: "AD-Gruppen",
    AREA_SAP: "SAP",
}
"""Bereiche, die Benutzer abonnieren können (seit 3.44.0).
Label ``bereich`` an jeder Regel eines Bereichs; Regeln ohne das Label gehen nur an die Ziele der
Verwaltung (Betrieb des Portals, Prüfer, Zulieferer)."""

_SECURITY_ALERTS = {"DefenderBefund", "DefenderEchtzeitschutzAus"}
_CERTIFICATE_ALERTS = {
    "ZertifikatAufServerAbgelaufen",
    "ZertifikatAufServerLaeuftAb",
    "HttpZertifikatLaeuftAb",
}
"""Zertifikate auf Servern und an Adressen: Bereich Zertifikate."""
_OPERATION_ALERTS = {"PrueferNichtErreichbar", COLLECTOR_DOWN, PARENT_DOWN}


def _area(rules: list[dict[str, object]], area: str) -> list[dict[str, object]]:
    for rule in rules:
        name = rule["alert"]
        labels = rule["labels"]
        if not isinstance(labels, dict) or name in _OPERATION_ALERTS:
            continue
        if labels.get("severity") == "none":
            continue
        if name in _SECURITY_ALERTS:
            labels["bereich"] = AREA_SECURITY
        elif name in _CERTIFICATE_ALERTS:
            labels["bereich"] = AREA_CERTIFICATES
        else:
            labels["bereich"] = area
    return rules


def rule_file(inputs: RuleInputs) -> dict[str, object]:
    groups = [{"name": "portal-betrieb", "rules": operation_rules(inputs)}]
    parts = (
        (inputs.systems, "portal-server", system_rules, AREA_SERVER),
        (inputs.certificates, "portal-zertifikate", certificate_rules, AREA_CERTIFICATES),
        (inputs.probes, "portal-erreichbarkeit", probe_rules, AREA_SERVER),
        (
            inputs.vulnerability_fetch_days > 0,
            "portal-schwachstellen",
            vulnerability_rules,
            AREA_SECURITY,
        ),
        (inputs.ad_groups, "portal-ad-gruppen", ad_group_rules, AREA_AD),
        (inputs.automic, "portal-automic", automic_rules, AREA_AUTOMIC),
        (inputs.licenses, "portal-lizenzen", license_rules, AREA_LICENSES),
        (inputs.push_checks, "portal-push-pruefungen", push_check_rules, AREA_PUSH),
        (inputs.sap, "portal-sap", sap_rules, AREA_SAP),
    )
    for wanted, name, build, area in parts:
        if wanted:
            groups.append({"name": name, "rules": _area(build(inputs), area)})
    if inputs.runbooks is not None:
        _add_runbooks(groups, inputs.runbooks, inputs.base_url)
    return {"groups": groups}


def _add_runbooks(groups: list[dict], runbooks: Runbooks, base_url: str | None) -> None:
    """Seit 3.66.0: Annotation ``runbook_url`` an jede Regel, für die es ein Ziel gibt."""
    for group in groups:
        for rule in group["rules"]:
            value = runbooks.annotation(str(rule["alert"]), base_url)
            annotations = rule.get("annotations")
            if value and isinstance(annotations, dict):
                annotations[ANNOTATION] = value


def alert_types(inputs: RuleInputs) -> list[tuple[str, str]]:
    """Alle Alarmarten der eingeschalteten Anwendungen: (Name, Kurzbeschreibung), sortiert.

    Regeln gleichen Namens (etwa Warnung und kritisch) erscheinen einmal; der Betrieb (Watchdog,
    Testnachricht) fehlt, er ist kein Alarm, für den jemand eine Anleitung braucht."""
    found: dict[str, str] = {}
    for group in rule_file(replace(inputs, runbooks=None))["groups"]:  # type: ignore[union-attr]
        for rule in group["rules"]:
            name = str(rule["alert"])
            if name in (WATCHDOG, TEST_ALERT):
                continue
            annotations = rule.get("annotations") or {}
            summary = str(annotations.get("summary", "")) if isinstance(annotations, dict) else ""
            found.setdefault(name, summary)
    return sorted(found.items(), key=lambda item: item[0].casefold())
