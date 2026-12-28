"""Erzeugt einen großen Testbestand für Leistungsmessungen (nur lokal, keine echten Daten).

PYTHONPATH=src python deploy/leistung/bestand.py <ordner> [Anzahl Server, Vorgabe 1000]
"""

import datetime as dt
import random
import sys
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.db import Database
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import RuleInput, ServerInput
from infraportal.repository import Repository
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

folder = Path(sys.argv[1])
count = int(sys.argv[2]) if len(sys.argv) > 2 else 1000
folder.mkdir(parents=True, exist_ok=True)
path = folder / "portal.sqlite3"
for suffix in ("", "-wal", "-shm"):
    Path(str(path) + suffix).unlink(missing_ok=True)
db = Database(path)
db.migrate()
admin = Repository(db).create_user("admin", "Messpasswort-lang-genug", "admin")
rnd = random.Random(7)  # noqa: S311 - nur Testdaten, wiederholbar
GB = 1024**3
apps = [(f"Anwendung {n:03d}", f"Hersteller {n % 17}") for n in range(400)]
systems = SystemRepository(db)
start = time.perf_counter()
today = dt.datetime(2026, 11, 16, 6, tzinfo=dt.UTC)
for number in range(count):
    name = f"srv{number:04d}.firma.example"
    software = [
        {
            "name": a,
            "version": f"{rnd.randint(1, 9)}.{rnd.randint(0, 20)}",
            "publisher": p,
            "installed": "2026-01-01",
        }
        for a, p in rnd.sample(apps, 120)
    ]
    services = [
        {
            "name": f"Dienst{n}",
            "display_name": f"Dienst {n}",
            "status": "Running",
            "start_type": "Automatic",
            "account": "LocalSystem",
        }
        for n in range(60)
    ]
    for day in range(7, -1, -1):
        free = 60 - day * rnd.random()
        payload = {
            "name": name,
            "fqdn": name,
            "os": {
                "family": "windows",
                "name": "Windows Server 2022 Standard",
                "version": "10.0.20348",
                "build": "20348",
                "revision": str(2700 + rnd.randint(0, 3)),
                "last_boot": "2026-11-01T06:00:00Z",
                "last_update": "2026-11-12",
            },
            "hardware": {"cpu": "CPU", "cores": "4", "logical": "8", "memory": str(16 * GB)},
            "addresses": [{"ip": f"10.{number // 250}.{number % 250}.10", "prefix": "24"}],
            "disks": [
                {
                    "name": "C:",
                    "label": "",
                    "filesystem": "NTFS",
                    "size": str(100 * GB),
                    "free": str(int(free * GB)),
                }
            ],
            "services": services,
            "software": software,
        }
        systems.store_report(
            parse_report(payload), now=today - dt.timedelta(days=day), history_days=365
        )
print(f"Systeme: {count} in {time.perf_counter() - start:.0f} s")

fw = FirewallRepository(db)
start = time.perf_counter()
for number in range(count // 2):
    name = f"srv{number:04d}.firma.example"
    sid = fw.create_server(
        ServerInput(
            name=name,
            ip_address=f"10.{number // 250}.{number % 250}.10",
            network=f"10.{number // 250}.{number % 250}.0/24",
            team=f"Team {number % 9}",
            products=f"Produkt {number % 13}",
        ).validated(),
        admin,
    )
    server = fw.get_server(sid)
    for port in range(5):
        fw.add_rule(
            sid,
            RuleInput(peer=f"10.200.{port}.0/24", protocol="tcp", ports=str(8000 + port)).validated(
                server.ip_address
            ),
            admin,
        )
print(f"Firewall: {count // 2} Server in {time.perf_counter() - start:.0f} s")

certs = CertificateRepository(db)
start = time.perf_counter()
key = ec.generate_private_key(ec.SECP256R1())
for number in range(300):
    cn = f"web{number:03d}.firma.example"
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(number + 1)
        .not_valid_before(today)
        .not_valid_after(today + dt.timedelta(days=30 + number))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), False)
        .sign(key, hashes.SHA256())
    )
    parsed = parse_certificate_file(cert.public_bytes(serialization.Encoding.PEM)).certificate
    meta = CertificateMetadata.validated(
        {
            "system": f"srv{number:04d}.firma.example, srv{number + 1:04d}.firma.example",
            "team": f"Team {number % 9}",
            "products": f"Produkt {number % 13}",
        }
    )
    certs.add_certificate(parsed, metadata=meta, source_filename=None, created_by=admin)
print(f"Zertifikate: 300 in {time.perf_counter() - start:.0f} s")
print("Größe MB:", round(path.stat().st_size / 1e6, 1))
