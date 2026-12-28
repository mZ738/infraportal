"""HTTP-Aufrufe ohne Weiterleitung (seit 3.71.0).

``urllib`` folgt einer Weiterleitung von sich aus und reicht dabei alle Kopfzeilen außer
``Content-*`` an die neue Adresse weiter, auch ``Authorization`` und eigene Schlüssel-Kopfzeilen.
Aus einem POST wird bei 301, 302 und 303 ein GET ohne Inhalt. Beides will kein Aufruf des Portals:
Zugangsdaten gehen nur an die hinterlegte Adresse, und eine Gegenstelle, die weiterleitet, ist
falsch eingetragen.

Ohne Weiterleitung endet eine Antwort 3xx wie jeder andere Fehlerstatus als
``urllib.error.HTTPError``; der Aufrufer meldet den Status, nie die Zieladresse.
"""

from __future__ import annotations

import http.client
import ssl
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keine Weiterleitung: Zugangsdaten dürfen nicht an eine andere Adresse gehen."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def open_without_redirect(
    request: urllib.request.Request | str,
    *,
    timeout: float,
    context: ssl.SSLContext | None = None,
) -> http.client.HTTPResponse:
    """Wie ``urllib.request.urlopen`` (Proxy aus der Umgebung, ``context`` für TLS), aber ohne
    Weiterleitung."""
    handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)
