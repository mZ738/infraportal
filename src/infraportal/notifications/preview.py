"""Was ein Abonnement als Benachrichtigung bringt (seit 3.63.0).

Das Formular eines Abonnements zeigt je Bereich die Meldungen, die diese Installation dafür
gerade erzeugen kann: gelesen aus denselben Regeln, die an Prometheus gehen
(``monitoring/rules.py``), also nur das, was eingeschaltet ist. Den Satz dazu liefert
``DESCRIPTIONS``; die Meldung selbst nennt beim Versand den betroffenen Eintrag.
Ein Test hält die Liste vollständig: Jede Regel mit Bereich braucht hier einen Satz.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..monitoring.rules import RuleInputs, rule_file
from .areas import AREAS

DESCRIPTIONS: dict[str, str] = {
    # Server
    "DienstSteht": "Ein Dienst mit Starttyp „Automatisch“ läuft nicht.",
    "DienstWartetAufVoraussetzung": (
        "Der automatische Start eines Dienstes wartet, weil eine Abhängigkeit nicht läuft."
    ),
    "GeplanteAufgabeFehlgeschlagen": "Eine geplante Aufgabe endete mit einem Fehler.",
    "UnerwarteterNeustart": "Der Server wurde unerwartet neu gestartet (Ereignis 41 oder 6008).",
    "SupportEnde": "Das Support-Ende des Betriebssystems naht oder ist erreicht.",
    "LaufzeitOhneSupport": "Auf dem Server läuft PHP, Java oder .NET ohne Support.",
    "LaufzeitSupportEndet": "Der Support einer Laufzeit (PHP, Java, .NET) endet bald.",
    "LaufwerkFastVoll": "Ein Laufwerk hat kaum noch freien Platz.",
    "LaufwerkLaeuftVoll": "Ein Laufwerk ist nach der Prognose in wenigen Tagen voll.",
    "CpuAuslastungHoch": "Die CPU liegt im Mittel über der Schwelle des Servers.",
    "CpuAuslastungUngewoehnlich": (
        "Die CPU liegt deutlich über dem, was für diesen Server in den letzten 7 Tagen üblich war."
    ),
    "ArbeitsspeicherKnapp": "Der verfügbare Arbeitsspeicher liegt unter der Schwelle des Servers.",
    "PatchdayFehlt": "Auf dem Server fehlt der letzte Patchday.",
    "MeldungBleibtAus": "Vom Server kommt seit 7 Tagen keine Meldung oder Abfrage.",
    "AbfrageScheitert": "Die Abfrage des Servers durch das Portal scheitert.",
    "ServerNichtErreichbar": "Der Server ist nicht erreichbar.",
    "PortNichtErreichbar": "Ein überwachter Port des Servers antwortet nicht.",
    "HttpPruefungScheitert": "Eine überwachte Adresse antwortet nicht wie erwartet.",
    "HttpLangsam": "Eine überwachte Adresse antwortet anhaltend langsam.",
    "PingFehlt": "Der Server antwortet nicht auf Ping.",
    "PruefungFlattert": "Eine Prüfung wechselt ständig zwischen erreichbar und nicht erreichbar.",
    # Zertifikate
    "ZertifikatLaeuftAb": "Ein Zertifikat aus dem Inventar läuft bald ab oder ist abgelaufen.",
    "ZertifikatAufServerAbgelaufen": "Auf einem Server liegt ein abgelaufenes Zertifikat.",
    "ZertifikatAufServerLaeuftAb": (
        "Ein Zertifikat auf einem Server läuft bald ab oder fehlt im Inventar."
    ),
    "AdresseLiefertAnderesZertifikat": (
        "Eine Adresse liefert ein anderes Zertifikat als im Inventar oder ein unbekanntes."
    ),
    "ZertifikatErneuerungAusgeblieben": (
        "Ein Zertifikat mit automatischer Erneuerung ist 14 Tage vor Ablauf nicht erneuert."
    ),
    "HttpZertifikatLaeuftAb": "Das Zertifikat einer überwachten Adresse läuft bald ab.",
    # Sicherheit
    "DefenderEchtzeitschutzAus": "Der Echtzeitschutz von Defender ist auf einem Server aus.",
    "DefenderBefund": "Defender meldet einen Befund, zum Beispiel alte Signaturen.",
    "SchwachstellenAbrufScheitert": "Der Abruf der Schwachstellen gelingt seit Tagen nicht.",
    # AD-Gruppen
    "AdGruppeGeaendert": "Die Mitglieder einer überwachten AD-Gruppe haben sich geändert.",
    "AdGruppeNichtPruefbar": "Eine überwachte AD-Gruppe lässt sich nicht prüfen.",
    # Automic
    "AutomicJobFehler": "Ein Job ist fehlgeschlagen oder blockiert.",
    "AutomicJobLaeuftZuLange": "Ein Job läuft länger als erwartet.",
    "AutomicStille": "Im Mandanten wurde längere Zeit kein Lauf gestartet.",
    "AutomicJobLaeuftLaengerAlsSonst": "Ein Job läuft deutlich länger als seine bisherigen Läufe.",
    "AutomicJobKuerzerAlsSonst": "Ein Job endete deutlich früher als seine bisherigen Läufe.",
    "AutomicJobBleibtAus": "Ein Job wurde deutlich länger als üblich nicht gestartet.",
    "AutomicNichtErreichbar": "Der Abruf aus Automic scheitert mehrfach in Folge.",
    # Lizenzen und Zugänge
    "LizenzLaeuftAb": "Eine Lizenz läuft bald ab oder ist abgelaufen.",
    "ZugangLaeuftAb": "Ein Zugang (Kennwort, Schlüssel, Token) läuft bald ab oder ist abgelaufen.",
    "LizenzFastAufgebraucht": "Eine Lizenz oder ein Pool ist fast aufgebraucht.",
    "LizenzUeberbucht": "Eine Lizenz oder ein Pool ist überbucht.",
    "LizenzpoolUneinheitlich": "Die Mitglieder eines Pools nennen verschiedene Werte für gekauft.",
    "ZugangGesperrt": "Ein AD-Konto aus den Zugängen ist gesperrt.",
    "LizenzMeldungVeraltet": "Zu einer Lizenz kommt keine Meldung der Zahlen mehr.",
    "ZugangQuelleScheitert": "Der Abruf aus einer automatischen Quelle scheitert mehrfach.",
    # Monitoring (gemeldete Prüfungen)
    "PruefungMeldetFehler": "Eine gemeldete Prüfung steht auf Warnung oder kritisch.",
    "PruefungVeraltet": "Eine gemeldete Prüfung meldet sich nicht mehr.",
    # SAP
    "SapFehler": "Eine Prüfung eines SAP-Systems meldet einen Fehler.",
    "SapWarnung": "Eine Prüfung eines SAP-Systems meldet eine Warnung.",
    "SapBerichtBleibtAus": "Von einem SAP-System kommt kein Bericht mehr.",
}

SEVERITY_ORDER = ("critical", "warning")


@dataclass(frozen=True)
class Preview:
    """Eine Meldung eines Bereichs, wie sie das Formular zeigt."""

    name: str
    text: str
    severities: tuple[str, ...]
    """Stufen, in denen die Meldung kommen kann (``critical``, ``warning``)."""

    def reaches(self, min_severity: str) -> bool:
        """Ob ein Abonnement mit dieser Mindeststufe die Meldung überhaupt bekommt."""
        return min_severity != "critical" or "critical" in self.severities


def event_previews() -> dict[str, list[Preview]]:
    """Seit 3.72.0: Bereiche, die ein Ereignis melden (``Area.event``). Dafür gibt es keine
    Regel in Prometheus; die Nachricht stellt das Portal selbst zu, immer als „kritisch“."""
    return {
        area.key: [Preview(area.key, area.event, ("critical",))]
        for area in AREAS.values()
        if area.event
    }


def previews(inputs: RuleInputs) -> dict[str, list[Preview]]:
    """Je Bereich die Meldungen der aktiven Regeln, kritische zuerst, sonst wie im Regelwerk."""
    found: dict[str, dict[str, set[str]]] = {}
    for group in rule_file(inputs)["groups"]:  # type: ignore[union-attr]
        for rule in group["rules"]:
            labels = rule["labels"]
            area = labels.get("bereich")
            if not area:
                continue
            found.setdefault(area, {}).setdefault(rule["alert"], set()).add(
                labels.get("severity", "")
            )
    result: dict[str, list[Preview]] = {}
    for area, names in found.items():
        rows = [
            Preview(
                name,
                DESCRIPTIONS.get(name, name),
                tuple(s for s in SEVERITY_ORDER if s in severities),
            )
            for name, severities in names.items()
        ]
        rows.sort(key=lambda row: "critical" not in row.severities)
        result[area] = rows
    return result
