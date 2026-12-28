"""Seiten des Portals abgrasen und jede Adresse, jedes Formular mit Störwerten senden.

Fund = Ausnahme im Server oder Status ab 500. Läuft gegen eine frische Datenbank im
Temp-Ordner mit je einem System, Server, Produkt und Zertifikat; rund 19.000 Anfragen in
wenigen Minuten. Gedacht für den Lauf vor einem größeren Release, nicht für jeden Test.

    PYTHONPATH="src;." python deploy/pruefung/seiten_fuzz.py     (unter Linux src:.)
"""

import collections
import re
import tempfile
import traceback
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi.testclient import TestClient
from tests.certificates.conftest import make_bundle
from tests.conftest import add_api_token
from tests.systems.conftest import report

from infraportal import security
from infraportal.db import Database
from infraportal.host import PortalHost
from infraportal.software.repository import SoftwareRepository

security._SCRYPT_N = 2**10
PW = "korrekt-pferd-batterie"
tmp = Path(tempfile.mkdtemp())
share = tmp / "share"
(share / "putty").mkdir(parents=True)
(share / "putty" / "putty-0.81.exe").write_bytes(b"MZ" + b"\0" * 200)
env = {
    "DATABASE_PATH": str(tmp / "p.sqlite3"),
    "COOKIE_SECURE": "false",
    "NOTIFY_ENABLED": "false",
    "BOOTSTRAP_ADMIN_USERNAME": "admin",
    "BOOTSTRAP_ADMIN_PASSWORD": PW,
}
# Seit 4.0.0 liegen API-Tokens in der Datenbank, nicht mehr in den Einstellungen.
add_api_token(Path(env["DATABASE_PATH"]), "t" * 40, client="fuzz")
NASTY = [
    "",
    " ",
    "0",
    "-1",
    "9" * 30,
    "٣",
    "²",
    chr(0xFF11) + chr(0xFF12),
    "1e9",
    "0x10",
    "a" * 3000,
    "%",
    "'\"",
    "<script>alert(1)</script>",
    "../../x",
    "\U0001f600",
    "1,2",
    "1-",
    "-",
    "65536",
    "0.0.0.0/0",
    "::",
    "[",
    "\\\\x\\y",
    "a\nb",
    "true",
    "{{7*7}}",
    "%00",
    "1;2",
    chr(0x202E),
    "+1",
    "10.0.0.1/33",
    "2026-13-45",
    "null",
]


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.forms, self._form = [], [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        elif tag == "form":
            self._form = {
                "action": a.get("action") or "",
                "method": (a.get("method") or "get").lower(),
                "fields": {},
                "file": None,
                "id": a.get("id"),
            }
            self.forms.append(self._form)
        elif tag in ("input", "select", "textarea", "button") and a.get("name"):
            target = self._form
            if a.get("form"):
                target = next((f for f in self.forms if f["id"] == a["form"]), target)
            if target is None:
                return
            if a.get("type") == "file":
                target["file"] = a["name"]
            elif (
                a.get("type") in ("checkbox", "radio")
                and "checked" not in a
                and a["name"] in target["fields"]
            ):
                pass
            else:
                target["fields"].setdefault(a["name"], a.get("value") or "")

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None


findings = collections.OrderedDict()
count = collections.Counter()


def send(client, method, url, **kw):
    count[method] += 1
    try:
        r = client.request(method, url, follow_redirects=False, **kw)
    except Exception as exc:
        tb = [f for f in traceback.extract_tb(exc.__traceback__) if "infraportal" in f.filename]
        where = f"{tb[-1].filename.split('infraportal')[-1]}:{tb[-1].lineno}" if tb else "?"
        key = (type(exc).__name__, where)
        findings.setdefault(key, (method, url[:110], str(kw.get("data", ""))[:160], str(exc)[:120]))
        return None
    if r.status_code >= 500:
        findings.setdefault(
            ("HTTP", str(r.status_code), url.split("?")[0]),
            (method, url[:110], str(kw.get("data", ""))[:160], ""),
        )
    return r


host = PortalHost(env, channels=[], start_scheduler=False)
with TestClient(host, base_url="https://portal.example.test") as c:
    page = c.get("/login")
    tok = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    assert (
        c.post(
            "/login",
            data={"username": "admin", "password": PW, "csrf_token": tok},
            follow_redirects=False,
        ).status_code
        == 303
    )
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/account").text).group(1)

    # --- Bestand anlegen ---
    auth = {"Authorization": "Bearer " + "t" * 40}
    print("report:", c.post("/api/v1/systems/report", json=report(), headers=auth).status_code)
    print(
        "report2:",
        c.post(
            "/api/v1/systems/report",
            json=report(name="db01", fqdn="db01.firma.example"),
            headers=auth,
        ).status_code,
    )
    SoftwareRepository(Database(Path(env["DATABASE_PATH"]))).add_product(
        "PuTTY",
        str(share / "putty"),
        now=__import__("datetime").datetime.now(__import__("datetime").UTC),
    )
    form = c.get("/systems/servers/new")
    p = Page()
    p.feed(form.text)
    f = next(
        x
        for x in p.forms
        if x["method"] == "post" and "servers/new" in (x["action"] or "servers/new")
    )
    data = dict(f["fields"])
    data.update(
        {"name": "fw01.firma.example", "ip_address": "10.0.10.5", "network": "10.0.10.0/24"}
    )
    r = c.post("/systems/servers/new", data=data, follow_redirects=False)
    print("server:", r.status_code, r.headers.get("location"), sorted(f["fields"]))
    bundle = make_bundle()
    pem = bundle.leaf_pem
    print("bundle:", [a for a in dir(bundle) if not a.startswith("_")])
    if pem:
        r = c.post(
            "/certmanager/certificates/preview",
            data={"csrf_token": csrf},
            files={"file": ("cert.pem", pem, "application/octet-stream")},
            follow_redirects=False,
        )
        print("cert preview:", r.status_code, r.headers.get("location"))
        loc = r.headers.get("location", "")
        if loc.startswith("/uploads/"):
            rp = c.get("/certmanager" + loc)
            pp = Page()
            pp.feed(rp.text)
            ff = next(x for x in pp.forms if x["method"] == "post")
            print(
                "cert confirm:",
                c.post("/certmanager" + loc, data=ff["fields"], follow_redirects=False).status_code,
            )
    for sid in (1, 2, 3):
        pg = c.get(f"/firewall/servers/{sid}/rules/edit")
        if pg.status_code == 200:
            d = {
                "rule-0-server_role": "destination",
                "rule-0-peer": "10.0.20.0/24",
                "rule-0-protocol": "tcp",
                "rule-0-ports": "443",
                "rule-0-tenants": "",
                "rule-0-ticket_reference": "",
                "rule-0-form_url": "",
                "rule-0-description": "",
                "csrf_token": csrf,
            }
            print(
                "rule:",
                sid,
                c.post(
                    f"/firewall/servers/{sid}/rules/edit", data=d, follow_redirects=False
                ).status_code,
            )
            break

    # --- abgrasen ---
    todo, pages, forms = ["/"], {}, {}
    while todo and len(pages) < 400:
        url = todo.pop(0)
        if url in pages:
            continue
        r = send(c, "GET", url)
        pages[url] = r.status_code if r is not None else None
        if r is None or "text/html" not in r.headers.get("content-type", ""):
            if r is not None and r.status_code in (303, 307, 308):
                nxt = r.headers["location"]
                if nxt.startswith("/") and nxt not in pages:
                    todo.append(nxt)
            continue
        p = Page()
        p.feed(r.text)
        base = urlsplit(url)
        for href in p.links:
            if href.startswith(("http", "mailto", "#", "javascript")):
                continue
            if href.startswith("?"):
                href = base.path + href
            elif not href.startswith("/"):
                href = base.path.rsplit("/", 1)[0] + "/" + href
            href = href.split("#")[0]
            if "/static/" in href or href in pages or href in todo:
                continue
            todo.append(href)
        for f in p.forms:
            action = f["action"] or base.path
            if action.startswith("?"):
                action = base.path + action
            elif not action.startswith("/"):
                action = base.path.rsplit("/", 1)[0] + "/" + action
            key = (f["method"], action.split("?")[0], tuple(sorted(f["fields"])))
            forms.setdefault(key, (action, f))
    print("Seiten:", len(pages), flush=True)
    print(
        "Seiten:",
        len(pages),
        "Formulare:",
        len(forms),
        "Status:",
        collections.Counter(pages.values()),
    )

    # --- Adressen: Parameter und Ziffern im Pfad ---
    GET_NASTY = [
        "",
        "-1",
        "9" * 30,
        chr(0x663),
        chr(0xB2),
        "1e9",
        "a" * 3000,
        "%",
        chr(39) + chr(34),
        "<script>alert(1)</script>",
        chr(0x1F600),
        "%00",
        "{{7*7}}",
        "a" + chr(10) + "b",
    ]
    shapes = {}
    for url in list(pages):
        shapes.setdefault(
            re.sub(r"[0-9]+", "N", urlsplit(url).path)
            + "?"
            + "&".join(sorted(k for k, _ in parse_qsl(urlsplit(url).query))),
            url,
        )
    print("Formen:", len(shapes), flush=True)
    for url in shapes.values():
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True)
        names = [k for k, _ in query] + ["page", "q", "sort", "dir", "msg", "app", "tab"]
        for name in dict.fromkeys(names):
            for value in GET_NASTY:
                q = [(k, v) for k, v in query if k != name] + [(name, value)]
                send(c, "GET", parts.path + "?" + urlencode(q))
        if re.search(r"/\d+(/|$)", parts.path):
            for value in ("0", "-1", "9" * 30, "٣", "²", "1e9", "%00", "abc", "1.5", "+1", " 1"):
                send(c, "GET", re.sub(r"/\d+(?=/|$)", "/" + value, parts.path, count=1))
    print("GET gesendet:", count["GET"], "Funde bisher:", len(findings), flush=True)

    # --- Formulare: je Feld ein Störwert, die übrigen wie auf der Seite ---
    skip = (
        "/logout",
        "/admin/users/delete",
        "/account/password",
        "/sessions/end",
        "/admin/users/disable",
        "/admin/users/role",
        "/admin/users/password",
        "env-reload",
    )
    order = sorted(forms.items(), key=lambda kv: ("delete" in kv[0][1], kv[0][1]))
    for (method, path, _), (action, f) in order:
        if any(s in path for s in skip):
            continue
        fields = dict(f["fields"])
        for name in [*list(fields), "__neu__"]:
            if name == "csrf_token":
                continue
            for value in NASTY:
                data = dict(fields)
                data[name] = value
                if method == "post":
                    kw = {"data": data}
                    if f["file"]:
                        kw["files"] = {f["file"]: ("x.xml", b"<a/>", "application/octet-stream")}
                    send(c, "POST", action, **kw)
                else:
                    send(c, "GET", action.split("?")[0] + "?" + urlencode(data))
    print("POST gesendet:", count["POST"], "GET gesamt:", count["GET"])
    # API mit Störwerten
    for path in (
        "/api/v1/systems",
        "/api/v1/firewall/servers",
        "/api/v1/software/products",
        "/api/v1/software/updates",
        "/api/v1/certmanager/certificates",
        "/api/v1/certmanager/monitoring",
        "/api/v1/adperm/orders",
    ):
        for name in (
            "page",
            "limit",
            "offset",
            "q",
            "since",
            "days",
            "status",
            "name",
            "server",
            "format",
        ):
            for value in NASTY:
                send(c, "GET", path + "?" + urlencode({name: value}), headers=auth)
    for value in NASTY:
        send(
            c,
            "POST",
            "/api/v1/suggestions/team",
            content=value.encode("utf-8", "replace"),
            headers=auth,
        )
        send(c, "POST", f"/api/v1/firewall/servers/{value}/rules/1/ticket", headers=auth)
        for field in ("name", "fqdn", "os", "addresses", "software"):
            send(c, "POST", "/api/v1/systems/report", json=report(**{field: value}), headers=auth)

print("\nFunde:", len(findings))
for key, (method, url, data, msg) in findings.items():
    print(
        "FUND",
        key,
        method,
        url.encode("ascii", "backslashreplace").decode(),
        "|",
        data.encode("ascii", "backslashreplace").decode(),
        "|",
        msg,
    )
