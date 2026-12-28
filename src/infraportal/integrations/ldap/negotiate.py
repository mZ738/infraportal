"""Anmeldung am AD per SASL GSS-SPNEGO (Negotiate) über LDAPS, mit Channel Binding.

Negotiate wählt Kerberos und weicht sonst auf NTLM aus. Anders als der Simple Bind funktioniert das
auch in Domänen, die dem Konto nur über eine Vertrauensstellung trauen: Dort lehnt
der Domänencontroller einen Simple Bind ab (``data 52e``). Verlangt er außerdem Channel Binding
(LDAP Channel Binding, Fehler ``data 80090346``), muss der Client den Hash des TLS-Zertifikats
mitschicken (RFC 5929, ``tls-server-end-point``). ``ldap3`` kann beides nicht, die Tokens kommen
deshalb von ``pyspnego``: unter Windows über SSPI, sonst über dessen eigenes NTLM.

Signieren und Verschlüsseln auf LDAP-Ebene werden nicht angefordert, TLS schützt die Verbindung
bereits; Active Directory lehnt beides über LDAPS ab.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import spnego
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from spnego.channel_bindings import GssChannelBindings

RESULT_SUCCESS = 0
RESULT_SASL_BIND_IN_PROGRESS = 14
MAX_ROUNDS = 10
MECHANISM = "GSS-SPNEGO"

ClientFactory = Callable[..., Any]


class NegotiateError(Exception):
    """Die Anmeldung wurde abgelehnt; die Meldung enthält nie Benutzer oder Passwort."""


def tls_channel_bindings(certificate_der: bytes) -> GssChannelBindings:
    """Channel Binding nach RFC 5929: Hash des Serverzertifikats, MD5 und SHA-1 werden SHA-256."""
    algorithm = x509.load_der_x509_certificate(certificate_der).signature_hash_algorithm
    if algorithm is None or algorithm.name in ("md5", "sha1"):
        algorithm = hashes.SHA256()
    digest = hashes.Hash(algorithm)
    digest.update(certificate_der)
    return GssChannelBindings(application_data=b"tls-server-end-point:" + digest.finalize())


def _server_hostname(conn: Any) -> str:
    """Name des Domänencontrollers aus dem RootDSE; Kerberos braucht ihn für ``ldap/<name>``."""
    conn.search("", "(objectClass=*)", "BASE", attributes=["dnsHostName"])
    for entry in conn.response or []:
        name = (entry.get("attributes") or {}).get("dnsHostName")
        if isinstance(name, list):
            name = name[0] if name else None
        if name:
            return str(name)
    return str(conn.server.host)


# Seit 3.45.0: Samba als DC lehnt Negotiate von pyspnego mit "data 57" ab (NTLM
# ohne Signatur, Sitzungsschlüssel von 1 Byte). Der Ausweg steht dann gleich in der Meldung.
SAMBA_HINT = (
    "; gegen Samba als Domänencontroller: Anmeldeverfahren „Simple Bind“ (über LDAPS) wählen"
)


def _rejection(result: dict[str, Any]) -> str:
    code = re.search(r"data ([0-9a-f]+)", str(result.get("message") or ""))
    text = f"{result.get('description') or result.get('result')}" + (
        f", data {code.group(1)}" if code else ""
    )
    return text + (SAMBA_HINT if code and code.group(1) == "57" else "")


def negotiate_bind(
    conn: Any,
    user: str,
    password: str,
    *,
    client: ClientFactory = spnego.client,
) -> str:
    """Öffnet ``conn`` (LDAPS), meldet per Negotiate an und gibt das Verfahren zurück.

    ``conn`` ist eine ``ldap3.Connection`` ohne eigene Anmeldedaten. Danach ist sie angemeldet
    wie nach ``bind()``.
    """
    # Hier, nicht oben: ldap3 meldet beim Import Warnungen, die directory.py abfängt.
    from ldap3.core.exceptions import LDAPOperationResult
    from ldap3.protocol.sasl.sasl import send_sasl_negotiation

    conn.open()
    certificate = conn.socket.getpeercert(binary_form=True)
    if not certificate:
        raise NegotiateError("keine TLS-Verbindung")
    context = client(
        user,
        password,
        hostname=_server_hostname(conn),
        service="ldap",
        channel_bindings=tls_channel_bindings(certificate),
        context_req=spnego.ContextReq.mutual_auth | spnego.ContextReq.no_integrity,
    )
    conn.sasl_mechanism = MECHANISM
    token = context.step()
    for _ in range(MAX_ROUNDS):
        try:
            result = send_sasl_negotiation(conn, None, token)
        except LDAPOperationResult as exc:
            # Mit raise_exceptions=True wirft ldap3 die Ablehnung selbst (z. B.
            # LDAPInvalidCredentialsResult bei falschem Passwort). Bis 1.27.0 landete das als
            # „AD nicht erreichbar“; es ist eine Ablehnung mit data-Code (Fund 2026-11-12).
            raise NegotiateError(
                _rejection(
                    {"result": exc.result, "description": exc.description, "message": exc.message}
                )
            ) from None
        server_token = result.get("saslCreds") or None
        if result["result"] == RESULT_SUCCESS:
            if server_token and not context.complete:
                context.step(server_token)
            conn.bound = True
            return str(context.negotiated_protocol)
        if result["result"] != RESULT_SASL_BIND_IN_PROGRESS or not server_token:
            raise NegotiateError(_rejection(result))
        token = context.step(server_token)
    raise NegotiateError("Anmeldung nach zu vielen Runden abgebrochen")
