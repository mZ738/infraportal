"""HTTP(S)-Prüfung einmal vom Portal aus testen (seit 3.64.0).

Der Knopf „Testen“ auf der Serverseite ruft die Adresse genau so ab, wie der Blackbox Exporter
sie prüft: GET, höchstens 10 Sekunden, ohne Proxy, Weiterleitungen nur auf Wunsch, Texte
wörtlich. Das Ergebnis sagt, ob die Prüfung so alarmieren würde und warum.

Abgerufen wird nur, was die erlaubten Netze zulassen, auch bei jeder Weiterleitung; sonst wäre
der Knopf ein Umweg um die Sperre der Abfrage. Geprüft wird vom Portal aus: Der Blackbox
Exporter (Container) oder der Zulieferer eines Servers auf „extern“ kann ein anderes Ergebnis
sehen, etwa wegen Namensauflösung, Firewall oder vertrauenswürdigen Zertifizierungsstellen.
"""

from __future__ import annotations

import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit

from cryptography import x509

from .probes import STATUS_DEFAULT, HttpOptions, Resolver, host_allowed, status_matches

TIMEOUT_SECONDS = 10.0
MAX_BYTES = 1024 * 1024
SLOW_SECONDS = 2.0
"""Ab hier meldet ``HttpLangsam`` (nach 5 Minuten) eine Warnung."""
CERT_WARN_DAYS = 20
MAX_REDIRECTS = 10


class _BlockedError(Exception):
    """Weiterleitung auf eine Adresse außerhalb der erlaubten Netze."""


@dataclass(frozen=True)
class CertInfo:
    valid: bool | None
    """True gültig, False nicht vertrauenswürdig, None nicht lesbar."""
    reason: str = ""
    subject: str = ""
    issuer: str = ""
    not_after: datetime | None = None

    @property
    def days_left(self) -> int | None:
        if self.not_after is None:
            return None
        return int((self.not_after - datetime.now(UTC)).total_seconds() // 86400)


@dataclass
class TrialResult:
    target: str
    status: int | None = None
    seconds: float = 0.0
    final_url: str = ""
    location: str = ""
    """Ziel einer Weiterleitung, der nicht gefolgt wurde."""
    keyword_found: bool | None = None
    absent_found: bool | None = None
    cert: CertInfo | None = None
    error: str = ""
    reasons: list[str] = field(default_factory=list)
    """Warum die Prüfung alarmieren würde; leer heißt: würde nicht alarmieren."""
    notes: list[str] = field(default_factory=list)
    """Hinweise ohne Alarm der Prüfung selbst (langsam, Zertifikat läuft bald ab)."""

    @property
    def alarms(self) -> bool:
        return bool(self.reasons)


def _context(verify: bool) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def _certificate(host: str, port: int, timeout: float) -> CertInfo:
    """Zertifikat des Servers lesen und gegen die Zertifizierungsstellen des Portals prüfen."""
    reason = ""
    valid: bool | None = True
    der = b""
    try:
        with (
            socket.create_connection((host, port), timeout=timeout) as raw,
            _context(True).wrap_socket(raw, server_hostname=host) as tls,
        ):
            der = tls.getpeercert(binary_form=True) or b""
    except ssl.SSLCertVerificationError as exc:
        valid, reason = False, exc.verify_message or "nicht vertrauenswürdig"
    except (OSError, ssl.SSLError) as exc:
        return CertInfo(None, f"nicht lesbar ({type(exc).__name__})")
    if not der:
        try:
            with (
                socket.create_connection((host, port), timeout=timeout) as raw,
                _context(False).wrap_socket(raw, server_hostname=host) as tls,
            ):
                der = tls.getpeercert(binary_form=True) or b""
        except (OSError, ssl.SSLError) as exc:
            return CertInfo(valid, reason or f"nicht lesbar ({type(exc).__name__})")
    try:
        cert = x509.load_der_x509_certificate(der)
    except ValueError:
        return CertInfo(valid, reason or "nicht lesbar")
    return CertInfo(
        valid,
        reason,
        cert.subject.rfc4514_string(),
        cert.issuer.rfc4514_string(),
        cert.not_valid_after_utc,
    )


def run_test(
    target: str,
    keyword: str,
    options: HttpOptions,
    *,
    networks: Iterable[str],
    resolve: Resolver | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> TrialResult:
    """Die Adresse einmal abrufen und bewerten; wirft nie."""
    networks = tuple(networks)
    result = TrialResult(target)

    def allowed(name: str) -> bool:
        if resolve is None:
            return host_allowed(name, networks)
        return host_allowed(name, networks, resolve)

    parts = urlsplit(target)
    host = parts.hostname or ""
    if not allowed(host):
        result.error = (
            "Die Adresse lässt sich nicht auflösen oder liegt außerhalb der erlaubten Netze."
        )
        result.reasons.append("Adresse nicht erlaubt; die Prüfung würde gar nicht angelegt")
        return result

    class Redirects(urllib.request.HTTPRedirectHandler):
        max_redirections = MAX_REDIRECTS

        def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
            if not options.follow_redirects:
                result.location = newurl
                return None
            if not allowed(urlsplit(newurl).hostname or ""):
                raise _BlockedError(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_context(options.verify_tls)),
        Redirects(),
    )
    request = urllib.request.Request(target, method="GET")  # noqa: S310 - Schema geprüft
    body = b""
    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            result.status = response.status
            result.final_url = response.geturl()
            body = response.read(MAX_BYTES)
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            result.status = exc.code
            result.final_url = exc.geturl() or target
            if exc.fp is not None:
                body = exc.read(MAX_BYTES)
    except _BlockedError as exc:
        result.error = f"Weiterleitung auf {exc} liegt außerhalb der erlaubten Netze."
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            message = exc.reason.verify_message or "nicht vertrauenswürdig"
            result.error = f"Zertifikat ungültig: {message}"
        else:
            result.error = f"Keine Antwort ({type(exc.reason).__name__})"
    except (OSError, ValueError) as exc:
        result.error = f"Keine Antwort ({type(exc).__name__})"
    result.seconds = round(time.monotonic() - started, 3)

    if parts.scheme == "https":
        final = urlsplit(result.final_url or target)
        final_host = final.hostname or host
        result.cert = _certificate(final_host, final.port or 443, timeout)

    if result.error:
        result.reasons.append(result.error)
        return result
    status = result.status or 0
    if not status_matches(status, options.status_codes):
        expected = (options.status_codes or STATUS_DEFAULT).replace(",", ", ")
        result.reasons.append(f"Status {status}, erwartet {expected}")
    text = body.decode("utf-8", "replace")
    if keyword:
        result.keyword_found = keyword in text
        if not result.keyword_found:
            result.reasons.append(f"„{keyword}“ steht nicht in der Antwort")
    if options.absent:
        result.absent_found = options.absent in text
        if result.absent_found:
            result.reasons.append(f"„{options.absent}“ steht in der Antwort")
    if result.seconds > SLOW_SECONDS:
        result.notes.append(
            f"Antwort nach {result.seconds:.1f} s: Bleibt das 5 Minuten so, warnt HttpLangsam."
        )
    days = result.cert.days_left if result.cert else None
    if days is not None and days < CERT_WARN_DAYS:
        result.notes.append(
            f"Das Zertifikat läuft in {days} Tagen ab: HttpZertifikatLaeuftAb meldet sich"
            " (unter 20 Tagen Warnung, unter 3 Tagen kritisch)."
        )
    if result.cert and result.cert.valid is False and not options.verify_tls:
        result.notes.append(
            "Das Zertifikat ist nicht vertrauenswürdig; ohne Prüfung des Zertifikats"
            " zählt das nicht."
        )
    return result
