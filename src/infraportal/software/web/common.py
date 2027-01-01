"""Software: Konstanten und Hilfsfunktionen der Oberfläche."""

from __future__ import annotations

import logging
from pathlib import Path

from ... import teamscope
from ...config import SOFTWARE_APP
from ...team_term import Titles
from ..config import is_local, is_unc, normalize_folder
from ..repository import MAX_FOLDER, MAX_NAME, Product

logger = logging.getLogger("infraportal.software.web")


PREFIX = f"/{SOFTWARE_APP}"


_PACKAGE_DIR = Path(__file__).parent.parent


_MAX_BODY_BYTES = 16 * 1024


PAGE_SIZE = 200


def standard_locked(product: Product) -> bool:
    """Standard-Software (Produkt ohne Sachgebiet, seit 3.46.0) sehen und installieren alle; ändern
    (Name, Sachgebiet, Zuordnung, Parameter, Löschen) nur Benutzer ohne Einschränkung."""
    return not product.team and teamscope.current() is not None


def team_required() -> bool:
    """Eingeschränkte geben ein eigenes Sachgebiet an; sonst ist es frei (leer = Standard)."""
    return teamscope.current() is not None


_FLASH = {
    "added": ("success", "Das Produkt wurde angelegt und eingelesen."),
    "saved": ("success", "Das Produkt wurde gespeichert."),
    "bulk_saved": ("success", "Sammeländerung gespeichert."),
    "deleted": ("success", "Das Produkt wurde gelöscht."),
    "rule": ("success", "Die Zuordnung wurde gespeichert."),
    "rule_reset": ("success", "Die Zuordnung wurde zurückgesetzt."),
    "scanned": ("success", "Der Ordner wurde eingelesen."),
    "scan_failed": ("error", "Der Ordner ließ sich nicht lesen. Der Grund steht beim Produkt."),
    "run_started": ("success", "Alle Ordner werden im Hintergrund eingelesen."),
    "run_busy": ("info", "Es läuft schon ein Einlesen."),
    "edit_conflict": (
        "error",
        "Nicht gespeichert: inzwischen geändert. Die Seite zeigt den aktuellen Stand.",
    ),
    "args": ("success", "Die Parameter der Installation wurden gespeichert."),
    "required": ("success", "Das Soll wurde gespeichert."),
    "required_invalid": ("error", "Das Soll wurde nicht gespeichert. Der Grund steht am Formular."),
    "args_invalid": (
        "error",
        "Die Parameter wurden nicht gespeichert: höchstens 500 Zeichen in einer Zeile.",
    ),
}


def rule_values(product: Product) -> dict[str, str]:
    """Die Zuordnungsregel, wie ihr Formular sie zeigt."""
    return {
        "key": product.match_key,
        "name": product.match_name,
        "publisher": product.match_publisher,
    }


def args_values(product: Product) -> dict[str, str]:
    """Die Parameter der Installation, wie ihr Formular sie zeigt."""
    return {"args": product.install_args}


def required_values(product: Product) -> dict[str, str]:
    """Das Soll, wie sein Formular es zeigt."""
    return {
        "every": "1" if product.required_all else "",
        "teams": ", ".join(product.required_teams),
        "products": ", ".join(product.required_products),
    }


FIELD_TITLES = Titles({"name": "Name", "folder": "Ordner", "team": "{TERM.one}"})


def check_folder(raw: str) -> str:
    folder = normalize_folder(raw)
    if not folder:
        raise ValueError("Bitte den Ordner angeben.")
    if len(folder) > MAX_FOLDER:
        raise ValueError(f"Höchstens {MAX_FOLDER} Zeichen.")
    if not is_unc(folder) and not is_local(folder):
        raise ValueError(r"Als \\server\freigabe\ordner oder absoluter lokaler Pfad.")
    if any(part in {".", ".."} for part in folder.replace("\\", "/").split("/")):
        raise ValueError("Ohne „.“ und „..“ im Pfad.")
    return folder


def check_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise ValueError("Bitte einen Namen angeben.")
    if len(name) > MAX_NAME:
        raise ValueError(f"Höchstens {MAX_NAME} Zeichen.")
    return name
