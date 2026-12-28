"""Web-Oberfläche (FastAPI, serverseitig gerendert; JavaScript nur als optionale Ergänzung)."""

from .app import create_app, start_monitor_scheduler, start_ticket_scheduler
from .common import LIST_PAGE_SIZE

__all__ = [
    "LIST_PAGE_SIZE",
    "create_app",
    "start_monitor_scheduler",
    "start_ticket_scheduler",
]
