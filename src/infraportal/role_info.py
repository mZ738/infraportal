"""Was die Rollen „Nur-Lesen“ und „Benutzer“ in jeder Anwendung bedeuten (seit 3.32.0).

Gezeigt unter Verwaltung → Berechtigungen hinter dem „i“ jeder Spalte. Die Texte folgen dem
Code: „Benutzer“ ist, was `require_write` und der `AccessGuard` (jede schreibende Anfrage) von
„Nur-Lesen“ fernhalten. Wer in einer Anwendung eine Aktion ergänzt oder an eine Rolle bindet,
zieht den Text hier nach; `tests/kern/test_berechtigungen.py` verlangt einen Eintrag je Anwendung.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import (
    AD_APP,
    ADCOMPARE_APP,
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    FIREWALL_APP,
    GIT_APP,
    LICENSES_APP,
    MONITORING_APP,
    REPORTS_APP,
    SAP_APP,
    SAPPACKAGES_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
)
from .team_term import filled


@filled("viewer", "user", "admin")
@dataclass(frozen=True)
class RoleInfo:
    viewer: str
    """Was „Nur-Lesen“ sieht."""
    user: str = ""
    """Was „Benutzer“ zusätzlich darf; leer, wenn sich die Rollen nicht unterscheiden."""
    admin: str = ""
    """Was in dieser Anwendung Admins vorbehalten bleibt; leer, wenn nichts."""


ROLE_INFO: dict[str, RoleInfo] = {
    CERTIFICATES_APP: RoleInfo(
        viewer="Sieht alle Zertifikate, Ablaufdaten und die Überwachung mit ihren Ergebnissen.",
        user=(
            "Zertifikate hochladen, bearbeiten, archivieren und löschen, Zertifikate von einem "
            "Server übernehmen; Überwachungsziele eintragen, pausieren, löschen und sofort "
            "prüfen; den Lauf für Tickets anstoßen."
        ),
    ),
    FIREWALL_APP: RoleInfo(
        viewer="Sieht alle Server, Regeln und Tickets.",
        user=(
            "Regeln anlegen, bearbeiten und löschen; Client-Netze anlegen, bearbeiten und "
            "löschen; Tickets erneut senden oder verwerfen. Die Stammdaten der Server pflegt "
            "die Rolle „Benutzer“ in Server / Systeme (ohne diese Anwendung: hier)."
        ),
    ),
    AD_APP: RoleInfo(
        viewer=(
            "Sieht Gruppen, Mitglieder und Aufträge und kann Namen im AD prüfen lassen "
            "(Vorschau, es wird nichts gesendet)."
        ),
        user="Aufträge senden, also Mitgliedschaften beantragen.",
        admin="Mandanten und Gruppen pflegen (Verwaltung → AD-Berechtigungen).",
    ),
    SYSTEMS_APP: RoleInfo(
        viewer="Sieht alle Server mit Betriebssystem, Software und Inventar.",
        user=(
            "Server anlegen, bearbeiten, umbenennen und löschen (samt ihren Firewall-Regeln), "
            "auch mehrere auf einmal bearbeiten; Inventarisierung starten und je "
            "Server einstellen; „extern erreichbar“ setzen; SSH-Hostschlüssel annehmen; Namen "
            "bereinigen."
        ),
        admin="Konto und Passwort der Inventarisierung.",
    ),
    SOFTWARE_APP: RoleInfo(
        viewer="Sieht Produkte, Dateien, verfügbare Updates und die Installationen.",
        user=(
            "Produkte bearbeiten und löschen, die Freigabe einlesen, die Zuordnung bestätigen, "
            "Parameter ändern und Updates installieren."
        ),
        admin="Produkt anlegen und den Ordner eines Produkts festlegen; Lesekonto und Stammordner.",
    ),
    MONITORING_APP: RoleInfo(
        viewer="Sieht Alarme, Wartung, Ziele der Benachrichtigung und den Zustand.",
        user=(
            "Alarme quittieren, Wartung planen, Stummschaltungen aufheben; Ziele anlegen, "
            "ändern, testen und löschen; Prüfungen je Server pflegen; abgleichen und neu laden."
        ),
    ),
    VULNERABILITIES_APP: RoleInfo(
        viewer="Sieht alle Seiten und den Export.",
        user="„Jetzt abrufen“: einen Abruf aus dem Security Center starten.",
        admin="Zugangsdaten zum Security Center.",
    ),
    SAP_APP: RoleInfo(
        viewer="Sieht alle Systeme, Datenbanken und Prüfungen.",
        user="Ein SAP-System bearbeiten oder entfernen.",
    ),
    TICKETS_APP: RoleInfo(
        viewer="Sieht die Auswahl, die Formularvorlagen und die angelegten Aufgaben.",
        user=(
            "Aufgaben in Azure DevOps anlegen; die Hierarchie neu laden; Formularvorlagen "
            "anlegen, bearbeiten und löschen."
        ),
        admin="Die Seite „Epics und Prüfung“: Epics {TERM.dative} zuordnen, Probeanlage.",
    ),
    ADCOMPARE_APP: RoleInfo(
        viewer=(
            "Kein Unterschied zwischen „Nur-Lesen“ und „Benutzer“: Die Anwendung liest nur, "
            "beide sehen und exportieren dasselbe."
        ),
    ),
    TICKETBOARD_APP: RoleInfo(
        viewer=(
            "Sieht Kennzahlen, Tickets, Projekte, Status, Verlauf und Durchlaufzeit und exportiert "
            "die Liste ohne Personen. Wer ein {TERM.one} leitet, ruft auch Personen ab."
        ),
        user=(
            "„Jetzt abrufen“; Personen abrufen (Reiter Personen, Filter nach Person) und die "
            "Liste mit Personen exportieren. „Alle Personen abfragen“ können Admins und wer "
            "ein {TERM.one} leitet."
        ),
    ),
    ADWATCH_APP: RoleInfo(
        viewer=(
            "Sieht die Gruppen, die Zahl der Mitglieder und der Änderungen und den Zustand der "
            "Prüfung, aber keine Namen."
        ),
        user=(
            "Sieht zusätzlich Namen: die Änderungen, die Mitglieder je Gruppe und den "
            "CSV-Export; dazu „Jetzt prüfen“."
        ),
    ),
    REPORTS_APP: RoleInfo(
        viewer=(
            "Kein Unterschied zwischen „Nur-Lesen“ und „Benutzer“: Beide sehen die Berichte "
            "und laden sie als PDF."
        ),
    ),
    AUTOMIC_APP: RoleInfo(
        viewer="Sieht Läufe, Fehler, Hänger, ausbleibende Jobs und die Abrufe.",
        user=("Freigegebene Objekte in Automic starten; „Jetzt abrufen“ und „Verbindung prüfen“."),
        admin="Anbindung (Adresse, Mandant, Token) und die Freigabeliste der startbaren Objekte.",
    ),
    LICENSES_APP: RoleInfo(
        viewer="Sieht Lizenzen und Zugänge mit Fristen, Servern und Abrufen; CSV-Export.",
        user="Lizenzen und Zugänge anlegen, ändern und löschen; „Jetzt abrufen“.",
        admin="Fristen, Auswahl der Dienstkonten im AD und das PAT der Azure-DevOps-Anbindung.",
    ),
    TASKS_APP: RoleInfo(
        viewer=(
            "Sieht die Aufgaben der eigenen {TERM.many}, Meine Aufgaben, das Board und das "
            "Archiv. An Aufgaben, für die er verantwortlich ist, ändert er den Status; dort "
            "und an Aufgaben, an denen er mitwirkt, hakt er Punkte der Checkliste ab, setzt "
            "den Fortschritt, kommentiert und löscht eigene Kommentare."
        ),
        user=(
            "Aufgaben anlegen, bearbeiten, zuweisen und löschen; Mitwirkende eintragen; Punkte "
            "der Checkliste hinzufügen, sortieren und löschen; an jeder Aufgabe Status und "
            "Fortschritt ändern und kommentieren."
        ),
    ),
    DOCS_APP: RoleInfo(
        viewer=(
            "Sieht die Ordner der eigenen {TERM.many}, liest Dokumente und ihren Verlauf und "
            "lädt Dateien herunter."
        ),
        user=(
            "Dokumente anlegen und bearbeiten; einen früheren Stand aus dem Verlauf "
            "wiederherstellen."
        ),
    ),
    GIT_APP: RoleInfo(
        viewer=(
            "Sieht die Repositories der eigenen {TERM.many}, liest Dateien und Verlauf, lädt "
            "herunter und klont mit einem eigenen Token; beobachtet Repositories."
        ),
        user=(
            "Repositories anlegen, Dateien hochladen und löschen, einen früheren Stand "
            "wiederherstellen; mit einem Token pushen, auch mit Überschreiben des Verlaufs."
        ),
    ),
    SAPPACKAGES_APP: RoleInfo(
        viewer="Sieht die Checklisten mit Status, Datum, Mandant und Verantwortlichen.",
        user=(
            "Punkte anlegen, bearbeiten und löschen, ihren Status setzen; alle Punkte einer "
            "Checkliste für ein System auf Offen setzen."
        ),
    ),
}
