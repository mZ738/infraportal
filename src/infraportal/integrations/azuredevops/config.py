"""Azure DevOps: gemeinsame Konfiguration der Anbindung (``AZDO_*``) und ihre Prüfungen."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

from ...env import ConfigError, env_int, env_str

MAX_WORK_ITEM_ID = 2**31 - 1
"""Nummern von Arbeitselementen sind 32-Bit-Ganzzahlen."""
_FIELD_NAME_MAX = 200
DEFAULT_WORK_ITEM_TYPE = "Task"
"""So heißt der Typ in den mitgelieferten Prozessen; auf einem deutschen Server „Aufgabe“."""
_REQUIRED_KEYS = ("AZDO_URL", "AZDO_PAT")


@dataclass(frozen=True)
class AzureDevOpsConfig:
    url: str
    """Adresse der Sammlung bzw. Organisation, ohne Projekt und ohne abschließenden Schrägstrich."""
    pat: str = field(repr=False)
    work_item_type: str = DEFAULT_WORK_ITEM_TYPE
    api_version: str = "7.0"
    description_field: str = "System.Description"
    due_date_field: str = ""
    """Leer: das Ticket bekommt kein Fälligkeitsdatum."""
    tenant_field: str = ""
    """Leer: kein Mandantenfeld."""
    tenant: str | None = None
    fixed_fields: tuple[tuple[str, str], ...] = ()
    """Weitere Felder mit festem Wert, z. B. ein Pflichtfeld des eigenen Prozesses."""
    ca_file: Path | None = None
    timeout_seconds: float = 20.0

    def work_item_url(self, project: str, work_item_id: int) -> str:
        """Adresse des Tickets in der Weboberfläche."""
        return f"{self.url}/{quote(project, safe='')}/_workitems/edit/{work_item_id}/"

    def work_item_url_without_project(self, work_item_id: int) -> str:
        """Adresse eines Tickets, dessen Projekt nicht bekannt ist (seit 3.51.0).

        Die Nummer ist je Sammlung bzw. Organisation eindeutig; Azure DevOps leitet von
        hier zum Ticket in seinem Projekt weiter."""
        return f"{self.url}/_workitems/edit/{work_item_id}/"


def _is_reference_name(name: str) -> bool:
    return (
        bool(name)
        and len(name) <= _FIELD_NAME_MAX
        and "/" not in name
        and not any(c.isspace() for c in name)
    )


def _reference_name(env: dict[str, str], key: str, default: str) -> str:
    """Referenzname eines Feldes, z. B. System.Description oder Custom.Faelligkeit; leer = keins."""
    name = env_str(env, key, default) or default
    if name and not _is_reference_name(name):
        raise ConfigError(f"{key} muss der Referenzname eines Feldes sein (z. B. Custom.Feld)")
    return name


def _parse_fixed_fields(raw: str | None) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    message = 'AZDO_FIXED_FIELDS muss ein JSON-Objekt sein, z. B. {"Custom.Mandant": "Wert"}'
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ConfigError(message) from exc
    if not isinstance(data, dict):
        raise ConfigError(message)
    fields: list[tuple[str, str]] = []
    for name, value in data.items():
        if isinstance(value, bool) or not isinstance(value, str | int | float):
            raise ConfigError("AZDO_FIXED_FIELDS: Werte müssen Text oder Zahlen sein")
        if not _is_reference_name(name):
            raise ConfigError("AZDO_FIXED_FIELDS: Schlüssel müssen Referenznamen von Feldern sein")
        fields.append((name, str(value)))
    return tuple(fields)


def load_project(env: dict[str, str], key: str) -> str | None:
    """Projekt einer Anwendung (Name oder ID)."""
    project = env_str(env, key)
    if project is not None and ("/" in project or len(project) > 64):
        raise ConfigError(f"{key} muss der Name oder die ID des Projekts sein")
    return project


def load_parent_id(env: dict[str, str], key: str) -> int | None:
    """Nummer des übergeordneten Arbeitselements einer Anwendung."""
    if env_str(env, key) is None:
        return None
    return env_int(env, key, 1, 1, MAX_WORK_ITEM_ID)


def load_azure_devops(env: dict[str, str]) -> AzureDevOpsConfig | None:
    """Liest ``AZDO_*``; ohne Adresse und Token ist die Anbindung aus."""
    present = [key for key in _REQUIRED_KEYS if env_str(env, key) is not None]
    if not present:
        return None
    if len(present) != len(_REQUIRED_KEYS):
        raise ConfigError("AZDO_URL und AZDO_PAT müssen gemeinsam gesetzt werden")
    url = (env_str(env, "AZDO_URL") or "").rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc or parts.query or parts.fragment:
        raise ConfigError(
            "AZDO_URL muss die Adresse der Sammlung sein, z. B. https://devops.example.com/Sammlung"
        )
    work_item_type = env_str(env, "AZDO_WORK_ITEM_TYPE") or DEFAULT_WORK_ITEM_TYPE
    if "/" in work_item_type or len(work_item_type) > 128:
        raise ConfigError("AZDO_WORK_ITEM_TYPE muss der Name eines Arbeitselementtyps sein")
    api_version = env_str(env, "AZDO_API_VERSION", "7.0") or "7.0"
    if len(api_version) > 8 or not all(part.isdigit() for part in api_version.split(".")):
        raise ConfigError("AZDO_API_VERSION muss eine Version wie 7.0 sein")
    ca_file = env_str(env, "AZDO_CA_FILE")
    if ca_file is not None and not Path(ca_file).is_file():
        raise ConfigError("AZDO_CA_FILE: Datei nicht gefunden")
    return AzureDevOpsConfig(
        url=url,
        pat=env_str(env, "AZDO_PAT") or "",
        work_item_type=work_item_type,
        api_version=api_version,
        description_field=_reference_name(env, "AZDO_FIELD_DESCRIPTION", "System.Description"),
        due_date_field=_reference_name(env, "AZDO_FIELD_DUE_DATE", ""),
        tenant_field=_reference_name(env, "AZDO_FIELD_TENANT", ""),
        tenant=env_str(env, "AZDO_TENANT"),
        fixed_fields=_parse_fixed_fields(env_str(env, "AZDO_FIXED_FIELDS")),
        ca_file=Path(ca_file) if ca_file else None,
    )


def parse_work_item_id(value: str, title: str = "Ticket") -> int | None:
    """Ticket-Nummer aus einem Formularfeld; leer bedeutet 'kein Ticket'."""
    cleaned = value.strip().removeprefix("#").strip()
    if not cleaned:
        return None
    message = f"{title}: nur die Nummer des Tickets angeben, z. B. 123456"
    if not (cleaned.isascii() and cleaned.isdigit()) or len(cleaned) > 10:
        raise ValueError(message)
    number = int(cleaned)
    if not 1 <= number <= MAX_WORK_ITEM_ID:
        raise ValueError(message)
    return number
