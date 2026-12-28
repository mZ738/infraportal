"""Misst Antwortzeiten wichtiger Seiten auf einem erzeugten Bestand (Kopie der Datenbank).

PYTHONPATH=src python deploy/leistung/messen.py <ordner> [profil <Adresse> ...]
"""

import cProfile
import pstats
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.web import create_app

source = Path(sys.argv[1]) / "portal.sqlite3"
profile_path = sys.argv[2] if len(sys.argv) > 2 else ""
work = Path(tempfile.mkdtemp()) / "portal.sqlite3"
shutil.copy(source, work)
settings = load_settings(
    {"DATABASE_PATH": str(work), "COOKIE_SECURE": "false", "NOTIFY_ENABLED": "false"}
)
PAGES = [
    "/systems/",
    "/systems/?q=Anwendung%20017",
    "/systems/?page=10",
    "/systems/patches",
    "/systems/systems.csv",
    "/systems/systems/500",
    "/systems/software?q=Anwendung%20017",
    "/systems/servers/new",
    "/firewall/",
    "/firewall/servers/100",
    "/certmanager/",
    "/certmanager/certificates/1/edit",
    "/suggestions?field=system",
    "/",
]
with TestClient(
    create_app(settings, channels=[], start_scheduler=False), base_url="https://portal.example.test"
) as client:
    page = client.get("/login").text
    token = page.split('name="csrf_token" value="')[1].split('"')[0]
    client.post(
        "/login",
        data={"username": "admin", "password": "Messpasswort-lang-genug", "csrf_token": token},
    )
    for url in PAGES:
        times = []
        for _ in range(3):
            start = time.perf_counter()
            response = client.get(url)
            times.append((time.perf_counter() - start) * 1000)
        size = len(response.content) // 1024
        median = statistics.median(times)
        print(f"{median:8.0f} ms  {response.status_code}  {size:6d} KB  {url}")
    if profile_path:
        for url in sys.argv[3:]:
            profiler = cProfile.Profile()
            profiler.enable()
            client.get(url)
            profiler.disable()
            print(f"\n=== {url}")
            pstats.Stats(profiler).sort_stats("cumulative").print_stats(r"infraportal", 22)
