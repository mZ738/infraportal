# Fremde Bestandteile

Die vollständige Liste aller mitgelieferten Software mit Version, Lizenz, Zweck und Quelle,
auch der Python-Pakete, steht in [software-liste.md](software-liste.md) (seit 3.58.0;
im Betriebshandbuch der Anhang „Softwareliste“). Diese Datei hält die Lizenztexte und
Pflichtangaben.

## Programme im Monitoring-Bündel

Das Windows-Paket enthält die offiziellen Windows-Programme unverändert (Version und SHA-256:
`deploy/monitoring-bundle.json`); das Docker-Compose zieht die offiziellen Images. Jedes Programm
bringt seine Lizenz im eigenen Ordner unter `monitoring\` mit.

| Programm | Lizenz | Quellcode |
|---|---|---|
| Prometheus, Alertmanager, Blackbox Exporter | Apache License 2.0 | github.com/prometheus |
| Grafana OSS (seit 3.38.0) | GNU Affero General Public License v3 | [github.com/grafana/grafana](https://github.com/grafana/grafana), Tag `v<Version>`; im Paket steht der genaue Verweis in `monitoring\grafana\QUELLCODE.txt` |

Grafana wird nicht verändert und nur neben dem Portal ausgeliefert. Die AGPLv3 sagt dazu in
Abschnitt 5: „Inclusion of a covered work in an aggregate does not cause this License to apply to
the other parts of the aggregate.“ Grafana Labs: „Unmodified distributions are not affected“
([Q&A zur Lizenzänderung](https://grafana.com/blog/2021/04/20/qa-with-our-ceo-on-relicensing/)).
Für das Mitliefern verlangt Abschnitt 6 d, neben dem Programm zu sagen, wo der Quellcode liegt;
das tut `QUELLCODE.txt`. Keine Rechtsberatung: Wer das Paket weitergibt, prüft das selbst.

## Texterkennung: tesserocr, Tesseract, Leptonica und Sprachdaten

Die Anwendung Dokumentation erkennt Text in Fotos mit der Python-Bibliothek
[tesserocr](https://github.com/sirfz/tesserocr) (Version und Prüfsummen:
`deploy/texterkennung/requirements.txt`). Sie kommt unverändert als fertiges Wheel von PyPI
und enthält Tesseract, Leptonica und weitere Bibliotheken als DLL bzw. `.so`, kein Programm.
Im Windows-Paket liegt alles im Ordner `texterkennung\`, den `install.ps1 -SkipOcr` weglässt
und entfernt; im Docker-Image liegt die Bibliothek in `/opt/venv`, die Sprachdaten in
`/opt/tessdata`. Stand der Angaben: tesserocr 2.13.0, aus den Wheels für Python 3.15
ausgelesen am 2026-12-27.

| Bestandteil | Lizenz | Quelle |
|---|---|---|
| tesserocr | MIT, „Copyright (c) 2015 Fayez Zouheiry“ | [sirfz/tesserocr](https://github.com/sirfz/tesserocr) |
| Tesseract OCR 5.5.4 | Apache License 2.0 | [tesseract-ocr/tesseract](https://github.com/tesseract-ocr/tesseract) |
| Leptonica (Windows: 1.87.0) | BSD, zwei Klauseln; Text unten | [DanBloomberg/leptonica](https://github.com/DanBloomberg/leptonica) |
| Sprachdaten `deu.traineddata` aus tessdata_best 4.1.0 | Apache License 2.0 | [tesseract-ocr/tessdata_best](https://github.com/tesseract-ocr/tessdata_best); SHA-256 in `deploy/tessdata.json` |

Lizenztext der Apache License 2.0: <https://www.apache.org/licenses/LICENSE-2.0>; im
Windows-Paket liegt er unter
`texterkennung\tesserocr-<Version>.dist-info\licenses\.wheel-licenses\tesseract\`.

### Leptonica

Copyright (C) 2001-2020 Leptonica. All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted
provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of
   conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of
   conditions and the following disclaimer in the documentation and/or other materials provided
   with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS ``AS IS'' AND ANY EXPRESS OR
IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND
FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL ANY CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT
NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR
BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

### Bibliotheken im Windows-Wheel

Das Wheel `tesserocr-2.13.0-cp315-cp315-win_amd64.whl` enthält im Ordner `tesserocr.libs`
28 DLLs und keine ausführbare Datei. Die Lizenztexte liegen dem Wheel bei und damit im Paket:
`texterkennung\tesserocr-<Version>.dist-info\licenses\.wheel-licenses\<Ordner>`. Die Spalte
„Lizenz“ nennt, was die beiliegende Datei sagt. Die Dateinamen tragen im Wheel zusätzlich
eine Prüfsumme (`zlib-f4f2….dll`).

| DLL | Bibliothek | Lizenz laut beiliegender Datei | Ordner der Lizenz |
|---|---|---|---|
| `tesseract55` | Tesseract OCR 5.5.4 | Apache License 2.0 | `tesseract` |
| `leptonica-1.87.0` | Leptonica 1.87.0 | BSD, zwei Klauseln | `leptonica` |
| `libpng16` | libpng | PNG Reference Library License version 2 | `libpng` |
| `jpeg8` | libjpeg-turbo | IJG-Lizenz und BSD-artige Lizenz | `libjpeg-turbo` |
| `tiff` | LibTIFF | LibTIFF license | `libtiff` |
| `libwebp`, `libwebpmux`, `libsharpyuv` | libwebp | BSD-artig, Copyright Google Inc. | `libwebp-base` |
| `gif-7` | giflib | MIT | `giflib` |
| `openjp2` | OpenJPEG | BSD, zwei Klauseln | `openjpeg` |
| `Lerc` | LERC | Apache License 2.0 | `lerc` |
| `zlib` | zlib | zlib-Lizenz | `libzlib` |
| `libbz2` | bzip2 | bzip2-Lizenz (BSD-artig) | `bzip2` |
| `liblzma` | XZ Utils (liblzma) | 0BSD | `liblzma` |
| `zstd` | Zstandard | BSD-Lizenz | `zstd` |
| `lz4` | LZ4 | BSD-artig, Copyright Yann Collet | `lz4-c` |
| `deflate` | libdeflate | MIT | `libdeflate` |
| `archive` | libarchive | BSD-artig, Copyright Tim Kientzle | `libarchive` |
| `icuuc78`, `icudt78` | ICU 78 | Unicode License V3 | `icu` |
| `libxml2` | libxml2 | MIT | `libxml2` |
| `iconv`, `charset` | GNU libiconv | GNU Lesser General Public License 2.1 | `libiconv` |
| `libcurl` | curl | curl-Lizenz (MIT-artig) | `libcurl` |
| `libcrypto-3-x64` | OpenSSL 3 | Apache License 2.0 | `openssl` |
| `libssh2` | libssh2 | BSD-artig | `libssh2` |
| `psl-5` | libpsl | MIT | `libpsl` |
| `msvcp140` | C++-Laufzeit von Microsoft Visual C++ | Lizenzbedingungen von Microsoft | `vc14_runtime` |

Zu GNU libiconv (LGPL 2.1): Die Bibliothek liegt unverändert als eigene DLL bei und lässt sich
durch eine andere Fassung ersetzen. Quellcode: <https://www.gnu.org/software/libiconv/>.
libcurl, OpenSSL und libssh2 sind Abhängigkeiten der mitgelieferten Bibliotheken; das Portal
übergibt der Texterkennung nur lokale Dateien und ruft damit keine Adresse im Netz auf.

### Bibliotheken im Linux-Wheel (Docker-Image)

Das Wheel für Linux (`manylinux_2_28`, x86_64) enthält im Ordner `tesserocr.libs` acht
Bibliotheken: `libtesseract` 5.5.4, `libleptonica`, `libpng16`, `libjpeg`, `libtiff`,
`libwebp`, `libwebpmux` und `libjbig`. Die Liste im Wheel (`sboms/auditwheel.cdx.json`) nennt
als Herkunft die Pakete `libpng 1.6.34`, `libjpeg-turbo 1.5.3`, `libtiff 4.0.9`,
`libwebp 1.0.0` und `jbigkit-libs 2.1` aus AlmaLinux 8 (Kennung `el8`). Dem
Linux-Wheel liegt nur der Lizenztext von tesserocr bei; für die übrigen gelten die Lizenzen der
Tabelle oben. `libjbig` (JBIG-KIT) steht laut seinem Urheber unter der GNU General Public
License; es liegt unverändert bei und wird nur von `libtiff` geladen. Quellcode:
<https://www.cl.cam.ac.uk/~mgk25/jbigkit/>. Keine Rechtsberatung: Wer das Image weitergibt,
prüft das selbst.

### Programm Tesseract im Docker-Image

Das Docker-Image installiert zusätzlich die Debian-Pakete `tesseract-ocr` und
`tesseract-ocr-deu` (Apache License 2.0), unverändert. Das Portal ruft das Programm nur für
Bilder auf, die die Bibliothek nicht öffnen kann.

### Frühere Stände

Das Windows-Paket enthielt von 3.58.0 bis 4.11.1
keine Texterkennung; die Pakete 3.55.0 bis 3.57.0 enthielten den Installer der UB Mannheim und
die deutschen Sprachdaten aus
[tesseract-ocr/tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast).

## PowerShell im Docker-Image

Das Docker-Image enthält seit 3.64.0 PowerShell für Linux (LTS-Linie; offizielles Archiv von
GitHub, Version und Prüfsumme in `deploy/pwsh.json`), unverändert unter `/opt/microsoft/powershell`. Das
Portal nutzt davon nur den Parser für die Syntaxprüfung im Editor der Anwendung Git. Lizenz: MIT,
„Copyright (c) Microsoft Corporation.“; Lizenztext wie unten bei CodeMirror, Quelle:
[PowerShell/PowerShell](https://github.com/PowerShell/PowerShell/blob/master/LICENSE.txt). Die
Hinweise zu mitgelieferten Bibliotheken von .NET stehen im Image in
`/opt/microsoft/powershell/ThirdPartyNotices.txt`.

Dazu liegt das Modul PSScriptAnalyzer (Version und Prüfsumme in
`deploy/psscriptanalyzer.json`, Paket der PowerShell Gallery) im Docker-Image unter
`/opt/microsoft/powershell/Modules/PSScriptAnalyzer` und im Windows-Paket unter
`powershell-module\PSScriptAnalyzer`; die Dateien sind unverändert, nur der Ordner
`compatibility_profiles` fehlt. Das Portal nutzt es für die Hinweise im
Editor der Anwendung Git. Lizenz: MIT, „Copyright (c) Microsoft Corporation.“, Quelle:
[PowerShell/PSScriptAnalyzer](https://github.com/PowerShell/PSScriptAnalyzer), Lizenztext auch im Modulordner (`LICENSE`);
die Hinweise zu mitgelieferten Bibliotheken stehen im Modulordner in `ThirdPartyNotices.txt`.

## draw.io

Windows-Paket (Ordner `drawio`) und Docker-Image (`/opt/drawio`) enthalten den Editor draw.io für
Zeichnungen in der Anwendung Dokumentation: unveränderte Dateien aus
[jgraph/drawio](https://github.com/jgraph/drawio), Version, Auswahl und Prüfsumme in
`deploy/drawio.json`. Lizenz: Apache License 2.0, „Copyright (c) 2020-2025, JGraph Holdings Ltd;
Copyright (c) 2020-2025, draw.io AG“; der Lizenztext liegt im Ordner als `LICENSE`.

Für die Symbolbibliotheken gilt zusätzlich die `LICENSE` in den Ordnern `img`, `shapes` und
`stencils`: Sie dürfen ohne schriftliche Erlaubnis nicht in Produkten von Atlassian oder für dessen
Marketplace verwendet werden. Fertige Zeichnungen sind davon ausgenommen. draw.io ist eine Marke
des Herstellers; das Portal ist nicht mit ihm verbunden.

## Schrift des Betriebshandbuchs

Das Betriebshandbuch (PDF, seit 3.58.0) ist in DejaVu Sans und DejaVu Sans Mono 2.37 gesetzt;
die benutzten Zeichen sind im PDF eingebettet. Die Schriften stehen unter der Lizenz von
Bitstream Vera, die Änderungen von DejaVu sind gemeinfrei. Lizenztext:
`deploy/handbuch/fonts/LICENSE-DejaVu.txt`.

## Symbole der Anwendungen

Die Symbole in `src/infraportal/templates/_icons.html` stammen aus zwei freien Sätzen oder sind
für das Portal gezeichnet.

| Anwendung | Symbol | Herkunft |
|---|---|---|
| Zertifikatsinventar | certificate (duotone) | Phosphor Icons |
| Firewall-Management | brick-wall-fire, Strichstärke angepasst und um eine helle Fläche ergänzt | Lucide |
| AD-Berechtigungen | users-three (duotone) | Phosphor Icons |
| Server / Systeme | hard-drives (duotone) | Phosphor Icons |
| Software | package (duotone) | Phosphor Icons |
| Monitoring | pulse (duotone) | Phosphor Icons |
| Schwachstellen | shield-warning (duotone) | Phosphor Icons |
| SAP | Schriftzug „S/4“ im Rahmen | eigene Zeichnung für dieses Projekt |
| AD-Vergleich (seit 3.20.0) | Person mit Lupe | eigene Zeichnung für dieses Projekt |
| Tickets | list-checks (duotone) | Phosphor Icons |
| Ticket-Übersicht (seit 3.23.0) | hourglass-medium (duotone) | Phosphor Icons |
| AD-Gruppen-Wächter (seit 3.25.0) | user-switch (duotone) | Phosphor Icons |
| Berichte (seit 3.30.0, vorher im Menü „Mehr“) | chart-line-up (duotone) | Phosphor Icons |
| Automic (seit 3.40.0) | clock-countdown (duotone) | Phosphor Icons |
| Lizenzen und Zugänge (seit 3.41.0) | key (duotone) | Phosphor Icons |
| Aufgaben (seit 3.47.0) | check-square-offset (duotone) | Phosphor Icons |
| Dokumentation (seit 3.52.0) | book-open-text (duotone) | Phosphor Icons |
| Git (seit 3.53.0) | git-merge (duotone) | Phosphor Icons |
| SAP Package Bereitstellung (seit 4.1.0) | farbiger Paketstapel | eigene Zeichnung für dieses Projekt |
| Vorgabe für weitere Anwendungen | squares-four (duotone) | Phosphor Icons |
| Glocke der Benachrichtigungen (seit 3.44.0) | bell (duotone), bell (fill), seit 3.47.0 bell-slash (duotone) für „erhält keine Benachrichtigung“ | Phosphor Icons |
| Wiederkehrende Aufgaben (seit 3.47.0) | repeat (duotone) | Phosphor Icons |
| Kalender in der Leiste des Portals | calendar-dots (duotone) | Phosphor Icons |
| Menü „Mehr“ und Seitenleiste der Verwaltung (seit 3.18.0) | list-plus, gear, code, info, user-list, key, clock-user, clock-counter-clockwise, sliders-horizontal, squares-four, seit 3.19.0 lock-key, plugs-connected, wrench, seit 3.27.0 chart-line-up (duotone) | Phosphor Icons |

### Phosphor Icons (`@phosphor-icons/core` 2.1.1)

MIT License

Copyright (c) 2023 Phosphor Icons

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT
OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

### Lucide (`lucide-static` 1.82.0)

ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT).
All other copyright (c) for Lucide are held by Lucide Contributors 2022.

Permission to use, copy, modify, and/or distribute this software for any purpose with or without
fee is hereby granted, provided that the above copyright notice and this permission notice appear
in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS
SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE
AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT,
NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE
OF THIS SOFTWARE.

## Editor der Dokumentation

Der formatierte Editor (`src/infraportal/docs/static/wysiwyg.js`, seit 3.61.0) lädt fremde
JavaScript-Module aus `src/infraportal/docs/static/vendor/`. Sie stammen unverändert aus der
npm-Registry; geändert sind nur die Importe, die auf die Nachbardatei zeigen. Versionen und
Prüfsummen: `deploy/editor-vendor.json`, geprüft von `deploy/editor_vendor.py --check`.

### ProseMirror

`orderedmap`, `w3c-keyname`, `rope-sequence`, `prosemirror-model`, `prosemirror-transform`, `prosemirror-state`, `prosemirror-view`, `prosemirror-keymap`, `prosemirror-commands`, `prosemirror-history`, `prosemirror-inputrules`, `prosemirror-schema-list`, `prosemirror-tables`, `prosemirror-gapcursor`, `prosemirror-dropcursor`, `prosemirror-markdown` (Versionen in `deploy/editor-vendor.json`)

MIT License

Copyright (C) 2015-2017 by Marijn Haverbeke and others

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT
OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

### markdown-it (`markdown-it`, Version in `deploy/editor-vendor.json`)

MIT License

Copyright (c) 2014 Vitaly Puzrin, Alex Kocharin.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT
OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## Code-Editor der Anwendung Git

Der Code-Editor (`src/infraportal/git/static/code-editor.js`, seit 3.64.0) lädt fremde
JavaScript-Module aus `src/infraportal/git/static/vendor/`. Sie stammen unverändert aus der
npm-Registry; geändert sind nur die Importe, die auf die Nachbardatei zeigen. Versionen und
Prüfsummen: `deploy/codeeditor-vendor.json`, geprüft von `deploy/editor_vendor.py --check`.

### CodeMirror

`@codemirror/state`, `@codemirror/view`, `@codemirror/commands`, `@codemirror/language`, `@codemirror/search`, `@codemirror/lint`, `@codemirror/streamparser`, `@codemirror/legacy-modes` (Dateien `mode/simple-mode`, `yaml`, `powershell`, `xml`, `toml`, `properties`, `sql`, `shell`), `@lezer/common`, `@lezer/highlight`, `style-mod`, `crelt`, `w3c-keyname`, `@marijn/find-cluster-break` (Versionen in `deploy/codeeditor-vendor.json`)

MIT License

Copyright (C) 2018-2021 by Marijn Haverbeke <marijn@haverbeke.berlin> and others
(`@codemirror/*`); Copyright (C) 2018 by Marijn Haverbeke <marijn@haverbeke.berlin> and others
(`@lezer/common`, `@lezer/highlight`, `style-mod`); Copyright (C) 2016 by Marijn Haverbeke
<marijn@haverbeke.berlin> and others (`w3c-keyname`); Copyright (C) 2020 by Marijn Haverbeke
<marijn@haverbeke.berlin> (`crelt`); Copyright (C) 2024 by Marijn Haverbeke
<marijn@haverbeke.berlin> (`@marijn/find-cluster-break`)

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT
OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
