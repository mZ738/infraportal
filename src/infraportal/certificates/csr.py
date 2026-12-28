"""CSR-Vorlage (seit 3.68.0): Konfiguration für certreq (Windows) oder OpenSSL, nie ein Schlüssel.

Das Portal erzeugt nur die Datei, mit der der Zielserver selbst Schlüssel und Anforderung
erstellt. Der private Schlüssel entsteht dort und verlässt ihn nicht; das Portal sieht ihn nie.

Formate:
- certreq: INF nach https://learn.microsoft.com/windows-server/administration/windows-commands/certreq_1
  ([NewRequest], SAN als ``2.5.29.17 = "{text}"`` mit ``_continue_``, [RequestAttributes]).
- OpenSSL: Konfiguration für ``openssl req -new -config`` mit [req], Subject und Erweiterungen.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass

from .repository import CertificateRecord

KEY_CHOICES = {
    "rsa2048": "RSA 2048 Bit",
    "rsa3072": "RSA 3072 Bit",
    "rsa4096": "RSA 4096 Bit",
    "p256": "ECDSA P-256",
    "p384": "ECDSA P-384",
}
# BSI TR-02102-1: RSA ab 3000 Bit für Schlüssel, die über 2023 hinaus genutzt werden.
DEFAULT_KEY = "rsa3072"
USAGE_CHOICES = {
    "server": "TLS-Server",
    "client": "TLS-Client",
    "both": "TLS-Server und -Client",
}
DEFAULT_USAGE = "server"

MAX_SANS = 100
_SERVER_AUTH = "1.3.6.1.5.5.7.3.1"
_CLIENT_AUTH = "1.3.6.1.5.5.7.3.2"

_HOST = re.compile(
    r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
)
# Nur Zeichen, die in Subject von certreq und OpenSSL nichts bedeuten: kein Komma, Semikolon,
# Anführungszeichen, Gleichheitszeichen, Plus, Backslash oder Zeilenumbruch.
_NAME = re.compile(r"^[\w .&()/'-]*$")
_TEMPLATE = re.compile(r"^[A-Za-z0-9_-]*$")
_COUNTRY = re.compile(r"^([A-Z]{2})?$")

SUBJECT_FIELDS = (
    ("o", "O", "Organisation"),
    ("ou", "OU", "Organisationseinheit"),
    ("l", "L", "Ort"),
    ("st", "ST", "Bundesland"),
    ("c", "C", "Land"),
)


@dataclass(frozen=True)
class CsrRequest:
    common_name: str
    dns_names: tuple[str, ...]
    ip_addresses: tuple[str, ...]
    subject: tuple[tuple[str, str], ...]
    """Weitere Teile des Subject als (Kürzel, Wert), ohne CN, nur gefüllte."""
    key: str
    usage: str
    template: str = ""
    exportable: bool = False

    @property
    def is_ecdsa(self) -> bool:
        return self.key.startswith("p")

    @property
    def key_bits(self) -> int:
        return {"rsa2048": 2048, "rsa3072": 3072, "rsa4096": 4096, "p256": 256, "p384": 384}[
            self.key
        ]

    @property
    def hash_name(self) -> str:
        return "sha384" if self.key == "p384" else "sha256"

    @property
    def subject_line(self) -> str:
        return ", ".join(f"{k}={v}" for k, v in (("CN", self.common_name), *self.subject))

    @property
    def usage_oids(self) -> tuple[str, ...]:
        return {
            "server": (_SERVER_AUTH,),
            "client": (_CLIENT_AUTH,),
            "both": (_SERVER_AUTH, _CLIENT_AUTH),
        }[self.usage]

    @property
    def file_stem(self) -> str:
        return re.sub(r"[^a-z0-9.-]+", "_", self.common_name.lower().replace("*", "wildcard"))


def _hostname(value: str) -> str | None:
    name = value.strip().rstrip(".").lower()
    try:
        name = name.encode("idna").decode("ascii") if not name.isascii() else name
    except UnicodeError:
        return None
    return name if len(name) <= 253 and _HOST.fullmatch(name) else None


def parse(form: Mapping[str, str]) -> tuple[CsrRequest | None, list[str]]:
    """Formularwerte prüfen. Der CN steht immer auch im SAN (Browser lesen nur den SAN)."""
    errors: list[str] = []
    raw_cn = form.get("cn", "").strip()
    cn_ip = _ip(raw_cn)
    cn = cn_ip or _hostname(raw_cn)
    if not raw_cn:
        errors.append("Common Name: bitte einen DNS-Namen angeben.")
    elif cn is None:
        errors.append(f"Common Name: „{raw_cn[:80]}“ ist kein gültiger DNS-Name.")
    dns: list[str] = []
    ips: list[str] = []
    if cn:
        (ips if cn_ip else dns).append(cn)
    entries = [e for e in re.split(r"[\s,;]+", form.get("sans", "")) if e]
    if len(entries) > MAX_SANS:
        errors.append(f"Weitere Namen: höchstens {MAX_SANS}.")
        entries = []
    for entry in entries:
        ip = _ip(entry)
        name = None if ip else _hostname(entry)
        if ip:
            if ip not in ips:
                ips.append(ip)
        elif name:
            if name not in dns:
                dns.append(name)
        else:
            errors.append(f"Weitere Namen: „{entry[:80]}“ ist weder DNS-Name noch IP-Adresse.")
    subject: list[tuple[str, str]] = []
    for key, short, title in SUBJECT_FIELDS:
        value = " ".join(form.get(key, "").split())
        if key == "c":
            value = value.upper()
            if not _COUNTRY.fullmatch(value):
                errors.append("Land: zwei Buchstaben nach ISO 3166 (z. B. DE) oder leer.")
                continue
        elif len(value) > 64 or not _NAME.fullmatch(value):
            errors.append(
                f"{title}: höchstens 64 Zeichen, ohne Komma, Semikolon, Anführungszeichen, "
                "=, + und Backslash."
            )
            continue
        if value:
            subject.append((short, value))
    key = form.get("key", DEFAULT_KEY)
    if key not in KEY_CHOICES:
        errors.append("Schlüssel: bitte aus der Liste wählen.")
    usage = form.get("usage", DEFAULT_USAGE)
    if usage not in USAGE_CHOICES:
        errors.append("Verwendung: bitte aus der Liste wählen.")
    template = form.get("template", "").strip()
    if len(template) > 64 or not _TEMPLATE.fullmatch(template):
        errors.append(
            "Zertifikatvorlage: nur Buchstaben, Ziffern, - und _ (Name, nicht Anzeigename)."
        )
    if errors or cn is None:
        return None, errors
    return (
        CsrRequest(
            common_name=cn,
            dns_names=tuple(dns),
            ip_addresses=tuple(ips),
            subject=tuple(subject),
            key=key,
            usage=usage,
            template=template,
            exportable=form.get("exportable") == "1",
        ),
        [],
    )


def _ip(value: str) -> str | None:
    try:
        return str(ipaddress.ip_address(value.strip().strip("[]")))
    except ValueError:
        return None


def prefill(certificate: CertificateRecord) -> dict[str, str]:
    """Formularwerte aus einem vorhandenen Zertifikat, für die Erneuerung."""
    names = [entry.split(":", 1)[1] for entry in certificate.subject_alt_names if ":" in entry]
    kinds = [entry.split(":", 1)[0] for entry in certificate.subject_alt_names]
    usable = [name for name, kind in zip(names, kinds, strict=True) if kind in ("DNS", "IP")]
    cn = certificate.common_name or (usable[0] if usable else "")
    values = {"cn": cn, "sans": "\n".join(n for n in usable if n != cn)}
    parts = _subject_parts(certificate.subject)
    for key, short, _ in SUBJECT_FIELDS:
        if short in parts:
            values[key] = parts[short]
    description = certificate.key_description
    values["key"] = {
        "RSA 2048 Bit": "rsa2048",
        "RSA 3072 Bit": "rsa3072",
        "RSA 4096 Bit": "rsa4096",
        "ECDSA secp256r1": "p256",
        "ECDSA secp384r1": "p384",
    }.get(description, DEFAULT_KEY)
    eku = set(certificate.extended_key_usage)
    server, client = "TLS-Server" in eku, "TLS-Client" in eku
    values["usage"] = "both" if server and client else "client" if client else "server"
    return values


def _subject_parts(subject: str) -> dict[str, str]:
    """Einfache Teile aus RFC-4514-Text; Werte mit Sonderzeichen werden ausgelassen."""
    parts: dict[str, str] = {}
    for piece in re.split(r"(?<!\\),", subject):
        key, _, value = piece.partition("=")
        if "\\" not in value and _NAME.fullmatch(value) and len(value) <= 64:
            parts.setdefault(key.strip(), value)
    return parts


# --- Ausgabe ---------------------------------------------------------------------------------


def certreq_inf(request: CsrRequest) -> str:
    lines = [
        "; Erzeugt vom Infrastruktur-Portal (CSR-Vorlage). Enthält keinen Schlüssel:",
        "; certreq erzeugt ihn auf diesem Server im Zertifikatspeicher des Computers.",
        "[Version]",
        'Signature="$Windows NT$"',
        "",
        "[NewRequest]",
        f'Subject = "{request.subject_line}"',
    ]
    if request.is_ecdsa:
        lines += [
            f"KeyAlgorithm = ECDSA_P{request.key_bits}",
            f"KeyLength = {request.key_bits}",
            'ProviderName = "Microsoft Software Key Storage Provider"',
            "KeyUsage = 0x80",
        ]
    else:
        lines += [
            "KeyAlgorithm = RSA",
            f"KeyLength = {request.key_bits}",
            'ProviderName = "Microsoft RSA SChannel Cryptographic Provider"',
            "ProviderType = 12",
            "KeySpec = 1",
            "KeyUsage = 0xa0",
        ]
    lines += [
        f"Exportable = {'TRUE' if request.exportable else 'FALSE'}",
        "MachineKeySet = TRUE",
        "SMIME = FALSE",
        "UseExistingKeySet = FALSE",
        "RequestType = PKCS10",
        f"HashAlgorithm = {request.hash_name}",
        f'FriendlyName = "{request.common_name}"',
        "",
        "[EnhancedKeyUsageExtension]",
        *(f"OID = {oid}" for oid in request.usage_oids),
        "",
        "[Extensions]",
        '2.5.29.17 = "{text}"',
    ]
    entries = [f"DNS={name}" for name in request.dns_names]
    entries += [f"IPAddress={ip}" for ip in request.ip_addresses]
    lines += [f'_continue_ = "{entry}&"' for entry in entries]
    if request.template:
        lines += ["", "[RequestAttributes]", f"CertificateTemplate = {request.template}"]
    return "\r\n".join(lines) + "\r\n"


def openssl_cnf(request: CsrRequest) -> str:
    usages = {"server": "serverAuth", "client": "clientAuth", "both": "serverAuth, clientAuth"}
    key_usage = "digitalSignature" if request.is_ecdsa else "digitalSignature, keyEncipherment"
    lines = [
        "# Erzeugt vom Infrastruktur-Portal (CSR-Vorlage). Enthält keinen Schlüssel:",
        "# openssl erzeugt ihn auf diesem Server.",
        "[req]",
        "prompt = no",
        "utf8 = yes",
        "string_mask = utf8only",
        f"default_md = {request.hash_name}",
        "distinguished_name = dn",
        "req_extensions = req_ext",
        "",
        "[dn]",
        f"CN = {request.common_name}",
        *(f"{short} = {value}" for short, value in request.subject),
        "",
        "[req_ext]",
        "subjectAltName = @alt_names",
        f"keyUsage = critical, {key_usage}",
        f"extendedKeyUsage = {usages[request.usage]}",
        "",
        "[alt_names]",
        *(f"DNS.{n} = {name}" for n, name in enumerate(request.dns_names, start=1)),
        *(f"IP.{n} = {ip}" for n, ip in enumerate(request.ip_addresses, start=1)),
    ]
    return "\n".join(lines) + "\n"


def openssl_command(request: CsrRequest) -> str:
    stem = request.file_stem
    new_key = (
        f"-newkey ec -pkeyopt ec_paramgen_curve:P-{request.key_bits}"
        if request.is_ecdsa
        else f"-newkey rsa:{request.key_bits}"
    )
    return (
        f"openssl req -new {new_key} -nodes -keyout {stem}.key -out {stem}.csr -config {stem}.cnf"
    )


def certreq_commands(request: CsrRequest) -> tuple[str, str]:
    stem = request.file_stem
    return (f"certreq -new {stem}.inf {stem}.req", f"certreq -accept {stem}.cer")
