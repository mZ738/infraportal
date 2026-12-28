"""Gleichzeitigkeit und harter Abbruch gegen einen echten Server (uvicorn) auf 127.0.0.1.

1. 24 Threads schreiben 20 s lang gleichzeitig über die API (Systemmeldungen, Vorschläge)
   und lesen Seiten. Erwartet: kein Status ab 500, kein „database is locked“.
2. Derselbe Ansturm, mittendrin wird der Prozess hart beendet. Danach Integrität der
   Datenbank, Neustart, Anmeldung.

    PYTHONPATH=src python deploy/pruefung/last.py        (aus dem Wurzelordner des Repos)

Mit 2.8.0: 3.833 Anfragen, einmal „database is locked“ (HTTP 500), nach dem harten Abbruch
Integrität ok.
"""

import collections
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx2 as httpx

sys.path.insert(0, ".")
from tests.conftest import add_api_token
from tests.systems.conftest import report

PW = "korrekt-pferd-batterie"
TOKEN = "t" * 40
root = Path(tempfile.mkdtemp())
db = root / "portal.sqlite3"
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
PORT = sock.getsockname()[1]
sock.close()
BASE = f"http://127.0.0.1:{PORT}"
ENV = {
    **os.environ,
    "DATABASE_PATH": str(db),
    "COOKIE_SECURE": "false",
    "NOTIFY_ENABLED": "false",
    "BOOTSTRAP_ADMIN_USERNAME": "admin",
    "BOOTSTRAP_ADMIN_PASSWORD": PW,
    "PYTHONPATH": "src",
    "PYTHONIOENCODING": "utf-8",
}
# Seit 4.0.0 liegen API-Tokens in der Datenbank: eines anlegen, bevor der Server startet.
add_api_token(db, TOKEN, client="lasttest")
log = open(root / "server.log", "ab")


def start():
    proc = subprocess.Popen(
        [sys.executable, "-m", "infraportal", "serve", "--host", "127.0.0.1", "--port", str(PORT)],
        env=ENV,
        stdout=log,
        stderr=log,
    )
    for _ in range(100):
        try:
            if httpx.get(BASE + "/healthz", timeout=1).status_code == 200:
                return proc
        except Exception:
            time.sleep(0.2)
    raise SystemExit("Server startet nicht")


def login(client):
    page = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    return client.post(
        "/login", data={"username": "admin", "password": PW, "csrf_token": token}
    ).status_code


def storm(seconds, results, stop):
    auth = {"Authorization": "Bearer " + TOKEN}

    def worker(n):
        with httpx.Client(base_url=BASE, timeout=30) as c:
            if n % 4 == 3:
                login(c)
            i = 0
            while not stop.is_set():
                i += 1
                try:
                    if n % 4 == 0:
                        r = c.post(
                            "/api/v1/systems/report",
                            headers=auth,
                            json=report(
                                name=f"srv{n:02d}",
                                fqdn=f"srv{n:02d}.firma.example",
                                software=[
                                    {
                                        "name": "Editor",
                                        "version": f"1.{i}",
                                        "publisher": "Firma A",
                                        "installed": "2026-10-01",
                                    }
                                ],
                            ),
                        )
                    elif n % 4 == 1:
                        r = c.post(
                            "/api/v1/suggestions/team",
                            headers=auth,
                            content=f"Team {n}-{i}\n".encode(),
                        )
                    elif n % 4 == 2:
                        r = c.post(
                            "/api/v1/systems/report",
                            headers=auth,
                            json=report(
                                name="gemeinsam",
                                fqdn="gemeinsam.firma.example",
                                software=[
                                    {
                                        "name": f"Paket {n}",
                                        "version": str(i),
                                        "publisher": "",
                                        "installed": "",
                                    }
                                ],
                            ),
                        )
                    else:
                        r = c.get(
                            ("/systems/", "/admin/audit", "/suggestions", "/systems/software")[
                                i % 4
                            ]
                        )
                    results[r.status_code] += 1
                    if r.status_code >= 500:
                        results["body:" + r.text[:80]] += 1
                except Exception as exc:
                    results[type(exc).__name__] += 1

    threads = [threading.Thread(target=worker, args=(n,), daemon=True) for n in range(24)]
    for t in threads:
        t.start()
    return threads


def check(label):
    con = sqlite3.connect(db)
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    foreign = len(con.execute("PRAGMA foreign_key_check").fetchall())
    counts = {
        table: con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        for table in ("systems", "suggestions", "audit_log")
    }
    con.close()
    print(f"{label}: Integrität {integrity}, Fremdschlüssel-Fehler {foreign}, {counts}")


proc = start()
results, stop = collections.Counter(), threading.Event()
threads = storm(20, results, stop)
time.sleep(20)
stop.set()
for t in threads:
    t.join(30)
print("1 Ansturm 20 s, 24 Threads:", dict(sorted(results.items(), key=str)))
check("1 danach")

results, stop = collections.Counter(), threading.Event()
threads = storm(6, results, stop)
time.sleep(6)
proc.kill()
proc.wait()
stop.set()
for t in threads:
    t.join(30)
print(
    "2 hart beendet nach 6 s:",
    {k: v for k, v in sorted(results.items(), key=str) if not str(k).startswith("body")},
)
print("  Dateien:", sorted(p.name for p in root.iterdir() if p.name.startswith("portal")))
check("2 vor dem Neustart")
proc = start()
with httpx.Client(base_url=BASE, timeout=30) as c:
    print(
        "2 nach dem Neustart: healthz",
        c.get("/healthz").status_code,
        "Anmeldung",
        login(c),
        "Systeme-Seite",
        c.get("/systems/").status_code,
    )
check("2 nach dem Neustart")
proc.kill()
proc.wait()
log.close()
text = (root / "server.log").read_text(encoding="utf-8", errors="replace")
print(
    "Serverprotokoll: locked",
    text.count("database is locked"),
    "| Traceback",
    text.count("Traceback"),
    "| ERROR",
    len(re.findall(r"\bERROR\b", text)),
)
for line in sorted(set(re.findall(r"(?:Error|Exception): [^\n]{0,120}", text)))[:6]:
    print("   ", line)
