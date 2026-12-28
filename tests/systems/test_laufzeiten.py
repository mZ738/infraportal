"""Seit 3.72.0: Laufzeiten im Inventar (PHP, Java, .NET).

Die Abfrage liest nur Metadaten (Registry, Konfiguration, Versionsressource, Dateien) und
meldet sie im freiwilligen Feld ``runtimes``. PHP unter Linux fasst das Portal aus den Paketen
zusammen. Das Support-Ende steht fest im Code (``runtime_support.py``); die Herkunft bestimmt,
welches Ende gilt.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.monitoring import metrics, rules
from infraportal.notifications.preview import DESCRIPTIONS
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.systems import linux, runtime_support, runtime_view
from infraportal.systems.checks import SUPPORT_ENDED, SUPPORT_ENDING, SUPPORT_OK, support_end
from infraportal.systems.config import load_check_settings
from infraportal.systems.models import Software
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.systems.runtime_support import SUPPORT_UNKNOWN, support_of
from infraportal.systems.runtimes import (
    PRODUCT_DOTNET,
    PRODUCT_DOTNET_FRAMEWORK,
    PRODUCT_JAVA,
    PRODUCT_PHP,
    Runtime,
    cycle_of,
    framework_version,
    package_origin,
    php_from_packages,
    resolve,
)
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login, undo_ticket_reference
from ..monitoring.test_monitoring import bundle
from .conftest import AUTH, OTHER, READ_TOKEN, REPORT, TOKEN, report

ROOT = Path(__file__).resolve().parents[2]
PAGE = "/systems/systems/1"
OVERVIEW = "/systems/runtimes"
CLEAR = "/systems/systems/1/runtimes/clear"
TODAY = date(2026, 12, 19)
DEBIAN = "Debian GNU/Linux 12 (bookworm)"
RHEL = "Red Hat Enterprise Linux 9.5 (Plow)"
DEBIAN_MAINTAINER = "Debian PHP Maintainers <team+pkg-php@tracker.debian.org>"

# Wie abfrage.ps1 meldet: flache Objekte, alle Werte als Text.
PHP_IIS = {
    "product": "php",
    "version": "8.1.30",
    "vendor": "The PHP Group, NTS",
    "path": "C:\\PHP\\8.1",
    "origin": "zip",
    "source": "iis-fastcgi",
    "in_use": "iis,process",
    "used_by": "Intranet, Default Web Site",
}
JAVA_MSI = {
    "product": "java",
    "version": "17.0.13",
    "vendor": "Eclipse Adoptium",
    "path": "C:\\Program Files\\Eclipse Adoptium\\jdk-17.0.13.11-hotspot",
    "origin": "msi",
    "source": "release-file",
    "in_use": "service",
    "used_by": "appdienst",
}
DOTNET = {
    "product": "dotnet",
    "version": "10.0.1",
    "vendor": "Microsoft",
    "path": "C:\\Program Files\\dotnet\\shared\\Microsoft.NETCore.App",
    "origin": "unknown",
    "source": "dotnet-folder",
}
FRAMEWORK = {
    "product": "dotnet-framework",
    "version": "4.8.04161",
    "release": "528449",
    "origin": "os",
    "source": "registry",
}


def windows(*runtimes: dict, **parts: object) -> dict:
    return report(runtimes=list(runtimes), **parts)


def debian(*packages: tuple[str, str, str], **parts: object) -> dict:
    data = report(
        name="lin01",
        fqdn="lin01.firma.example",
        os={
            "family": "linux",
            "name": DEBIAN,
            "version": "12",
            "build": "6.1.0-28-amd64",
            "last_boot": "2026-12-01T06:00:00Z",
            "last_update": "2026-12-10",
        },
        software=[
            {"name": name, "version": version, "publisher": publisher, "installed": ""}
            for name, version, publisher in packages
        ],
    )
    data.update(parts)
    return data


def software(*packages: tuple[str, str, str]) -> tuple[Software, ...]:
    return tuple(Software(name, version, publisher, "") for name, version, publisher in packages)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ_TOKEN}
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        yield client


def send(client: TestClient, data: dict) -> None:
    assert client.post(REPORT, json=data, headers=AUTH).status_code == 200


def rows(settings: Settings, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return [tuple(row) for row in conn.execute(sql)]


# --- Zweig und Version --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("product", "version", "cycle"),
    [
        (PRODUCT_PHP, "8.2.37", "8.2"),
        (PRODUCT_PHP, "8.2.37-1+debsuryorg12.1+1", "8.2"),
        (PRODUCT_PHP, "7.4", "7.4"),
        (PRODUCT_JAVA, "17.0.13", "17"),
        (PRODUCT_JAVA, "21", "21"),
        (PRODUCT_JAVA, "1.8.0_432", "8"),
        (PRODUCT_JAVA, "11.0.25+9", "11"),
        (PRODUCT_DOTNET, "8.0.11", "8.0"),
        (PRODUCT_DOTNET, "10.0.0-rc.2.25502.107", "10.0"),
        (PRODUCT_DOTNET, "3.1.32", "3.1"),
        (PRODUCT_DOTNET_FRAMEWORK, "4.8.04161", "4.8"),
        (PRODUCT_PHP, "", ""),
        (PRODUCT_JAVA, "unbekannt", ""),
    ],
)
def test_cycle_comes_from_the_version(product: str, version: str, cycle: str) -> None:
    assert cycle_of(product, version) == cycle


@pytest.mark.parametrize(
    ("release", "version"),
    [
        (378389, "4.5"),
        (379893, "4.5.2"),
        (394271, "4.6.1"),
        (394802, "4.6.2"),
        (461814, "4.7.2"),
        (528040, "4.8"),
        (528449, "4.8"),
        (533320, "4.8.1"),
        (534296, "4.8.1"),
        (1, ""),
    ],
)
def test_framework_version_follows_the_release_number(release: int, version: str) -> None:
    """Tabelle „Minimum version“ von Microsoft Learn; 534296 ist an Windows 11 gemessen."""
    assert framework_version(release) == version


# --- Meldung ------------------------------------------------------------------------------------


def test_report_without_the_field_means_not_read() -> None:
    assert parse_report(report()).runtimes is None
    assert parse_report(report(runtimes=None)).runtimes is None
    assert parse_report(report(runtimes=[])).runtimes == ()
    assert parse_report(report()).containers == ()


def test_report_carries_runtimes_as_flat_objects() -> None:
    found = parse_report(windows(PHP_IIS, JAVA_MSI, DOTNET, FRAMEWORK)).runtimes
    assert found is not None
    by_product = {item.product: item for item in found}
    php = by_product[PRODUCT_PHP]
    assert (php.cycle, php.version, php.origin, php.source) == (
        "8.1",
        "8.1.30",
        "zip",
        "iis-fastcgi",
    )
    assert php.in_use == ("iis", "process")
    assert php.used_by == "Intranet, Default Web Site"
    assert by_product[PRODUCT_JAVA].cycle == "17"
    assert by_product[PRODUCT_DOTNET].cycle == "10.0"
    # Der Zweig von .NET Framework kommt aus der Release-Nummer, nicht aus dem Versionstext.
    framework = by_product[PRODUCT_DOTNET_FRAMEWORK]
    assert (framework.cycle, framework.version, framework.origin) == ("4.8", "4.8.04161", "os")


def test_report_is_lenient_with_unknown_values_and_strict_with_the_shape() -> None:
    found = parse_report(
        windows(
            {"product": "node", "version": "22.1.0"},
            {"product": "PHP", "version": "8.3.1", "origin": "sonstwo", "source": "geraten",
             "in_use": "iis, kaffee"},
            {"product": "java", "version": "", "path": "C:\\leer"},
            {"product": "php", "cycle": "8.2", "source": "config", "in_use": "fpm"},
        )
    ).runtimes  # fmt: skip
    assert found is not None
    # Unbekanntes Produkt und ein Eintrag ohne Version und Zweig bleiben weg.
    assert [(item.product, item.version, item.cycle) for item in found] == [
        ("php", "", "8.2"),
        ("php", "8.3.1", "8.3"),
    ]
    assert (found[1].origin, found[1].source, found[1].in_use) == ("unknown", "", ("iis",))
    with pytest.raises(ReportError, match="runtimes"):
        parse_report(report(runtimes="php"))
    with pytest.raises(ReportError, match=r"runtimes\[0\]"):
        parse_report(report(runtimes=["php 8.2"]))
    with pytest.raises(ReportError, match="höchstens"):
        parse_report(report(runtimes=[PHP_IIS] * 501))
    with pytest.raises(ReportError, match="containers"):
        parse_report(report(containers="docker"))
    assert parse_report(report(containers=["Docker", "docker", "podman", ""])).containers == (
        "docker",
        "podman",
    )


# --- PHP aus den Paketen ------------------------------------------------------------------------


def test_debian_packages_become_one_php_per_branch() -> None:
    found = php_from_packages(
        software(
            ("php8.2-common", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER),
            ("php8.2-fpm", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER),
            ("php8.2-mysql", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER),
            ("php8.4-cli", "8.4.29-1+debsuryorg12.1+1", DEBIAN_MAINTAINER),
            ("php-common", "2:93", DEBIAN_MAINTAINER),
            ("libapache2-mod-php8.2", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER),
            ("phpmyadmin", "4:5.2.1", "phpMyAdmin Team"),
        ),
        DEBIAN,
    )
    assert [(r.cycle, r.version, r.origin, r.source) for r in found] == [
        ("8.2", "8.2.26", "distro", "dpkg"),
        # Laut Paketindex von packages.sury.org derselbe Maintainer wie in
        # Debian, erkennbar nur an „debsuryorg“ in der Version.
        ("8.4", "8.4.29", "repo", "dpkg"),
    ]


def test_red_hat_packages_become_php_with_the_vendor_as_origin() -> None:
    found = php_from_packages(
        software(
            ("php-common", "8.2.25-1.module+el9.5.0+22479+1d3c3a51", "Red Hat, Inc."),
            ("php-fpm", "8.2.25-1.module+el9.5.0+22479+1d3c3a51", "Red Hat, Inc."),
            ("php83-php-common", "8.3.14-1.el9.remi",
             "Remi's RPM repository <https://rpms.remirepo.net/>"),
            ("php-pear", "1:1.10.14-1.el9", "Red Hat, Inc."),
        ),
        RHEL,
    )  # fmt: skip
    assert [(r.cycle, r.version, r.origin, r.source) for r in found] == [
        ("8.2", "8.2.25", "distro", "rpm"),
        ("8.3", "8.3.14", "repo", "rpm"),
    ]


@pytest.mark.parametrize(
    ("publisher", "version", "os_name", "origin"),
    [
        (DEBIAN_MAINTAINER, "8.2.26-1~deb12u1", DEBIAN, "distro"),
        (DEBIAN_MAINTAINER, "8.2.37-1+debsuryorg12.1+1", DEBIAN, "repo"),
        ("Red Hat, Inc.", "8.2.25-1.el9", RHEL, "distro"),
        ("Remi's RPM repository <https://rpms.remirepo.net/>", "8.3.14-1.el9.remi", RHEL, "repo"),
        ("Jemand Anderes <paket@firma.example>", "8.3.1-1", DEBIAN, "repo"),
        ("", "8.3.1-1", DEBIAN, "unknown"),
        ("Red Hat, Inc.", "8.2.25-1.el9", "Unbekanntes Linux 1", "unknown"),
    ],
)
def test_origin_of_a_package(publisher: str, version: str, os_name: str, origin: str) -> None:
    assert package_origin(publisher, version, os_name) == origin


def test_config_hints_join_the_packaged_php() -> None:
    """FPM-Pool, Apache-Modul und die Vorgabe der Kommandozeile sind keine eigene Laufzeit."""
    parsed = parse_report(
        debian(
            ("php8.2-fpm", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER),
            ("php8.4-cli", "8.4.29-1+debsuryorg12.1+1", DEBIAN_MAINTAINER),
            ("openjdk-17-jre-headless:amd64", "17.0.13+11-2~deb12u1",
             "OpenJDK Team <openjdk-17@packages.debian.org>"),
            runtimes=[
                {"product": "php", "cycle": "8.2", "source": "config", "in_use": "fpm"},
                {"product": "php", "cycle": "8.2", "source": "config", "in_use": "mod_php"},
                {"product": "php", "cycle": "8.4", "source": "config",
                 "used_by": "Vorgabe der Kommandozeile"},
                {"product": "php", "cycle": "7.4", "source": "config", "in_use": "fpm",
                 "path": "/etc/php/7.4/fpm/pool.d"},
                {"product": "java", "version": "17.0.13", "vendor": "Debian",
                 "path": "/usr/lib/jvm/java-17-openjdk-amd64", "source": "release-file"},
                {"product": "java", "version": "21.0.5", "vendor": "Eclipse Adoptium",
                 "path": "/opt/jdk-21.0.5+11", "source": "release-file"},
            ],
            services=[{"name": "php8.2-fpm", "status": "Running", "start_type": "Automatic"}],
        )
    )  # fmt: skip
    found = {(r.product, r.cycle): r for r in resolve(parsed)}
    assert found[("php", "8.2")].in_use == ("fpm", "mod_php", "service")
    assert found[("php", "8.2")].version == "8.2.26"
    assert found[("php", "8.4")].used_by == "Vorgabe der Kommandozeile"
    # Ein Pool ohne Paket bleibt als Fund ohne Version stehen.
    assert (found[("php", "7.4")].version, found[("php", "7.4")].source) == ("", "config")
    # Java unter /usr/lib/jvm mit passendem Paket der Distribution: Herkunft „distro“.
    assert found[("java", "17")].origin == "distro"
    assert found[("java", "21")].origin == "unknown"


def test_windows_report_is_taken_as_sent() -> None:
    found = resolve(parse_report(windows(PHP_IIS, FRAMEWORK)))
    assert [(r.product, r.origin) for r in found] == [("dotnet-framework", "os"), ("php", "zip")]
    assert resolve(parse_report(report())) == ()


# --- Support-Ende -------------------------------------------------------------------------------


def runtime(product: str, version: str, **parts: object) -> Runtime:
    return Runtime(product, version, cycle_of(product, version), **parts)  # type: ignore[arg-type]


def test_upstream_dates_apply_to_upstream_builds() -> None:
    """Termine: php.net, Microsoft, adoptium.net, Microsoft Build of OpenJDK, endoflife.date."""
    cases = [
        (runtime("php", "8.2.30", origin="zip"), date(2026, 12, 31), SUPPORT_ENDING),
        (runtime("php", "8.1.30", origin="zip"), date(2025, 12, 31), SUPPORT_ENDED),
        (runtime("php", "8.4.1", origin="repo"), date(2028, 12, 31), SUPPORT_OK),
        (runtime("dotnet", "8.0.11"), date(2026, 11, 10), SUPPORT_ENDED),
        (runtime("dotnet", "10.0.1"), date(2028, 11, 14), SUPPORT_OK),
        (
            runtime("java", "17.0.13", vendor="Eclipse Adoptium", origin="msi"),
            date(2029, 1, 31),
            SUPPORT_OK,
        ),
        (
            runtime("java", "17.0.13", vendor="Microsoft", origin="msi"),
            date(2027, 9, 30),
            SUPPORT_OK,
        ),
    ]
    for item, ends, state in cases:
        found = support_of(item, TODAY, 90)
        assert (found.ends, found.state) == (ends, state), item
        assert found.basis == runtime_support.BASIS_UPSTREAM


def test_oracle_counts_premier_support_and_names_the_paid_extension() -> None:
    found = support_of(runtime("java", "17.0.12", vendor="Oracle Corporation"), TODAY, 90)
    assert (found.ends, found.state) == (date(2026, 9, 30), SUPPORT_ENDED)
    assert found.extended_until == date(2029, 9, 30)


def test_unknown_branch_or_vendor_is_unknown_never_ended() -> None:
    for item in (
        runtime("php", "9.9.1", origin="zip"),
        runtime("java", "17.0.13", vendor="Unbekannter Hersteller"),
        runtime("java", "17.0.13"),
        runtime("dotnet", "99.0.1"),
        runtime("php", ""),
        # Paket ohne Hersteller: Die Herkunft ist offen, also auch das Ende.
        runtime("php", "8.1.2", origin="unknown", source="dpkg"),
    ):
        found = support_of(item, TODAY, 90)
        assert (found.state, found.ends) == (SUPPORT_UNKNOWN, None), item


def test_distribution_packages_follow_the_distribution() -> None:
    """Entscheidung 2: PHP 8.2 aus Debian 12 endet nicht am 31.12.2026."""
    php = runtime("php", "8.2.26", origin="distro", source="dpkg")
    bookworm = support_end(DEBIAN, "bookworm", "", "12")
    assert bookworm is not None
    found = support_of(php, date(2027, 1, 2), 90, os_name=DEBIAN, os_support=bookworm)
    assert (found.ends, found.state) == (date(2028, 6, 30), SUPPORT_OK)
    assert found.basis == runtime_support.BASIS_DISTRO
    assert "Debian 12" in found.note
    # Ohne bekanntes Ende der Distribution bleibt es unbekannt.
    lost = support_of(php, TODAY, 90, os_name="Ubuntu 24.04 LTS", os_support=None)
    assert lost.state == SUPPORT_UNKNOWN


def test_red_hat_packages_follow_the_application_stream() -> None:
    """Red Hat nennt je Application Stream ein eigenes Ende (Seite „Application Streams Life
    Cycle“, abgerufen 2026-12-19); „Full Life“ heißt bis zum Ende der Distribution."""
    rhel9 = support_end(RHEL, "", "", "9.5")
    assert rhel9 is not None
    args = {"os_name": RHEL, "os_version": "9.5", "os_support": rhel9}
    php82 = support_of(runtime("php", "8.2.25", origin="distro", source="rpm"), TODAY, 90, **args)
    assert (php82.ends, php82.basis) == (date(2029, 5, 31), runtime_support.BASIS_APPSTREAM)
    # Die Anzeige setzt den Titel der Grundlage davor; die Notiz nennt nur die Distribution.
    assert php82.note == rhel9.product
    php81 = support_of(runtime("php", "8.1.27", origin="distro", source="rpm"), TODAY, 90, **args)
    assert (php81.ends, php81.state) == (date(2025, 5, 31), SUPPORT_ENDED)
    php80 = support_of(runtime("php", "8.0.30", origin="distro", source="rpm"), TODAY, 90, **args)
    assert (php80.ends, php80.basis) == (rhel9.ends, runtime_support.BASIS_DISTRO)
    java = support_of(runtime("java", "17.0.13", origin="distro"), TODAY, 90, **args)
    assert java.ends == date(2027, 12, 31)
    unknown = support_of(runtime("php", "7.4.33", origin="distro"), TODAY, 90, **args)
    assert unknown.state == SUPPORT_UNKNOWN


def test_net_framework_follows_windows_from_4_6_2() -> None:
    """Microsoft Lifecycle FAQ: ab 4.6.2 Bestandteil von Windows; 4.5.2 bis 4.6.1 endeten am
    26.04.2022, 4.5 und 4.5.1 am 12.01.2016."""
    server = support_end("Microsoft Windows Server 2022 Standard", "21H2", "20348", "10.0.20348")
    assert server is not None
    new = Runtime(PRODUCT_DOTNET_FRAMEWORK, "4.8.04161", "4.8", origin="os")
    found = support_of(new, TODAY, 90, os_name="Windows Server 2022", os_support=server)
    assert (found.ends, found.basis) == (server.ends, runtime_support.BASIS_OS)
    assert support_of(new, TODAY, 90).state == SUPPORT_UNKNOWN
    old = Runtime(PRODUCT_DOTNET_FRAMEWORK, "4.6.01055", "4.6.1", origin="os")
    assert support_of(old, TODAY, 90, os_support=server).ends == date(2022, 4, 26)
    older = Runtime(PRODUCT_DOTNET_FRAMEWORK, "4.5.50709", "4.5", origin="os")
    assert support_of(older, TODAY, 90).ends == date(2016, 1, 12)


def test_table_knows_a_branch_that_still_has_support() -> None:
    """Die Tabelle wird mit jedem Release gepflegt. Dieser Test schlägt mit der Zeit fehl, und
    das soll er: Kennt eine Tabelle keinen Zweig mehr, der noch 90 Tage Support hat, fehlen
    die neueren Zweige in ``runtime_support.py``. (Der neueste Zweig taugt als Maßstab nicht:
    Java zwischen zwei LTS-Zweigen lebt nur sechs Monate.)"""
    limit = datetime.now(UTC).date() + timedelta(days=90)
    for name, table in runtime_support.upstream_tables().items():
        latest = max(entry.ends for entry in table.values())
        assert latest >= limit, f"{name}: kein Zweig mit Support über den {latest} hinaus"


def test_every_branch_the_portal_can_name_has_a_date() -> None:
    for release in (378389, 378675, 379893, 393295, 394254, 394802, 460798, 461308, 461808,
                    528040, 533320):  # fmt: skip
        version = framework_version(release)
        assert version in runtime_support.FRAMEWORK_ENDED or version in (
            runtime_support.FRAMEWORK_WITH_WINDOWS
        ), version
    tables = runtime_support.upstream_tables()
    for cycle in ("8.1", "8.2", "8.3", "8.4", "8.5"):
        assert cycle in tables["php"], cycle
    for cycle in ("6.0", "8.0", "9.0", "10.0"):
        assert cycle in tables["dotnet"], cycle
    for vendor in ("java/temurin", "java/oracle", "java/microsoft"):
        for cycle in ("11", "17", "21", "25"):
            assert cycle in tables[vendor], (vendor, cycle)
    assert "2026-12-19" in runtime_support.SOURCE


# --- Speichern ----------------------------------------------------------------------------------


def test_migration_keeps_servers_and_may_run_twice(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    moment = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE system_runtimes")
        conn.execute("DROP TABLE system_runtime_scans")
        conn.execute("DROP TABLE runtime_cleared")
        conn.execute("ALTER TABLE sap_package_items DROP COLUMN system")  # 117
        conn.execute("ALTER TABLE ticket_imports DROP COLUMN fields")  # 117
        for column in ("expires_on", "reminded"):  # 116
            conn.execute(f"ALTER TABLE user_devops_tokens DROP COLUMN {column}")
        conn.execute("ALTER TABLE maintenance_plan_silences DROP COLUMN target")  # 121
        for column in ("scope", "scope_team"):  # 121
            conn.execute(f"ALTER TABLE maintenance DROP COLUMN {column}")
        conn.execute("ALTER TABLE users DROP COLUMN start_page")  # 122
        conn.execute("DROP TABLE task_user_options")  # 125, 126
        conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 110")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (moment, moment),
        )
        conn.execute(
            "INSERT INTO system_software (system_id, name, version, publisher, installed)"
            " VALUES (4, 'Editor', '1.0', 'Firma A', '')"
        )
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("SELECT name FROM systems WHERE id = 4").fetchone()[0] == (
            "web01.firma.example"
        )
        assert conn.execute("SELECT COUNT(*) FROM system_software").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM system_runtimes").fetchone()[0] == 0
        conn.execute(
            "INSERT INTO system_runtimes (system_id, product, cycle, version, first_seen,"
            " last_seen) VALUES (4, 'php', '8.2', '8.2.30', ?, ?)",
            (moment, moment),
        )
        # Zum zweiten Mal, wie es der Test der Hash-Kette mit allen Migrationen ab 100 tut.
        conn.execute("ALTER TABLE sap_package_items DROP COLUMN system")  # 117
        conn.execute("ALTER TABLE ticket_imports DROP COLUMN fields")  # 117
        for column in ("expires_on", "reminded"):  # 116
            conn.execute(f"ALTER TABLE user_devops_tokens DROP COLUMN {column}")
        conn.execute("ALTER TABLE maintenance_plan_silences DROP COLUMN target")  # 121
        for column in ("scope", "scope_team"):  # 121
            conn.execute(f"ALTER TABLE maintenance DROP COLUMN {column}")
        conn.execute("ALTER TABLE users DROP COLUMN start_page")  # 122
        conn.execute("DROP TABLE task_user_options")  # 125, 126
        conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 111")
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT version FROM system_runtimes").fetchall() == [("8.2.30",)]
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM systems WHERE id = 4")
        assert conn.execute("SELECT COUNT(*) FROM system_runtimes").fetchone()[0] == 0


def test_runtimes_are_stored_and_keep_when_first_seen(
    settings: Settings, repository: SystemRepository
) -> None:
    first = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    second = first + timedelta(days=2)
    third = first + timedelta(days=4)
    repository.store_report(parse_report(windows(PHP_IIS, JAVA_MSI)), now=first)
    # PHP bekommt ein Update, Java ist weg, .NET kommt neu.
    newer = {**PHP_IIS, "version": "8.1.31"}
    repository.store_report(parse_report(windows(PHP_IIS, newer, DOTNET)), now=second)
    found = repository.runtimes(1)[1]
    assert [(r.product, r.version) for r in found] == [
        ("dotnet", "10.0.1"),
        ("php", "8.1.30"),
        ("php", "8.1.31"),
    ]
    kept = next(r for r in found if r.version == "8.1.30")
    assert (kept.first_seen, kept.last_seen) == (first, second)
    assert kept.in_use == ("iis", "process")
    assert repository.runtime_scans()[1].scanned_at == second
    # Eine Meldung ohne das Feld (älteres Skript, kurzer Lauf) lässt den Stand stehen.
    repository.store_report(parse_report(report()), now=third)
    assert len(repository.runtimes(1)[1]) == 3
    assert repository.runtime_scans()[1].scanned_at == second
    # Eine leere Liste heißt: gelesen, nichts gefunden.
    repository.store_report(parse_report(windows()), now=third)
    assert repository.runtimes(1) == {}
    assert repository.runtime_scans()[1].scanned_at == third
    assert rows(settings, "SELECT COUNT(*) FROM system_runtimes") == [(0,)]


def test_linux_without_the_new_collector_still_gets_php_from_packages(
    repository: SystemRepository,
) -> None:
    moment = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    data = debian(("php8.2-fpm", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER))
    repository.store_report(parse_report(data), now=moment)
    found = repository.runtimes(1)[1]
    assert [(r.product, r.cycle, r.source) for r in found] == [("php", "8.2", "dpkg")]
    # Java und .NET hat diese Meldung nicht gelesen.
    assert repository.runtime_scans() == {}
    # Mit dem neuen Sammelteil: gelesen, dazu der Hinweis auf Container.
    data = debian(
        ("php8.2-fpm", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER), runtimes=[], containers=["docker"]
    )
    repository.store_report(parse_report(data), now=moment + timedelta(days=1))
    assert [r.first_seen for r in repository.runtimes(1)[1]] == [moment]
    assert repository.runtime_scans()[1].containers == ("docker",)


# --- Linux: Sammelteil und Auswertung -----------------------------------------------------------


def collected(*lines: tuple[str, ...]) -> str:
    base = [
        ("version", "1"),
        ("os", "name", DEBIAN),
        ("os", "version_id", "12"),
        ("host", "fqdn", "lin01.firma.example"),
        ("host", "short", "lin01"),
        ("host", "now", "1795176000"),
        ("pkg", "php8.2-fpm", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER, ""),
        *lines,
        ("end",),
    ]
    return "\n".join("\t".join(line) for line in base) + "\n"


def test_linux_lines_become_runtimes() -> None:
    old = linux.parse_output(collected(), "lin01.firma.example")
    assert "runtimes" not in old
    data = linux.parse_output(
        collected(
            ("rt", "java", "/usr/lib/jvm/java-17-openjdk-amd64", "Debian", "17.0.13", "17.0.13+11"),
            ("rt", "java", "/opt/jdk8", "", "", "1.8.0_432-b06"),
            ("rt", "dotnet", "/usr/lib/dotnet/shared/Microsoft.NETCore.App", "8.0.11"),
            ("rt", "phpfpm", "8.2"),
            ("rt", "phpmod", ""),
            ("rt", "phpcli", "/usr/bin/php8.2"),
            ("rt", "container", "docker"),
            ("rt", "neu-und-unbekannt", "x"),
            ("rt", "done"),
        ),
        "lin01.firma.example",
    )
    assert data["containers"] == ["docker"]
    assert data["runtimes"] == [
        {"product": "java", "version": "17.0.13", "vendor": "Debian",
         "path": "/usr/lib/jvm/java-17-openjdk-amd64", "source": "release-file"},
        {"product": "java", "version": "1.8.0_432-b06", "vendor": "", "path": "/opt/jdk8",
         "source": "release-file"},
        {"product": "dotnet", "version": "8.0.11", "vendor": "",
         "path": "/usr/lib/dotnet/shared/Microsoft.NETCore.App", "source": "dotnet-folder"},
        {"product": "php", "cycle": "8.2", "source": "config", "in_use": "fpm"},
        {"product": "php", "cycle": "", "source": "config", "in_use": "mod_php"},
        {"product": "php", "cycle": "8.2", "source": "config",
         "used_by": "Vorgabe der Kommandozeile"},
    ]  # fmt: skip
    found = {(r.product, r.cycle): r for r in resolve(parse_report(data))}
    assert found[("php", "8.2")].in_use == ("fpm",)
    assert found[("php", "8.2")].used_by == "Vorgabe der Kommandozeile"
    assert found[("java", "8")].version == "1.8.0_432-b06"
    # Ohne die Zeile „done“ gilt der Teil als nicht gelesen (älterer Sammelteil).
    cut = linux.parse_output(collected(("rt", "phpfpm", "8.2")), "lin01.firma.example")
    assert "runtimes" not in cut


def test_collectors_only_read_and_both_copies_carry_the_part() -> None:
    shell = linux.COLLECTOR.decode("utf-8")
    block = (ROOT / "src" / "infraportal" / "systems" / "abfrage.ps1").read_text(encoding="utf-8")
    copy = (ROOT / "deploy" / "skripte" / "system-abfrage.ps1").read_text(encoding="utf-8-sig")
    for text in (shell, block, copy):
        # Entscheidung 3: kein fremdes Programm ausführen.
        for forbidden in ("php -v", "php.exe -v", "java -version", "--list-runtimes", "-version"):
            assert forbidden not in text, forbidden
    for part in ("emit rt java", "emit rt dotnet", "emit rt phpfpm", "emit rt container",
                 "emit rt done", "/usr/lib/jvm/*/release", "/usr/share/dotnet/shared"):  # fmt: skip
        assert part in shell, part
    for part in (
        "system.webServer/fastCgi",
        "system.webServer/handlers",
        "GetVersionInfo",
        "NET Framework Setup\\NDP\\v4\\Full",
        "dotnet\\shared",
        "runtimes  = $runtimes",
        "Laufzeiten: IIS-Konfiguration",
        "Laufzeiten: Prozesse",
    ):
        assert part in block, part
        assert part in copy, part
    # Im kurzen Lauf bleibt der Teil aus.
    assert "$runtimes = $null\n    if (-not $stateOnly) {" in block
    script = ROOT / "deploy" / "skripte" / "linux-abfrage.py"
    spec = importlib.util.spec_from_file_location("linux_abfrage_laufzeiten", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = module.parse_output(collected(("rt", "done")), "lin01.firma.example")
    assert data["runtimes"] == []


# --- Seite des Servers --------------------------------------------------------------------------


def test_server_page_lists_runtimes_under_applications(client: TestClient) -> None:
    send(client, windows(PHP_IIS, JAVA_MSI, DOTNET, FRAMEWORK))
    page = client.get(PAGE).text
    assert 'id="laufzeiten"' in page
    assert page.index('id="anwendungen"') < page.index('id="laufzeiten"')
    for text in (
        "PHP 8.1",
        "8.1.30",
        "C:\\PHP\\8.1",
        "ZIP oder Kopie",
        "IIS, laufender Prozess",
        "Intranet, Default Web Site",
        "Java 17",
        "Eclipse Adoptium",
        "Installer",
        ".NET 10.0",
        ".NET Framework 4.8",
        "Bestandteil des Betriebssystems",
        "31.12.2025",
    ):
        assert text in page, text
    assert "<caption" in page


def test_server_page_says_what_was_not_read(client: TestClient) -> None:
    send(client, report())
    page = client.get(PAGE).text
    assert "Die letzte Abfrage hat die Laufzeiten nicht gelesen" in page
    # „Nicht gelesen“ ist nicht „keine“: ohne Zahl hinter der Überschrift.
    assert 'Laufzeiten <span class="muted">(0)</span>' not in page
    send(client, windows(missing=["Laufzeiten: IIS-Konfiguration", "Laufzeiten: Prozesse"]))
    page = client.get(PAGE).text
    assert "Keine Laufzeit gefunden" in page
    assert 'Laufzeiten <span class="muted">(0)</span>' in page
    assert "ohne Administratorrechte nicht gelesen" in page
    send(client, debian(runtimes=[], containers=["docker"]))
    page = client.get("/systems/systems/2").text
    assert "Docker vorhanden, Inhalt nicht inventarisiert" in page


# --- Prüfung, Ausnahmen, geklärt ----------------------------------------------------------------


# Ohne bekannten Hersteller bleibt das Support-Ende offen: kein Befund, auch in Jahren nicht.
JAVA_OTHER = {**JAVA_MSI, "vendor": "Unbekannter Hersteller"}


def old_php(client: TestClient) -> None:
    send(client, windows(PHP_IIS, JAVA_OTHER))


def clear(client: TestClient, product: str = "php", cycle: str = "8.1", **extra: str):
    token = csrf_from(client.get(PAGE).text)
    data = {"csrf_token": token, "product": product, "cycle": cycle, "reason": "", **extra}
    return client.post(CLEAR, data=data, follow_redirects=False)


def flags(client: TestClient) -> list[str]:
    view = client.app.state.systems.state.list_view()  # type: ignore[attr-defined]
    return view.check_flags(1)


def test_check_reports_a_runtime_without_support(client: TestClient) -> None:
    old_php(client)
    assert flags(client) == ["Laufzeit: Support-Ende"]
    page = client.get(PAGE).text
    assert "ohne Support seit 31.12.2025" in page
    listing = client.get("/systems/?status=runtime_support").text
    assert "web01.firma.example" in listing
    assert "Laufzeit: Support-Ende" in listing
    send(client, windows(JAVA_OTHER))
    assert flags(client) == []


def test_settings_set_the_warning_and_the_exceptions() -> None:
    default = load_check_settings({})
    assert (default.runtime_warn_days, default.runtime_exclude) == (90, ())
    changed = load_check_settings(
        {"SYSTEMS_RUNTIME_WARN_DAYS": "30", "SYSTEMS_RUNTIME_EXCLUDE": "PHP 8.1, java *"}
    )
    assert (changed.runtime_warn_days, changed.runtime_exclude) == (30, ("PHP 8.1", "java *"))


def test_exception_list_silences_a_branch(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, "SYSTEMS_RUNTIME_EXCLUDE": "php 8.1"}
    app = create_app(load_settings_api(env), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        old_php(client)
        assert flags(client) == []
        assert "Ausnahme" in client.get(PAGE).text


def test_cleared_runtime_stays_quiet_and_can_be_reopened(
    client: TestClient, settings: Settings
) -> None:
    old_php(client)
    done = clear(client, reason="Ablösung im Januar")
    assert done.status_code == 303
    assert done.headers["location"].endswith("?msg=runtime_cleared#laufzeiten")
    assert flags(client) == []
    page = client.get(PAGE).text
    assert "geklärt von admin" in page
    assert "Ablösung im Januar" in page
    assert rows(settings, "SELECT product, cycle, state, set_by FROM runtime_cleared") == [
        ("php", "8.1", "ended", "admin")
    ]
    audit = rows(settings, "SELECT action, target FROM audit_log ORDER BY id DESC LIMIT 1")
    assert audit == [("Befund als geklärt markieren", "web01.firma.example: Laufzeit PHP 8.1")]
    assert clear(client, reopen="1").status_code == 303
    assert flags(client) == ["Laufzeit: Support-Ende"]
    # Was nicht gemeldet ist oder Support hat, lässt sich nicht markieren.
    assert clear(client, cycle="7.4").status_code == 404
    assert clear(client, product="java", cycle="17").status_code == 404
    assert clear(client, product="node", cycle="22").status_code == 404


def test_viewer_sees_the_state_but_may_not_change_it(
    client: TestClient, settings: Settings
) -> None:
    old_php(client)
    clear(client)
    Repository(Database(settings.database_path)).create_user(
        "mit", OTHER, ROLE_VIEWER, apps=["systems"]
    )
    client.cookies.clear()
    login(client, "mit", OTHER)
    page = client.get(PAGE).text
    assert "geklärt von admin" in page
    assert "/runtimes/clear" not in page
    assert clear(client, reopen="1").status_code == 403
    assert client.get(OVERVIEW).status_code == 200


def test_metrics_rules_and_notifications_know_the_check(client: TestClient, tmp_path: Path) -> None:
    old_php(client)
    text = client.get(
        "/api/v1/monitoring/metrics", headers={"Authorization": f"Bearer {READ_TOKEN}"}
    ).text
    assert f'check="{metrics.CHECK_RUNTIME_ENDED}"' in text
    assert f'check="{metrics.CHECK_RUNTIME_ENDING}"' not in text
    inputs = rules.RuleInputs(
        bundle(tmp_path), "https://portal.example.test", 30, True, True, False
    )
    names = {str(rule["alert"]) for rule in rules.system_rules(inputs)}
    assert {"LaufzeitOhneSupport", "LaufzeitSupportEndet"} <= names
    assert {"LaufzeitOhneSupport", "LaufzeitSupportEndet"} <= set(DESCRIPTIONS)


# --- Übersicht über alle Server -----------------------------------------------------------------


def fleet(client: TestClient) -> None:
    send(client, windows(PHP_IIS, JAVA_MSI, DOTNET))
    send(
        client,
        debian(
            ("php8.2-fpm", "8.2.26-1~deb12u1", DEBIAN_MAINTAINER),
            ("php8.4-cli", "8.4.29-1+debsuryorg12.1+1", DEBIAN_MAINTAINER),
            runtimes=[{"product": "php", "cycle": "8.2", "source": "config", "in_use": "fpm"}],
        ),
    )


def listed(client: TestClient, query: str = "") -> list[list[str]]:
    text = client.get(f"/systems/runtimes.csv{query}").text
    lines = text.lstrip(chr(0xFEFF)).strip().split("\r\n")
    return [line.split(";") for line in lines[1:]]


def test_overview_lists_and_filters_all_servers(client: TestClient) -> None:
    fleet(client)
    page = client.get(OVERVIEW)
    assert page.status_code == 200
    assert "Laufzeiten" in page.text
    assert 'href="/systems/runtimes"' in client.get("/systems/").text
    assert "<caption" in page.text
    assert len(listed(client)) == 5
    php = listed(client, "?product=php")
    assert [(row[0], row[1], row[2]) for row in php] == [
        ("web01.firma.example", "PHP 8.1", "8.1.30"),
        ("lin01.firma.example", "PHP 8.2", "8.2.26"),
        ("lin01.firma.example", "PHP 8.4", "8.4.29"),
    ]
    # „Version kleiner als“ vergleicht Zahlen: 8.10 wäre größer als 8.3.
    assert [row[1] for row in listed(client, "?product=php&below=8.3")] == ["PHP 8.1", "PHP 8.2"]
    assert [row[1] for row in listed(client, "?below=9")] == ["PHP 8.1", "PHP 8.2", "PHP 8.4"]
    # Was heute Support hat, verliert ihn irgendwann: Sicher ist nur, was ihn schon verloren hat.
    assert "PHP 8.1" in [row[1] for row in listed(client, "?support=ended")]
    assert "PHP 8.1" not in [row[1] for row in listed(client, "?support=ok")]
    assert [row[1] for row in listed(client, "?used=1")] == ["Java 17", "PHP 8.1", "PHP 8.2"]
    assert client.get(f"{OVERVIEW}?support=ending&days=30").status_code == 200
    assert client.get(f"{OVERVIEW}?product=php&below=8.3").text.count("<tr>") == 3
    assert "Keine Laufzeit passt zum Filter" in client.get(f"{OVERVIEW}?product=java&below=2").text
    # Ungültige Eingaben fallen auf die Vorgabe zurück statt auf einen Fehler.
    assert client.get(f"{OVERVIEW}?product=node&below=abc&days=x&support=y").status_code == 200


def test_selection_by_support_uses_the_end_that_applies() -> None:
    """Mit festem Datum: Das PHP 8.2 aus Debian 12 endet nicht mit dem von php.net."""
    bookworm = support_end(DEBIAN, "bookworm", "", "12")
    assert bookworm is not None
    upstream = runtime("php", "8.2.30", origin="zip", in_use=("iis",))
    packaged = runtime("php", "8.2.26", origin="distro", source="dpkg")
    old = runtime("php", "8.1.30", origin="zip")
    modern = runtime("dotnet", "10.0.1")
    entries = [
        runtime_view.Row(1, "web01.firma.example", upstream, support_of(upstream, TODAY, 90)),
        runtime_view.Row(
            2,
            "lin01.firma.example",
            packaged,
            support_of(packaged, TODAY, 90, os_name=DEBIAN, os_support=bookworm),
        ),
        runtime_view.Row(1, "web01.firma.example", old, support_of(old, TODAY, 90)),
        runtime_view.Row(1, "web01.firma.example", modern, support_of(modern, TODAY, 90)),
    ]

    def chosen(**wanted: object) -> list[str]:
        picked = runtime_view.select(entries, today=TODAY, **wanted)  # type: ignore[arg-type]
        return [f"{row.system.split('.')[0]} {row.runtime.version}" for row in picked]

    assert chosen() == ["web01 10.0.1", "web01 8.1.30", "lin01 8.2.26", "web01 8.2.30"]
    assert chosen(support="ending", days=30) == ["web01 8.2.30"]
    assert chosen(support="ending", days=600) == ["lin01 8.2.26", "web01 8.2.30"]
    assert chosen(support="ended") == ["web01 8.1.30"]
    assert chosen(support="unknown") == []
    assert chosen(used=True) == ["web01 8.2.30"]
    assert chosen(product="php", below="8.2.28") == ["web01 8.1.30", "lin01 8.2.26"]
    assert chosen(product="dotnet", below="10") == []
    assert chosen(below="kein Text") == chosen()


def test_export_names_origin_use_and_support(client: TestClient) -> None:
    fleet(client)
    text = client.get("/systems/runtimes.csv?product=php&below=8.2").text
    head, row = text.lstrip(chr(0xFEFF)).strip().split("\r\n")
    assert head.split(";") == [
        "Server",
        "Laufzeit",
        "Version",
        "Hersteller",
        "Pfad",
        "Herkunft",
        "Nutzung",
        "Genutzt von",
        "Support bis",
        "Support",
        "Grundlage",
        "Quelle",
        "Zuerst gesehen",
        "Zuletzt gesehen",
    ]
    cells = row.split(";")
    assert cells[:9] == [
        "web01.firma.example",
        "PHP 8.1",
        "8.1.30",
        "The PHP Group, NTS",
        "C:\\PHP\\8.1",
        "ZIP oder Kopie",
        "IIS, laufender Prozess",
        "Intranet, Default Web Site",
        "2025-12-31",
    ]
    assert cells[9] == "ohne Support"
