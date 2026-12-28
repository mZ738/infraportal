"""Web-Oberfläche des Portals: Anmeldung, Startseite, Verwaltung, Vorschlagslisten und die
Anwendungen. ``create_app`` baut alles zusammen (``app.py``); die Seiten stehen je Bereich
in einem eigenen Modul."""

from .app import create_app
from .common import SettingsHost
from .middleware import AccessGuard, PasswordChangeGate, SessionGate

__all__ = ["AccessGuard", "PasswordChangeGate", "SessionGate", "SettingsHost", "create_app"]
