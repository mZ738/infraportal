"""Web-Oberfläche (FastAPI, serverseitig gerendert, ohne JavaScript-Pflicht)."""

from .app import create_app
from .common import LIST_PAGE_SIZE

__all__ = ["LIST_PAGE_SIZE", "create_app"]
