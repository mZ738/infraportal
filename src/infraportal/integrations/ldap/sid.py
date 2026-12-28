"""SIDs aus dem AD in Textform (S-1-5-21-…).

ldap3 liest ohne Schema (``get_info=NONE``) ``objectSid`` als Binärwert. Bis 1.20.0 wurde daraus
mit ``str()`` der Text ``b'\\x01\\x05…'`` und so gespeichert. Die Anmeldung fiel nicht auf, weil
Konto und Gruppenmitglieder gleich falsch umgewandelt wurden; erst die Nachprüfung einer Sitzung,
die aus der gespeicherten SID einen LDAP-Filter baut, scheiterte (HTTP 500).

Ohne Abhängigkeit von ldap3, damit auch die Datenbank-Reparatur sie nutzen kann.
"""

from __future__ import annotations

import ast
import re

_SID = re.compile(r"^S-1-(\d+)((?:-\d+)+)$")


def sid_text(value: object) -> str:
    """SID in Textform, oder "" wenn der Wert keine SID ist.

    Nimmt den Binärwert aus dem AD, eine fertige Textform oder die bis 1.20.0 gespeicherte
    Form ``b'\\x01…'`` (``str()`` eines Binärwerts).
    """
    if isinstance(value, str):
        if _SID.match(value):
            return value
        if not value.startswith(("b'", 'b"')):
            return ""
        try:
            value = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return ""
    if not isinstance(value, bytes | bytearray):
        return ""
    raw = bytes(value)
    if len(raw) < 8 or raw[0] != 1 or len(raw) != 8 + 4 * raw[1]:
        return ""
    authority = int.from_bytes(raw[2:8], "big")
    subs = [int.from_bytes(raw[8 + 4 * i : 12 + 4 * i], "little") for i in range(raw[1])]
    return f"S-1-{authority}" + "".join(f"-{sub}" for sub in subs)


def entry_sid(entry: object) -> str:
    """objectSid eines ldap3-Eintrags in Textform, immer aus dem Rohwert gelesen."""
    raw = getattr(entry, "entry_raw_attributes", {}).get("objectSid") or []
    return sid_text(raw[0]) if raw else ""
