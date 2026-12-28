"""Zwei leere Checklisten für alle Tests dieses Ordners.

Eine neue Installation hat eine Liste mit Beispielpunkten (``test_beispielliste.py``); hier stehen
statt ihrer die beiden Listen, mit denen die Anwendung bis 4.14.x begann.
"""

from __future__ import annotations

import pytest

from infraportal.config import Settings
from infraportal.db import Database

from .listen import use_two_lists


@pytest.fixture(autouse=True)
def two_lists(request: pytest.FixtureRequest) -> None:
    if "settings" not in request.fixturenames:
        return
    settings: Settings = request.getfixturevalue("settings")
    database = Database(settings.database_path)
    database.migrate()
    use_two_lists(database)
