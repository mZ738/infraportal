"""CSR auf dem Windows-Server erzeugen und das ausgestellte Zertifikat dort annehmen (seit 3.68.0).

Beides läuft per WinRM mit einem Konto, das der Benutzer im Formular eingibt, wie „Dienst
starten“ in Server / Systeme (systems/control.py): Das Portal selbst hat auf den Servern nur
Leserechte. ``certreq -new`` erzeugt den Schlüssel im Speicher des Computers und gibt nur die
Anforderung (öffentlich) zurück; ``certreq -accept -machine`` verbindet später das ausgestellte
Zertifikat mit diesem Schlüssel. Der private Schlüssel verlässt den Server nie.

Daten gehen als Base64 zum Server und zurück, nie als Text im Skript: So kann kein Inhalt das
PowerShell-Literal beenden. Die INF ist UTF-16 (certreq liest sie sonst als ANSI, csr.py).
Arbeitsdateien liegen in einem eigenen Ordner unter %TEMP% und werden im ``finally`` gelöscht.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from ..integrations.net import resolve_host
from ..systems.config import InventorySettings
from ..systems.control import ControlError, ServerControl, winrm_run

CREATE_WAIT_SECONDS = 120
"""certreq erzeugt den Schlüssel; RSA 4096 braucht auf langsamen Servern einige Sekunden."""
ACCEPT_WAIT_SECONDS = 60
MAX_ERROR = 300
CHAIN_HINT = (
    " Windows vertraut der ausstellenden CA auf diesem Server nicht: Zwischen- und"
    " Stammzertifikat dort einspielen und erneut annehmen."
)

_PROLOGUE = (
    "$ErrorActionPreference = 'Stop'\n"
    "$dir = Join-Path $env:TEMP ('infraportal-csr-' + [guid]::NewGuid().ToString('N'))\n"
    "New-Item -ItemType Directory -Path $dir | Out-Null\n"
    "try {\n"
)
_EPILOGUE = (
    "} catch { 'ERROR ' + $_.Exception.GetBaseException().Message }\n"
    "finally { Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue }\n"
)
_FAILED = (
    "  if ($LASTEXITCODE -ne 0) {"
    " 'ERROR ' + $LASTEXITCODE + ' ' + (($out | ForEach-Object { [string]$_ }) -join ' ') }\n"
)


def create_script(inf: str) -> str:
    data = base64.b64encode(inf.encode("utf-16")).decode("ascii")
    return (
        _PROLOGUE + "  $inf = Join-Path $dir 'request.inf'\n"
        "  $req = Join-Path $dir 'request.req'\n"
        f"  [IO.File]::WriteAllBytes($inf, [Convert]::FromBase64String('{data}'))\n"
        "  $out = & certreq.exe -q -new $inf $req 2>&1\n"
        + _FAILED
        + "  else { 'CSR ' + [Convert]::ToBase64String([IO.File]::ReadAllBytes($req)) }\n"
        + _EPILOGUE
    )


def accept_script(der: bytes) -> str:
    data = base64.b64encode(der).decode("ascii")
    return (
        _PROLOGUE + "  $cer = Join-Path $dir 'issued.cer'\n"
        f"  [IO.File]::WriteAllBytes($cer, [Convert]::FromBase64String('{data}'))\n"
        "  $out = & certreq.exe -q -accept -machine $cer 2>&1\n" + _FAILED + "  else {\n"
        "    $c = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2"
        " -ArgumentList $cer\n"
        "    $s = Get-Item -LiteralPath ('Cert:\\LocalMachine\\My\\' + $c.Thumbprint)"
        " -ErrorAction SilentlyContinue\n"
        "    if ($s -and $s.HasPrivateKey) { 'OK ' + $c.Thumbprint }"
        " else { 'NOKEY ' + $c.Thumbprint }\n"
        "  }\n" + _EPILOGUE
    )


def _last(output: str, prefixes: tuple[str, ...]) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip().startswith(prefixes)]
    return lines[-1] if lines else ""


def _shown(text: str) -> str:
    return " ".join(text.split())[:MAX_ERROR]


def public_key_sha256(public_key: object) -> str:
    """SHA-256 des SubjectPublicKeyInfo: gleich in CSR und ausgestelltem Zertifikat."""
    der = public_key.public_bytes(  # type: ignore[attr-defined]
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(der).hexdigest()


@dataclass(frozen=True)
class CreatedRequest:
    csr_pem: str
    public_key_sha256: str
    subject: str


def read_csr(data: bytes) -> CreatedRequest:
    """Die Datei von certreq (PEM mit „NEW CERTIFICATE REQUEST“) oder DER."""
    text = data.decode("ascii", "replace")
    body = re.sub(r"-----[A-Z ]+-----|\s", "", text) if "-----BEGIN" in text else ""
    der = base64.b64decode(body) if body else data
    csr = x509.load_der_x509_csr(der)
    if not csr.is_signature_valid:
        raise ValueError("Die Signatur der Anforderung ist ungültig.")
    pem = csr.public_bytes(serialization.Encoding.PEM).decode("ascii")
    return CreatedRequest(pem, public_key_sha256(csr.public_key()), csr.subject.rfc4514_string())


class ServerCsr(ServerControl):
    """certreq auf einem Windows-Server, je Aufruf mit einem eingegebenen Konto."""

    def __init__(
        self,
        settings: InventorySettings,
        *,
        runner: Callable[[str, str, str, str, InventorySettings, int], str] = winrm_run,
        resolve: Callable[[str, int], list[str]] = resolve_host,
    ) -> None:
        super().__init__(settings, runner=runner, resolve=resolve)

    def create(self, host: str, inf: str, username: str, password: str) -> CreatedRequest:
        self._check(host)
        output = self.runner(
            host, username, password, create_script(inf), self._settings, CREATE_WAIT_SECONDS
        )
        last = _last(output, ("CSR ", "ERROR "))
        if last.startswith("CSR "):
            try:
                return read_csr(base64.b64decode(last[4:], validate=True))
            except ValueError as exc:
                raise ControlError(f"Die Anforderung vom Server ist nicht lesbar: {exc}") from None
        if last.startswith("ERROR "):
            raise ControlError(f"certreq meldet: {_shown(last[6:])}")
        raise ControlError("Der Server hat keine Anforderung geliefert.")

    def accept(self, host: str, der: bytes, username: str, password: str) -> str:
        """Gibt den Fingerabdruck (SHA-1, wie Windows ihn zeigt) des angenommenen Zertifikats."""
        self._check(host)
        output = self.runner(
            host, username, password, accept_script(der), self._settings, ACCEPT_WAIT_SECONDS
        )
        last = _last(output, ("OK ", "NOKEY ", "ERROR "))
        if last.startswith("OK "):
            return _shown(last[3:])
        if last.startswith("NOKEY "):
            raise ControlError(
                "Das Zertifikat liegt jetzt im Speicher des Computers, aber ohne privaten"
                " Schlüssel: Die Anforderung stammt nicht von diesem Server oder wurde dort"
                " gelöscht."
            )
        if last.startswith("ERROR "):
            message = _shown(last[6:])
            hint = CHAIN_HINT if "0x800b010a" in message.lower() else ""
            raise ControlError(f"certreq meldet: {message}{hint}")
        raise ControlError("Der Server hat die Annahme nicht bestätigt.")
