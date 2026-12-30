# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Build aus dem Repo-Root: docker build -f deploy/docker/Dockerfile .

# SQLite aus dem Quellcode: Debian liefert 3.46. Version und Prüfsumme: deploy/sqlite.json
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS sqlite
ENV PIP_NO_CACHE_DIR=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev
WORKDIR /sqlite
COPY deploy/sqlite.json deploy/fetch_sqlite.py ./
RUN python fetch_sqlite.py amalgamation src \
 && gcc -O2 -fPIC -shared -DSQLITE_THREADSAFE=1 -Wl,-soname,libsqlite3.so.0 \
      -o libsqlite3.so.0 src/sqlite3.c -lm -ldl -lpthread

# PowerShell (seit 3.64.0): nur der Parser für die Syntaxprüfung im Editor der Anwendung Git.
# Version und Prüfsumme: deploy/pwsh.json. Seit 3.69.0 dazu das Modul PSScriptAnalyzer
# (deploy/psscriptanalyzer.json) für die Hinweise im Editor.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS pwsh
WORKDIR /pwsh
COPY deploy/pwsh.json deploy/psscriptanalyzer.json deploy/fetch_pwsh.py ./
RUN python fetch_pwsh.py /opt/microsoft/powershell

FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --require-hashes -r requirements.txt
# Texterkennung der Anwendung Dokumentation: die Bibliothek tesserocr als fertiges Wheel (bringt
# Tesseract und Leptonica mit, nichts wird übersetzt) und die deutschen Sprachdaten aus
# tessdata_best. Versionen und Prüfsummen: deploy/texterkennung/requirements.txt und
# deploy/tessdata.json. Das Programm tesseract aus Debian bleibt als Rückfall im Image (unten).
COPY deploy/texterkennung/requirements.txt ./deploy/texterkennung/requirements.txt
COPY deploy/tessdata.json deploy/fetch_tessdata.py ./deploy/
RUN /opt/venv/bin/pip install --require-hashes --only-binary=:all: \
      -r deploy/texterkennung/requirements.txt \
 && /opt/venv/bin/python deploy/fetch_tessdata.py /opt/tessdata
# draw.io für Zeichnungen in der Dokumentation: nur Dateien für den Browser. Version, Auswahl und
# Prüfsumme: deploy/drawio.json.
COPY deploy/drawio.json deploy/fetch_drawio.py ./deploy/
RUN /opt/venv/bin/python deploy/fetch_drawio.py /opt/drawio
# LICENSE gehört dazu: Daraus entsteht die Lizenz in den Metadaten des Pakets (Seite Lizenzen).
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN /opt/venv/bin/pip install --no-deps .
# Herkunft für die Seite Info.
ARG BUILD_COMMIT=""
ARG BUILD_DATE=""
RUN /opt/venv/bin/python -c "import json, os, pathlib, infraportal; pathlib.Path(infraportal.__file__).with_name('_build.json').write_text(json.dumps({'commit': os.environ.get('BUILD_COMMIT', ''), 'date': os.environ.get('BUILD_DATE', '')}))"

# Betriebshandbuch (seit 3.58.0): entsteht aus der Doku dieses Stands und liegt danach im Paket
# (Seite Info). Die Werkzeuge dafür (deploy/handbuch/requirements.txt) bleiben in dieser Stufe.
COPY deploy/handbuch ./deploy/handbuch
RUN /opt/venv/bin/pip install --require-hashes --target /tmp/handbuch-tools \
      -r deploy/handbuch/requirements.txt
COPY deploy/handbuch.py deploy/handbuch_einstellungen.py ./deploy/
COPY deploy/docker/README.md ./deploy/docker/
COPY deploy/windows-iis/ANLEITUNG.md ./deploy/windows-iis/
COPY deploy/grafana/README.md ./deploy/grafana/
COPY docs ./docs
RUN PYTHONPATH=/tmp/handbuch-tools /opt/venv/bin/python deploy/handbuch.py \
      --output "$(/opt/venv/bin/python -c 'import infraportal, pathlib; print(pathlib.Path(infraportal.__file__).with_name("betriebshandbuch.pdf"))')"

RUN /opt/venv/bin/python -m pip uninstall -y pip

FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/data/portal.sqlite3 \
    TESSDATA_PREFIX=/opt/tessdata \
    DRAWIO_DIR=/opt/drawio \
    PORT=8080 \
    POWERSHELL_TELEMETRY_OPTOUT=1 \
    POWERSHELL_UPDATECHECK=Off \
    DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1
# Sicherheitskorrekturen von Debian, die das mit Digest festgelegte Basis-Image noch nicht
# enthält. pip bleibt nicht im laufenden Image: Gebraucht wird es dort nie, und seine
# eingebetteten Bibliotheken (urllib3, msgpack) meldet jeder Image-Scanner (etwa Trivy).
# Tesseract als Programm, mit den deutschen Sprachdaten: der Rückfall der Texterkennung für
# Bilder, die die Bibliothek nicht öffnen kann. Anlass ist GIF: Im Linux-Wheel von tesserocr
# 2.13.0 liegt keine GIF-Bibliothek, und in seiner Leptonica findet sich kein Aufruf einer
# solchen.
RUN apt-get update \
 && apt-get -y upgrade \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-deu \
 && rm -rf /var/lib/apt/lists/* \
 && /usr/local/bin/python -m pip uninstall -y --root-user-action=ignore pip
RUN groupadd --system --gid 10001 portal \
 && useradd --system --uid 10001 --gid portal --home-dir /nonexistent --shell /usr/sbin/nologin portal \
 && mkdir /data && chown portal:portal /data
COPY --from=build /opt/venv /opt/venv
COPY --from=build /opt/tessdata /opt/tessdata
COPY --from=build /opt/drawio /opt/drawio
COPY --from=pwsh /opt/microsoft/powershell /opt/microsoft/powershell
RUN ln -s /opt/microsoft/powershell/pwsh /usr/local/bin/pwsh \
 && pwsh -NoLogo -NoProfile -NonInteractive -Command '$PSVersionTable.PSVersion.ToString(); (Get-Module -ListAvailable PSScriptAnalyzer).Version.ToString()'
# Die SQLite aus Debian wird entfernt, damit es nur noch eine gibt.
COPY --from=sqlite /sqlite/libsqlite3.so.0 /usr/local/lib/libsqlite3.so.0
COPY deploy/sqlite.json /tmp/sqlite.json
RUN dpkg --purge --force-depends libsqlite3-0 \
 && ldconfig \
 && python -c "import json, sqlite3; want = json.load(open('/tmp/sqlite.json'))['version']; assert sqlite3.sqlite_version == want, sqlite3.sqlite_version; print('SQLite', sqlite3.sqlite_version)" \
 && rm /tmp/sqlite.json
# Texterkennung (docs/dokumentation.md, „Text aus Fotos“): Der Bau scheitert hier, wenn die
# Bibliothek im Image nicht lädt oder die Sprachdaten fehlen, statt dass sie im Betrieb still
# ausbleibt.
RUN python -c "from infraportal.docs import ocr; found = ocr.find_library('deu'); assert found is not None, 'tesserocr oder deu.traineddata fehlt'; print('Texterkennung:', ocr.describe(found))"
USER portal
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/healthz', timeout=3).status == 200 else 1)"]
ENTRYPOINT ["infraportal"]
CMD ["serve"]
