"""Vom Agenten eines Laufs zum Server im Portal (seit 4.13.0).

Im Namen eines Agenten steht der volle Name seines Servers. Wo, ist seit 5.0.0 eine
Einstellung (``AUTOMIC_AGENT_SEPARATOR``, ``AUTOMIC_AGENT_PARTS``): Der Name wird am
Trennzeichen geteilt, und so viele Teile vorn gehören nicht zum Servernamen. Vorgabe ist 0,
der ganze Name des Agenten; mit ``_`` und 1 steht ``AGENT_APP01.EXAMPLE.COM`` für den Server
``app01.example.com`` (von 4.13.0 bis 4.14.x galt fest ``_`` und 2). Die Anwendung kennt Server /
Systeme nicht (``pyproject.toml``, Vertrag „anwendungen“): Die Oberfläche reicht die Server
als :class:`AgentServer` herein (:data:`ServerSource`), hier steht nur die Rechnung, und die
beiden Werte kommen als Argumente.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

DEFAULT_SEPARATOR = "_"
DEFAULT_PARTS_BEFORE_NAME = 0
"""Vorgabe: Vor dem Namen des Servers steht nichts, der ganze Name des Agenten zählt."""
MAX_SEPARATOR_LENGTH = 5
MAX_PARTS_BEFORE_NAME = 9


@dataclass(frozen=True)
class AgentServer:
    """Ein Server, wie die Oberfläche ihn hereinreicht."""

    id: int
    """Nummer des Systems; als Label ``server_id`` gehört ein Alarm darüber zum Server."""
    name: str
    fqdn: str = ""
    """Der vom Server selbst gemeldete volle Name, soweit bekannt."""
    owner: str = ""
    """Verantwortliche Person als Anzeigename; leer = keine."""
    deputy: str = ""


ServerSource = Callable[[], Iterable[AgentServer]]
"""Liefert die Server, die die laufende Anfrage sehen darf (ohne Anfrage: alle)."""


def host_of(
    agent: str,
    separator: str = DEFAULT_SEPARATOR,
    parts_before_name: int = DEFAULT_PARTS_BEFORE_NAME,
) -> str:
    """Der Servername im Namen des Agenten: alles nach den ersten ``parts_before_name`` Teilen,
    geteilt an ``separator``.

    Mit 0 Teilen ist es der ganze Name, das Trennzeichen spielt dann keine Rolle. Leer, wenn
    der Name weniger Trennzeichen hat als verlangt, wenn danach nichts steht oder wenn Teile
    verlangt sind und das Trennzeichen fehlt. Weitere Trennzeichen gehören zum Namen des
    Servers."""
    name = agent.strip()
    if parts_before_name > 0:
        if not separator:
            return ""
        parts = name.split(separator, parts_before_name)
        if len(parts) <= parts_before_name:
            return ""
        name = parts[parts_before_name]
    return name.strip().rstrip(".")


def _key(name: str) -> str:
    return name.strip().rstrip(".").casefold()


class ServerIndex:
    """Server nach Name, ohne Rücksicht auf Groß- und Kleinschreibung."""

    def __init__(
        self,
        servers: Iterable[AgentServer] = (),
        *,
        separator: str = DEFAULT_SEPARATOR,
        parts_before_name: int = DEFAULT_PARTS_BEFORE_NAME,
    ) -> None:
        """``separator`` und ``parts_before_name`` wie bei :func:`host_of`."""
        self._separator = separator
        self._parts_before_name = parts_before_name
        self._by_name: dict[str, dict[int, AgentServer]] = {}
        for server in servers:
            for name in (server.name, server.fqdn):
                if _key(name):
                    self._by_name.setdefault(_key(name), {})[server.id] = server

    def find(self, agent: str) -> AgentServer | None:
        """Der Server des Agenten, oder ``None``: kein Servername im Agenten, kein Server mit
        diesem Namen oder mehr als einer (dann wäre die Zuordnung geraten)."""
        host = _key(host_of(agent, self._separator, self._parts_before_name))
        found = self._by_name.get(host, {}) if host else {}
        return next(iter(found.values())) if len(found) == 1 else None
