from __future__ import annotations

import pytest

from infraportal.firewall.validation import (
    Protocol,
    RuleInput,
    ServerInput,
    ServerRole,
    format_network,
    format_port_list,
    format_ports,
    parse_form_url,
    parse_ip_address,
    parse_network,
    parse_peer,
    parse_ports,
    parse_search_network,
    parse_vlan,
)
from infraportal.lists import normalize_list, split_list


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" 10.0.0.1 ", "10.0.0.1"),
        ("2001:DB8:0:0::1", "2001:db8::1"),
        ("::ffff:192.0.2.1", "::ffff:192.0.2.1"),
    ],
)
def test_parse_ip_address(raw: str, expected: str) -> None:
    assert parse_ip_address(raw) == expected


@pytest.mark.parametrize(
    "raw", ["", "  ", "10.0.0.256", "10.0.0", "web01", "10.0.0.0/24", "fe80::1%eth0", "1" * 65]
)
def test_parse_ip_address_rejects(raw: str) -> None:
    with pytest.raises(ValueError, match="IP-Adresse"):
        parse_ip_address(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.0.0.0/24", "10.0.0.0/24"),
        ("10.0.0.0/255.255.255.0", "10.0.0.0/24"),
        ("2001:DB8::/32", "2001:db8::/32"),
        ("0.0.0.0/0", "0.0.0.0/0"),
    ],
)
def test_parse_network(raw: str, expected: str) -> None:
    assert parse_network(raw) == expected


def test_parse_network_suggests_correct_network_for_host_bits() -> None:
    with pytest.raises(ValueError, match=r"gesetzte Hostbits, gemeint ist 10\.0\.0\.0/24\?"):
        parse_network("10.0.0.5/24")


@pytest.mark.parametrize("raw", ["10.0.0.0", "10.0.0.0/33", "abc/24", ""])
def test_parse_network_rejects(raw: str) -> None:
    with pytest.raises(ValueError, match="Netz"):
        parse_network(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.0.0.7", "10.0.0.7"),
        ("10.0.0.7/32", "10.0.0.7"),
        ("2001:db8::7/128", "2001:db8::7"),
        ("10.0.0.0/24", "10.0.0.0/24"),
    ],
)
def test_parse_peer(raw: str, expected: str) -> None:
    assert parse_peer(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("443", ((443, 443),)),
        (" 8000 - 8100 ", ((8000, 8100),)),
        ("1-65535", ((1, 65535),)),
        ("443, 22", ((22, 22), (443, 443))),
        ("22,443,8000-8100", ((22, 22), (443, 443), (8000, 8100))),
        ("22; 443", ((22, 22), (443, 443))),
        ("443, 443", ((443, 443),)),
        ("80, 81", ((80, 81),)),
        ("100-200, 150-300", ((100, 300),)),
        ("443,", ((443, 443),)),
    ],
)
def test_parse_ports(raw: str, expected: tuple[tuple[int, int], ...]) -> None:
    assert parse_ports(raw) == expected


def test_format_port_list() -> None:
    assert format_port_list(parse_ports("8000-8100, 443 ,22")) == "22, 443, 8000-8100"


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "erforderlich"),
        ("0", "zwischen 1 und 65535"),
        ("65536", "zwischen 1 und 65535"),
        ("100-90", "kleiner"),
        ("https", "Zahl"),
        (",", "erforderlich"),
        ("443,abc", "Zahl"),
        ("443,70000", "zwischen 1 und 65535"),
        (",".join(str(p * 2) for p in range(1, 60)), "höchstens 50"),
        ("+443", "Zahl"),
        ("123456", "Zahl"),
    ],
)
def test_parse_ports_rejects(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_ports(raw)


def test_format_ports() -> None:
    assert format_ports(443, 443) == "443"
    assert format_ports(8000, 8100) == "8000-8100"


def test_server_input_normalizes() -> None:
    server = ServerInput(
        name="  web   01 ",
        ip_address=" 10.0.10.5",
        network="10.0.10.0/255.255.255.0",
        description="Zeile 1\r\nZeile 2\n",
    ).validated()
    assert server == ServerInput(
        name="web 01",
        ip_address="10.0.10.5",
        network="10.0.10.0/24",
        description="Zeile 1\nZeile 2",
    )


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"name": " "}, "Server / System ist erforderlich"),
        ({"name": "x" * 254}, "höchstens 253"),
        ({"ip_address": "10.0.11.5"}, "liegt nicht im Netz"),
        ({"ip_address": "2001:db8::1"}, "dieselbe IP-Version"),
        ({"description": "x" * 20_001}, "Notizen: höchstens 20000"),
    ],
)
def test_server_input_rejects(fields: dict[str, str], message: str) -> None:
    raw = {"name": "web01", "ip_address": "10.0.10.5", "network": "10.0.10.0/24", **fields}
    with pytest.raises(ValueError, match=message):
        ServerInput(**raw).validated()


def test_rule_input_validated() -> None:
    rule = RuleInput(
        server_role="source", peer="10.0.20.9/32", protocol="udp", ports="53", description=" DNS "
    ).validated("10.0.10.5")
    assert rule.server_role is ServerRole.SOURCE
    assert rule.protocol is Protocol.UDP
    assert rule.peer == "10.0.20.9"
    assert rule.ports == "53"
    assert rule.port_first == 53
    assert rule.description == "DNS"


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"server_role": "both"}, "Quelle oder Ziel"),
        ({"server_role": ""}, "Quelle oder Ziel"),
        ({"protocol": "icmp"}, "TCP oder UDP"),
        ({"peer": "2001:db8::1"}, "andere IP-Version"),
        ({"peer": "10.0.10.5"}, "nicht die IP-Adresse des Servers"),
        ({"peer": "10.0.10.5/32"}, "nicht die IP-Adresse des Servers"),
        ({"peer": ""}, "Gegenstück ist erforderlich"),
        ({"ports": "99999"}, "Port"),
    ],
)
def test_rule_input_rejects(fields: dict[str, str], message: str) -> None:
    raw = {"server_role": "destination", "peer": "10.0.20.0/24", "protocol": "tcp", "ports": "443"}
    with pytest.raises(ValueError, match=message):
        RuleInput(**{**raw, **fields}).validated("10.0.10.5")


def test_rule_input_allows_network_containing_server() -> None:
    rule = RuleInput(peer="10.0.10.0/24", ports="22").validated("10.0.10.5")
    assert rule.peer == "10.0.10.0/24"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.0.20.7", "10.0.20.7/32"),
        (" 10.0.20.0/24 ", "10.0.20.0/24"),
        ("10.0.20.7/24", "10.0.20.0/24"),
        ("2001:db8::1", "2001:db8::1/128"),
    ],
)
def test_parse_search_network(raw: str, expected: str) -> None:
    network = parse_search_network(raw)
    assert network is not None
    assert str(network) == expected


@pytest.mark.parametrize("raw", ["", "web01", "10.0.20", "10", "10.0.20.0/33", "fe80::1%eth0"])
def test_parse_search_network_falls_back_to_text(raw: str) -> None:
    assert parse_search_network(raw) is None


def test_format_network() -> None:
    assert format_network(parse_search_network("10.0.20.7")) == "10.0.20.7"
    assert format_network(parse_search_network("10.0.20.0/24")) == "10.0.20.0/24"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", None), (" ", None), ("1", 1), (" 20 ", 20), ("0020", 20), ("4094", 4094)],
)
def test_parse_vlan(raw: str, expected: int | None) -> None:
    assert parse_vlan(raw) == expected


@pytest.mark.parametrize("raw", ["0", "4095", "10000", "-1", "+5", "VLAN 20", "2.5", "²"])
def test_parse_vlan_rejects(raw: str) -> None:
    with pytest.raises(ValueError, match="VLAN"):
        parse_vlan(raw)


def test_server_network_and_vlan_are_optional() -> None:
    server = ServerInput(name="web01", ip_address="10.0.10.5", network=" ", vlan="").validated()
    assert (server.network, server.vlan, server.vlan_id) == ("", "", None)


def test_server_vlan_is_normalized() -> None:
    server = ServerInput(name="web01", ip_address="10.0.10.5", vlan=" 020 ").validated()
    assert (server.vlan, server.vlan_id) == ("20", 20)
    with pytest.raises(ValueError, match="VLAN muss zwischen 1 und 4094"):
        ServerInput(name="web01", ip_address="10.0.10.5", vlan="4095").validated()


def test_server_network_still_checked_when_given() -> None:
    with pytest.raises(ValueError, match="liegt nicht im Netz"):
        ServerInput(name="web01", ip_address="10.0.10.5", network="10.0.11.0/24").validated()


# --- Listen (Produkte, Mandant), Ticket-Nr., Formular-Link --------------------------------


def test_normalize_list() -> None:
    assert normalize_list(" Jira ;confluence,\nJIRA , ,Bitbucket ", "Produkte") == (
        "Jira, confluence, Bitbucket"
    )
    assert normalize_list("", "Produkte") == ""
    assert split_list("Jira, confluence") == ("Jira", "confluence")
    assert split_list("") == ()


def test_normalize_list_limits() -> None:
    with pytest.raises(ValueError, match="höchstens 20 Einträge"):
        normalize_list(",".join(f"p{i}" for i in range(21)), "Produkte")
    with pytest.raises(ValueError, match="höchstens 100 Zeichen"):
        normalize_list("x" * 101, "Mandant")


@pytest.mark.parametrize(
    "raw",
    [
        "https://forms.example.test/antrag?id=42&x=1",
        "http://intranet.example.test/formular",
        "HTTPS://Forms.Example.Test/a#b",
    ],
)
def test_parse_form_url_accepts_http(raw: str) -> None:
    assert parse_form_url(f"  {raw} ") == raw


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("javascript:alert(1)", "http:// oder https://"),
        ("JaVaScRiPt:alert(1)", "http:// oder https://"),
        ("data:text/html,<script>", "http:// oder https://"),
        ("file:///etc/passwd", "http:// oder https://"),
        ("ftp://example.test/x", "http:// oder https://"),
        ("//example.test/x", "http:// oder https://"),
        ("https://", "http:// oder https://"),
        ("forms.example.test", "http:// oder https://"),
        ("https://exa mple.test", "Leer- oder Steuerzeichen"),
        ("https://example.test/\x00", "Leer- oder Steuerzeichen"),
        ("https://example.test/" + "a" * 2000, "höchstens 2000"),
    ],
)
def test_parse_form_url_rejects(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_form_url(raw)


def test_server_products_and_team() -> None:
    server = ServerInput(
        name="web01", ip_address="10.0.10.5", products="Jira; jira, Confluence", team=" Netz  werk "
    ).validated()
    assert (server.products, server.team) == ("Jira, Confluence", "Netz werk")


def test_rule_tenant_ticket_reference_and_form_url() -> None:
    rule = RuleInput(
        peer="10.0.20.0/24",
        ports="443",
        tenants="Partner A, partner a; Partner B",
        ticket_reference=" REF  4711 ",
        form_url="https://forms.example.test/4711",
    ).validated("10.0.10.5")
    assert rule.tenants == "Partner A, Partner B"
    assert rule.ticket_reference == "REF 4711"
    assert rule.form_url == "https://forms.example.test/4711"
    with pytest.raises(ValueError, match=r"Ticket-Nr\. darf höchstens 50"):
        RuleInput(peer="10.0.20.0/24", ports="443", ticket_reference="1" * 51).validated(
            "10.0.10.5"
        )


def test_list_error_messages_match_certinv_wording() -> None:
    """Gleiche Formulierung wie im Zertifikatsinventar (Titel: Meldung)."""
    with pytest.raises(
        ValueError, match=r"^Produkte: ein Eintrag darf höchstens 100 Zeichen lang sein$"
    ):
        normalize_list("x" * 101, "Produkte")
    with pytest.raises(ValueError, match=r"^Mandant: höchstens 20 Einträge$"):
        normalize_list(",".join(f"p{i}" for i in range(21)), "Mandant")


def test_rule_purpose_error_title() -> None:
    with pytest.raises(ValueError, match=r"^Zweck darf höchstens 200 Zeichen lang sein$"):
        RuleInput(peer="10.0.20.0/24", ports="443", description="x" * 201).validated("10.0.10.5")
