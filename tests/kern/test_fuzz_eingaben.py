"""Zufällige Eingaben an die Funktionen, die Text aus Formularen, Dateien und der API prüfen.

Erlaubt ist nur die eigene Ablehnung (``ValueError`` und Unterklassen). Alles andere
(``TypeError``, ``IndexError``, ``OverflowError``, ``RecursionError`` …) wäre auf der Seite ein
HTTP 500. Anlass: Eine Code-Prüfung fand mehrere solche Stellen bei Ziffern.

Braucht ``hypothesis`` (in ``.[dev]``); ohne das Paket wird die Datei übersprungen.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from datetime import UTC

import pytest

hypothesis = pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from infraportal import (  # noqa: E402
    autoupdate,
    changelog,
    config,
    dates,
    dnslookup,
    env,
    hostnames,
    lists,
    news,
    repository,
    runtime_settings,
    security,
    setup_code,
)
from infraportal.adcompare import people as adcompare_people  # noqa: E402
from infraportal.certificates import certparse, monitoring  # noqa: E402
from infraportal.certificates import repository as certificates  # noqa: E402
from infraportal.firewall import validation as firewall  # noqa: E402
from infraportal.integrations.azuredevops import config as azuredevops  # noqa: E402
from infraportal.integrations.winrm.powershell import PS_QUOTES, ps_literal  # noqa: E402
from infraportal.licenses import accounts as license_accounts  # noqa: E402
from infraportal.licenses import forms as license_forms  # noqa: E402
from infraportal.monitoring.alertfilter import AlertFilter  # noqa: E402
from infraportal.monitoring.web.alerts_bulk import parse_choice  # noqa: E402
from infraportal.reports.notes import clean_text  # noqa: E402
from infraportal.software import config as software_config  # noqa: E402
from infraportal.software import installer, versions  # noqa: E402
from infraportal.systems import connection_store  # noqa: E402
from infraportal.systems import report_parse as systems  # noqa: E402
from infraportal.tasks.models import TicketDigits  # noqa: E402
from infraportal.tickets import config as tickets_config  # noqa: E402
from infraportal.tickets import formtemplates  # noqa: E402
from infraportal.tickets.form import FormError  # noqa: E402

TEXT = st.one_of(
    st.text(max_size=80),
    st.text(alphabet="0123456789-,;:/. \t\n", max_size=60),
    st.text(alphabet="0123456789abcdef:./[]%", max_size=60),
    st.from_regex(r"[0-9]{1,40}", fullmatch=True),
    st.from_regex(r"[0-9]{1,6}(-[0-9]{1,6})?(,[0-9]{1,6}(-[0-9]{1,6})?){0,5}", fullmatch=True),
    st.from_regex(r"https?://[a-z0-9.:@/\[\]%?#-]{0,50}", fullmatch=True),
    # Ziffern, die Python als Ziffer liest, ASCII aber nicht: arabisch-indisch, hochgestellt.
    st.sampled_from([chr(0x661) + chr(0x662), chr(0xB2), chr(0x2460), "1e5", "0x10", "+5", " 5 "]),
)
JSON = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(), st.text(max_size=20)),
    lambda inner: st.one_of(
        st.lists(inner, max_size=4), st.dictionaries(st.text(max_size=12), inner, max_size=5)
    ),
    max_leaves=20,
)


def _ticket_template(name: str, value: str) -> object:
    """Formularvorlage der Tickets; ihre Ablehnung ist ``FormError`` mit dem Namen des Feldes."""
    values = {**dict.fromkeys(formtemplates.FIELDS, ""), "name": "N", "title": "T", name: value}
    try:
        return formtemplates.read_template(values, [value] if name == "tenants" else [], ["M"])
    except FormError as exc:
        raise ValueError(str(exc)) from exc


TEXT_TARGETS: dict[str, Callable[[str], object]] = {
    "firewall.parse_form_url": firewall.parse_form_url,
    "firewall.parse_ip_address": firewall.parse_ip_address,
    "firewall.parse_network": firewall.parse_network,
    "firewall.parse_peer": firewall.parse_peer,
    "firewall.parse_search_network": firewall.parse_search_network,
    "firewall.parse_ports": firewall.parse_ports,
    "connections.parse_details": lambda text: connection_store.parse_details("tcp", text, text),
    "firewall.parse_vlan": firewall.parse_vlan,
    "firewall.normalize_single_line": lambda v: firewall.normalize_single_line(v, "Feld"),
    "firewall.normalize_multiline": lambda v: firewall.normalize_multiline(v, "Feld"),
    "alertfilter.from_query": AlertFilter.from_query,
    "alerts_bulk.parse_choice": parse_choice,
    "monitoring.normalize_host": monitoring.normalize_host,
    "monitoring.parse_port": monitoring.parse_port,
    "certificates.normalize_single_line": lambda v: certificates.normalize_single_line(v, "Feld"),
    "certificates.normalize_notes": certificates.normalize_notes,
    "hostnames.normalize": hostnames.normalize,
    "hostnames.is_ip_address": hostnames.is_ip_address,
    "hostnames.is_fqdn": hostnames.is_fqdn,
    "lists.split_list": lists.split_list,
    "reports.notes.clean_text": clean_text,
    "repository.validate_username": repository.validate_username,
    "security.validate_password": security.validate_password,
    "setup_code.normalize_code": setup_code.normalize_code,
    "software.normalize_folder": software_config.normalize_folder,
    "software.normalize_guid": installer.normalize_guid,
    "software.versions.parse": versions.parse,
    "azuredevops.parse_work_item_id": azuredevops.parse_work_item_id,
    "azuredevops._parse_fixed_fields": azuredevops._parse_fixed_fields,
    "tickets._story_tasks": tickets_config._story_tasks,
    **{
        f"tickets.read_template[{name}]": lambda v, name=name: _ticket_template(name, v)
        for name in (*formtemplates.FIELDS, "tenants")
    },
    "tasks.TicketDigits.number": TicketDigits(1, 9).number,
    "autoupdate.parse_status": autoupdate.parse_status,
    "autoupdate.parse_days": autoupdate.parse_days,
    "dates.parse_moment": lambda v: dates.parse_moment(v, UTC),
    "env.parse_base_url": env.parse_base_url,
    "dnslookup.parse_suffixes": dnslookup.parse_suffixes,
    "config.parse_app_order": config.parse_app_order,
    "adcompare.parse_people": adcompare_people.parse_people,
    "changelog.parse": changelog.parse,
    "licenses.parse_account": license_accounts.parse_account,
    "changelog.render_text": changelog.render_text,
    "news.clean_title": news.clean_title,
    "news.clean_body": news.clean_body,
    "news.clean_post[topic]": lambda v: news.clean_post(v, "Titel", "Text", ()),
    # Seit 3.43.0: Formular eines Lizenzpools (Schwelle, angekreuzte Lizenz) und Pool der Lizenz.
    "licenses.parse_pool[percent]": lambda v: license_forms.parse_pool(
        {"name": "P", "team": "T", "usage_warn_percent": v}, [], {1}
    ),
    "licenses.parse_pool[member]": lambda v: license_forms.parse_pool(
        {"name": "P", "team": "T"}, [v], {1}
    ),
    "licenses.parse_license[pool]": lambda v: license_forms.parse_license(
        {"product": "P", "kind": "other", "team": "T", "pool": v},
        (60, 14),
        lambda raw, errors: (),
        {1},
    ),
    **{
        f"runtime_settings.normalize_value[{kind}]": (
            lambda v, kind=kind: runtime_settings.normalize_value(v, kind)
        )
        for kind in sorted({definition.kind for definition in runtime_settings.DEFINITIONS})
    },
}

FAST = settings(
    max_examples=150,
    deadline=None,
    database=None,
    suppress_health_check=list(HealthCheck),
)


@pytest.mark.parametrize("name", sorted(TEXT_TARGETS))
def test_text_is_accepted_or_rejected_with_a_value_error(name: str) -> None:
    target = TEXT_TARGETS[name]

    @FAST
    @given(TEXT)
    def run(value: str) -> None:
        with contextlib.suppress(ValueError):
            target(value)

    run()


@FAST
@given(st.binary(max_size=400))
def test_certificate_file_is_parsed_or_rejected(data: bytes) -> None:
    with contextlib.suppress(ValueError):
        certparse.parse_certificate_file(data)


@FAST
@given(JSON)
def test_system_report_is_parsed_or_rejected(payload: object) -> None:
    with contextlib.suppress(ValueError):
        systems.parse_report(payload)


STATUS_KEYS = (
    "checked_at",
    "directory",
    "directory_problem",
    "installed",
    "package",
    "running",
    "last",
)
STATUS_PARTS = st.dictionaries(
    st.sampled_from(["version", "file", "sha256", "state", "id", "result", "started_at", "to"]),
    st.one_of(
        JSON,
        st.sampled_from(["6.1.0", "a" * 64, "bereit", "ok", "2026-12-29T19:00:00Z", "9999-12-31Z"]),
        st.datetimes().map(lambda value: value.isoformat() + "-14:00"),
    ),
)


@FAST
@given(st.dictionaries(st.sampled_from(STATUS_KEYS), st.one_of(JSON, STATUS_PARTS, TEXT)))
def test_status_of_the_update_task_is_parsed_or_rejected(payload: dict[str, object]) -> None:
    data = {"format": 1, "checked_at": "2026-12-29T19:00:00Z"} | payload
    with contextlib.suppress(ValueError):
        autoupdate.parse_status(json.dumps(data))


@FAST
@given(
    st.text(alphabet=st.sampled_from([*PS_QUOTES, "a", " ", ";", "$", "`", '"', "\n"]), max_size=40)
)
def test_powershell_literal_never_ends_early(text: str) -> None:
    """Im Inneren von ``ps_literal`` steht jedes Anführungszeichen doppelt: Das Literal endet am
    Ende."""
    inner = ps_literal(text)[1:-1]
    index = 0
    while index < len(inner):
        if inner[index] in PS_QUOTES:
            assert index + 1 < len(inner), inner
            assert inner[index + 1] == inner[index], inner
            index += 2
        else:
            index += 1
