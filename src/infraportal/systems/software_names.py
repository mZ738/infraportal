"""Namen installierter Anwendungen ohne die Version, die manche Installer hineinschreiben.

Zwei Sichten auf dieselbe Regel: Die Anwendung Software sucht mit dem Anfang des Namens nach
weiteren Fassungen (:func:`name_prefix`); der Vergleich zweier Server braucht auch, was hinter der
Version steht (:func:`without_version`), sonst fielen „(x64)“ und „(x86)“ zusammen.
"""

from __future__ import annotations

import re

_VERSION = r"\s+v?\d+(?:\.\d+)+"
_VERSION_AND_REST = re.compile(_VERSION + r".*$")
_VERSION_ONLY = re.compile(_VERSION + r"[^\s)]*")
_TRAILING = re.compile(r"[\s(\[\-:," + chr(0x2013) + "]+$")  # auch Gedankenstrich


def name_prefix(display_name: str) -> str:
    """Anzeigename ohne Version und Rest: „PuTTY release 0.83 (64-bit)“ → „PuTTY release“."""
    cut = _VERSION_AND_REST.sub("", display_name)
    return _TRAILING.sub("", cut).strip() or display_name.strip()


def without_version(display_name: str) -> str:
    """Nur die Version fällt weg: „7-Zip 26.06 (x64)“ → „7-Zip (x64)“.

    Eine Version ist eine Zahl mit Punkt hinter einem Leerzeichen; „Java 8 Update 401“ und der
    Name eines Linux-Pakets bleiben, wie sie sind."""
    cut = _VERSION_ONLY.sub("", display_name)
    return _TRAILING.sub("", cut).strip() or display_name.strip()
