"""Versand der Wochenübersicht (seit 3.44.0): E-Mail, Teams-Workflow, Webhook.

Einzelne Alarme verschickt weiter nur der Alertmanager. Die Wochenübersicht ist eine
Zusammenfassung über Zeit, die er nicht kennt; deshalb verschickt sie das Portal selbst.

Adressen und Tokens sind Secrets: Keine Meldung hier nennt sie, auch nicht die rohe Fehlermeldung
eines Aufrufs (die kann Adresse oder Header wiederholen). Gemeldet werden Art und Status.
"""

from __future__ import annotations

import http.client
import json
import smtplib
import ssl
import urllib.error
import urllib.request
from collections.abc import Sequence
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from ..certificates.config import SmtpConfig
from ..integrations.http import open_without_redirect

TIMEOUT_SECONDS = 15.0
MAX_ANSWER = 64 * 1024


class DeliveryError(Exception):
    """Versand gescheitert; die Meldung ist ohne Secrets und darf ins Protokoll."""


def recipients(address: str) -> list[str]:
    return [part.strip() for part in address.split(",") if part.strip()]


def send_email(
    smtp: SmtpConfig | None,
    to: list[str],
    subject: str,
    text: str,
    html: str,
    attachments: Sequence[tuple[str, bytes]] = (),
) -> None:
    """``attachments``: (Dateiname, Inhalt) je PDF-Datei (seit 3.68.0, Berichts-Abo)."""
    if smtp is None:
        raise DeliveryError("kein Mailserver eingerichtet")
    if not to:
        raise DeliveryError("keine Empfänger")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = smtp.sender
    message["To"] = ", ".join(to)
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid()
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    for filename, data in attachments:
        message.add_attachment(data, maintype="application", subtype="pdf", filename=filename)
    context = ssl.create_default_context()
    try:
        if smtp.security == "tls":
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                smtp.host, smtp.port, timeout=smtp.timeout_seconds, context=context
            )
        else:
            server = smtplib.SMTP(smtp.host, smtp.port, timeout=smtp.timeout_seconds)
        with server:
            if smtp.security == "starttls":
                server.starttls(context=context)
            if smtp.username:
                server.login(smtp.username, smtp.password or "")
            server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        raise DeliveryError("Mailserver: Anmeldung abgelehnt") from None
    except smtplib.SMTPRecipientsRefused:
        raise DeliveryError("Mailserver: Empfänger abgelehnt") from None
    except smtplib.SMTPResponseException as exc:
        raise DeliveryError(f"Mailserver antwortet mit {exc.smtp_code}") from None
    except (smtplib.SMTPException, OSError) as exc:
        raise DeliveryError(f"Mailserver nicht erreichbar ({type(exc).__name__})") from None


def post_json(url: str, payload: object, token: str = "") -> None:
    """Sendet JSON per POST; Erfolg ist jeder Status 2xx."""
    if not url:
        raise DeliveryError("keine Adresse hinterlegt")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(  # noqa: S310 - Adresse geprüft (http/https) beim Speichern
        url,
        method="POST",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
    )
    try:
        # Ohne Weiterleitung: Das Token ginge sonst an die neue Adresse mit (bis 3.70.2).
        with open_without_redirect(request, timeout=TIMEOUT_SECONDS) as response:
            response.read(MAX_ANSWER)
            status = response.status
    except urllib.error.HTTPError as exc:
        with exc:
            raise DeliveryError(f"Gegenstelle antwortet mit HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        raise DeliveryError(f"Gegenstelle nicht erreichbar ({type(exc).__name__})") from None
    if not 200 <= status < 300:
        raise DeliveryError(f"Gegenstelle antwortet mit HTTP {status}")
