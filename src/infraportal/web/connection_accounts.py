"""Konten der Anbindungen für den AD-Gruppen-Wächter (aus web/apps.py ausgelagert)."""

from __future__ import annotations

from ..config import Settings


def home_domains(settings: Settings) -> tuple[str, ...]:
    """Die Domäne des AD-Zugangs, wenn sein Konto sie nennt (``name@domäne``)."""
    user = settings.ad.bind_user or ""
    return (user.rsplit("@", 1)[1].lower(),) if "@" in user else ()


def connection_accounts(settings: Settings) -> tuple[tuple[str, str], ...]:
    """(Anbindung, Kontoname) der Anbindungen, die ein AD-Konto nutzen können. Nur Namen, nie
    Passwörter; ob es das Konto im AD gibt, klärt erst der Abruf."""
    smtp = settings.certificates.smtp
    found = [
        ("AD-Zugang", settings.ad.bind_user or ""),
        ("Windows-Server", settings.inventory.username),
        ("Software-Freigaben", settings.software.username),
        ("Mailserver", (smtp.username or "") if smtp is not None else ""),
    ]
    return tuple((label, name.strip()) for label, name in found if name and name.strip())
