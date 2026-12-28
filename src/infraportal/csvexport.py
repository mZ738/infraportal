"""CSV-Export für alle Anwendungen (seit 1.43.0): ein Format, eine Stelle.

Excel-tauglich: UTF-8 mit BOM, Semikolon, CRLF. Zellen, die eine Tabellenkalkulation als Formel
lesen könnte, bekommen ein Apostroph voran (CSV-Injection, OWASP). Bis 1.42 hatte nur das
Firewall-Management dieses Format; der Export in Server / Systeme schrieb ohne BOM.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Sequence
from urllib.parse import quote

from fastapi.responses import Response

BOM = chr(0xFEFF)
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


def neutralize_cell(value: str) -> str:
    """Stellt potenziellen Formeln ein Apostroph voran, damit sie als Text gelten."""
    return "'" + value if value.startswith(_FORMULA_PREFIXES) else value


def render(header: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([neutralize_cell("" if cell is None else str(cell)) for cell in row])
    return BOM + buffer.getvalue()


def attachment(filename: str) -> dict[str, str]:
    """Kopfzeile für den Download; der Name enthält nur unkritische Zeichen."""
    safe = _SAFE_FILENAME.sub("_", filename).strip("._")[:120] or "export.csv"
    return {
        "Content-Disposition": f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(safe)}"
    }


def response(filename: str, header: Sequence[str], rows: Iterable[Sequence[object]]) -> Response:
    return Response(
        content=render(header, rows),
        media_type="text/csv; charset=utf-8",
        headers=attachment(filename),
    )
