"""Text sicher in ein PowerShell-Skript einsetzen.

Bis 3.70.x in ``software/deploy.py`` (``_ps``); auch die Inventarisierung nutzt es (Ordner als
Argumente, seit 2.11.0).
"""

from __future__ import annotations

PS_QUOTES = "'" + "".join(chr(code) for code in (0x2018, 0x2019, 0x201A, 0x201B))
"""PowerShell beendet ein einfach quotiertes Literal auch an den typografischen Zeichen."""


def ps_literal(text: str) -> str:
    """Text als einfach quotiertes PowerShell-Literal.

    Verdoppelt jedes Zeichen, das PowerShell als einfaches Anführungszeichen liest, wie
    ``CodeGeneration.EscapeSingleQuotedStringContent``. Bis 2.6.3 nur das ASCII-Zeichen: Ein
    typografisches in den Parametern oder im Dateinamen beendete das Literal, der Rest lief
    als PowerShell.
    """
    return "'" + "".join(char * 2 if char in PS_QUOTES else char for char in text) + "'"
