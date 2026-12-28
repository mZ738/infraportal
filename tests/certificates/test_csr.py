"""Seit 3.68.0: CSR-Vorlage für certreq und OpenSSL (nie ein Schlüssel im Portal)."""

from __future__ import annotations

from infraportal.certificates.csr import (
    DEFAULT_KEY,
    MAX_SANS,
    certreq_commands,
    certreq_inf,
    openssl_cnf,
    openssl_command,
    parse,
)

from .conftest import PrefixedClient, make_bundle, upload

FULL = {
    "cn": "App.Firma.Example.",
    "sans": "www.firma.example, 10.0.0.5\n*.app.firma.example www.firma.example",
    "o": "Firma GmbH",
    "ou": "IT-Betrieb",
    "l": "München",
    "c": "de",
    "key": "p384",
    "usage": "both",
    "template": "WebServer",
    "exportable": "1",
}


def test_parse_normalizes_and_keeps_cn_in_san() -> None:
    request, errors = parse(FULL)
    assert errors == []
    assert request is not None
    assert request.common_name == "app.firma.example"
    assert request.dns_names == ("app.firma.example", "www.firma.example", "*.app.firma.example")
    assert request.ip_addresses == ("10.0.0.5",)
    assert request.subject == (
        ("O", "Firma GmbH"),
        ("OU", "IT-Betrieb"),
        ("L", "München"),
        ("C", "DE"),
    )
    assert (
        request.subject_line == "CN=app.firma.example, O=Firma GmbH, OU=IT-Betrieb, L=München, C=DE"
    )
    assert request.hash_name == "sha384"
    assert request.file_stem == "app.firma.example"


def test_parse_ip_as_cn_and_defaults() -> None:
    request, errors = parse({"cn": "10.1.2.3"})
    assert errors == []
    assert request is not None
    assert request.ip_addresses == ("10.1.2.3",)
    assert request.dns_names == ()
    assert request.key == DEFAULT_KEY == "rsa3072"
    assert request.usage == "server"


def test_parse_rejects_bad_input() -> None:
    cases = {
        "cn": ("", "Common Name"),
        "o": ('Firma, "GmbH"', "Organisation"),
        "c": ("DEU", "Land"),
        "sans": ("gut.example schlecht_name..x", "weder DNS-Name"),
        "key": ("rsa1024", "Schlüssel"),
        "usage": ("alles", "Verwendung"),
        "template": ("Web Server", "Zertifikatvorlage"),
    }
    for field, (value, message) in cases.items():
        form = {"cn": "app.firma.example", field: value}
        request, errors = parse(form)
        assert request is None, field
        assert any(message in error for error in errors), (field, errors)
    many = " ".join(f"h{n}.firma.example" for n in range(MAX_SANS + 1))
    assert parse({"cn": "app.firma.example", "sans": many})[0] is None


def test_certreq_inf() -> None:
    request, _ = parse(FULL)
    assert request is not None
    inf = certreq_inf(request)
    assert "\r\n" in inf
    assert 'Subject = "CN=app.firma.example, O=Firma GmbH, OU=IT-Betrieb, L=München, C=DE"' in inf
    assert "KeyAlgorithm = ECDSA_P384" in inf
    assert "KeyLength = 384" in inf
    assert 'ProviderName = "Microsoft Software Key Storage Provider"' in inf
    assert "Exportable = TRUE" in inf
    assert "MachineKeySet = TRUE" in inf
    assert "HashAlgorithm = sha384" in inf
    assert "OID = 1.3.6.1.5.5.7.3.1" in inf
    assert "OID = 1.3.6.1.5.5.7.3.2" in inf
    assert '2.5.29.17 = "{text}"' in inf
    assert '_continue_ = "DNS=*.app.firma.example&"' in inf
    assert '_continue_ = "IPAddress=10.0.0.5&"' in inf
    assert "CertificateTemplate = WebServer" in inf
    rsa, _ = parse({"cn": "app.firma.example"})
    assert rsa is not None
    rsa_inf = certreq_inf(rsa)
    assert "KeyAlgorithm = RSA" in rsa_inf
    assert "KeyLength = 3072" in rsa_inf
    assert "Exportable = FALSE" in rsa_inf
    assert "RequestAttributes" not in rsa_inf
    assert certreq_commands(rsa) == (
        "certreq -new app.firma.example.inf app.firma.example.req",
        "certreq -accept app.firma.example.cer",
    )


def test_openssl_cnf_and_command() -> None:
    request, _ = parse(FULL)
    assert request is not None
    cnf = openssl_cnf(request)
    assert "utf8 = yes" in cnf
    assert "default_md = sha384" in cnf
    assert "L = München" in cnf
    assert "DNS.3 = *.app.firma.example" in cnf
    assert "IP.1 = 10.0.0.5" in cnf
    assert "extendedKeyUsage = serverAuth, clientAuth" in cnf
    assert "keyUsage = critical, digitalSignature\n" in cnf
    assert openssl_command(request).startswith(
        "openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes"
    )
    rsa, _ = parse({"cn": "app.firma.example", "key": "rsa4096"})
    assert rsa is not None
    assert "-newkey rsa:4096" in openssl_command(rsa)
    assert "keyEncipherment" in openssl_cnf(rsa)


def test_pages_and_downloads(logged_in: PrefixedClient) -> None:
    form = logged_in.get("/csr")
    assert form.status_code == 200
    assert "Das Portal erzeugt und sieht keinen privaten Schlüssel" in form.text
    assert 'href="/certmanager/csr"' in logged_in.get("/").text
    preview = logged_in.get("/csr", params=FULL)
    assert preview.status_code == 200
    assert "certreq -new app.firma.example.inf app.firma.example.req" in preview.text
    assert "CertificateTemplate = WebServer" in preview.text
    assert "DNS.3 = *.app.firma.example" in preview.text
    inf = logged_in.get("/csr/certreq.inf", params=FULL)
    assert inf.status_code == 200
    assert inf.content.startswith(b"\xff\xfe")
    assert "L=München" in inf.content.decode("utf-16")
    assert 'filename="app.firma.example.inf"' in inf.headers["content-disposition"]
    cnf = logged_in.get("/csr/openssl.cnf", params=FULL)
    assert "L = München" in cnf.content.decode("utf-8")
    assert logged_in.get("/csr/anderes.txt", params=FULL).status_code == 404
    bad = logged_in.get("/csr", params={"cn": "nicht gültig"})
    assert bad.status_code == 400
    assert "ist kein gültiger DNS-Name" in bad.text
    assert logged_in.get("/csr/certreq.inf", params={"cn": "x y"}).status_code == 400


def test_prefill_from_certificate(logged_in: PrefixedClient) -> None:
    saved = upload(logged_in, make_bundle("erneuern.firma.example", serial=0x51).leaf_pem)
    number = int(saved.headers["location"].split("/certificates/", 1)[1].split("?", 1)[0])
    detail = logged_in.get(f"/certificates/{number}").text
    assert f'href="/certmanager/csr?von={number}"' in detail
    page = logged_in.get(f"/csr?von={number}")
    assert page.status_code == 200
    assert 'value="erneuern.firma.example"' in page.text
    assert "Vorbelegt aus" in page.text
    assert "certreq -new" not in page.text
    assert logged_in.get("/csr?von=999999").status_code == 404
