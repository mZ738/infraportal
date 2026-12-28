# Sicherheit

## Unterstützte Versionen

Sicherheitskorrekturen gibt es nur für das jeweils neueste Release. Ältere Versionen werden nicht
nachgepflegt: Update, dann ist die Korrektur da.

## Eine Lücke melden

Bitte **nicht** als öffentliches Issue. Im Repository unter **Security → Report a vulnerability**
geht die Meldung vertraulich an den Maintainer (GitHub Private Vulnerability Reporting,
[Anleitung von GitHub](https://docs.github.com/de/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)).

In die Meldung gehören die betroffene Version, Schritte zum Nachstellen und die Wirkung. Keine
Passwörter, Tokens, echten Zertifikate oder Daten aus einer echten Umgebung hineinschreiben.

Das Projekt wird von einer Person in der Freizeit gepflegt; eine Antwortzeit ist nicht zugesagt.
Ist die Lücke bestätigt, erscheint die Korrektur als Release, und der Abschnitt „Sicherheit“ der
Release-Notizen nennt sie.

## Was automatisch geprüft wird

Statische Prüfung, Secrets, Abhängigkeiten, Image und ein Scan von außen laufen als Workflow
und vor jedem Release: [docs/entwicklung.md](docs/entwicklung.md#sicherheits-scans-seit-2026-12-28).

Wie das Portal abgesichert ist: [docs/sicherheit.md](docs/sicherheit.md).
