"""Hält die laufende Anwendung und tauscht sie aus, wenn sich Einstellungen ändern.

Die Einstellungen sind unveränderlich und stecken in vielen Teilen der Anwendung. Statt jeden Teil
einzeln nachzuführen, entsteht die Anwendung neu: So gilt ein gespeicherter Wert überall sofort,
ohne Neustart des Programms. Sitzungen liegen in der Datenbank und bleiben bestehen.

Dasselbe gilt für portal.env: Ein Admin prüft die Datei erst und liest sie danach neu ein. Werte,
die nur beim Start des Prozesses gelten (Adresse, Protokoll, Datenbank), behalten dabei ihren
bisherigen Stand, bis das Portal neu startet.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.types import Receive, Scope, Send

from .env import ConfigError, read_env_file
from .integrations.azuredevops.client import WorkItemClient
from .runtime_settings import START_KEYS, ignored_env_keys, resolve_settings
from .web import create_app

# Liest das Programm nur beim Start; ein neuer Wert gilt erst nach einem Neustart des Prozesses.
STARTUP_KEYS: tuple[str, ...] = (
    "HOST",
    "PORT",
    "LOG_FILE",
    "LOG_LEVEL",
    "FORWARDED_ALLOW_IPS",
    "DATABASE_PATH",
)


@dataclass(frozen=True)
class EnvFileCheck:
    """Ergebnis der Prüfung von portal.env. Nennt Schlüssel, nie Werte."""

    error: str | None
    fingerprint: str
    changed: tuple[str, ...] = ()
    needs_restart: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()
    """Einstellungen in der Datei, die seit 1.19.0 nur im Portal gelten."""

    @property
    def can_reload(self) -> bool:
        return self.error is None and any(k not in self.needs_restart for k in self.changed)


class PortalHost:
    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        start_scheduler: bool = True,
        work_items: WorkItemClient | None = None,
        env_file: Path | None = None,
        base_env: Mapping[str, str] | None = None,
    ) -> None:
        self.env: dict[str, str] = dict(os.environ) if env is None else dict(env)
        # Ohne Datei (Docker: env_file landet in der Umgebung) gibt es nichts neu einzulesen.
        self.env_file = env_file
        # Echte Umgebungsvariablen haben Vorrang vor der Datei, wie beim Start.
        self._base_env: dict[str, str] = dict(base_env) if base_env is not None else {}
        self.problem: str | None = None
        self._start_scheduler = start_scheduler
        self._work_items = work_items
        self._lock = asyncio.Lock()
        self._context: Any = None
        self._app = self._build()

    def _build(self) -> FastAPI:
        settings, self.problem = resolve_settings(self.env)
        return create_app(
            settings,
            start_scheduler=self._start_scheduler,
            work_items=self._work_items,
            host=self,
        )

    async def _enter(self, app: FastAPI) -> None:
        context = app.router.lifespan_context(app)
        await context.__aenter__()
        self._app, self._context = app, context

    async def reload(self, env: Mapping[str, str] | None = None) -> None:
        """Baut die Anwendung neu, auf Wunsch mit neuer Umgebung.

        Scheitert das, läuft die bisherige Anwendung mit der bisherigen Umgebung unverändert weiter.

        Die neue Anwendung entsteht im Threadpool: Einstellungen
        lesen und alle Anwendungen bauen dauert, und bis dahin beantwortet die bisherige Anwendung
        die Anfragen (``__call__`` nimmt ``self._app`` ohne Sperre). Das ``asyncio.Semaphore`` aus
        ``create_app`` darf dabei im Thread entstehen: Seit Python 3.10 bindet es sich erst beim
        ersten Warten an die laufende Loop (``mixins._LoopBoundMixin._get_loop``), und das Paket
        verlangt Python 3.15. ``self._lock`` hält zwei Neuaufbauten auseinander.
        """
        async with self._lock:
            previous_env, previous_problem = self.env, self.problem
            if env is not None:
                self.env = dict(env)
            try:
                app = await asyncio.to_thread(self._build)
                previous = self._context
                await self._enter(app)
            except BaseException:
                self.env, self.problem = previous_env, previous_problem
                raise
            if previous is not None:
                await previous.__aexit__(None, None, None)

    # --- portal.env prüfen und neu einlesen -----------------------------------------------------

    def _read_env_file(self) -> tuple[dict[str, str], str]:
        if self.env_file is None:
            raise ConfigError("Das Portal wurde ohne Konfigurationsdatei gestartet")
        try:
            raw = self.env_file.read_bytes()
        except OSError as exc:
            raise ConfigError(f"Konfigurationsdatei nicht lesbar: {self.env_file}") from exc
        fingerprint = hashlib.sha256(raw).hexdigest()[:16]
        return {**read_env_file(self.env_file), **self._base_env}, fingerprint

    def _candidate(self, new_env: Mapping[str, str]) -> dict[str, str]:
        """Neue Umgebung, aber Startwerte wie bisher: Sie gelten erst nach einem Neustart."""
        candidate = {k: v for k, v in new_env.items() if k not in STARTUP_KEYS}
        candidate.update({k: v for k, v in self.env.items() if k in STARTUP_KEYS})
        return candidate

    def check_env_file(self) -> EnvFileCheck:
        """Liest portal.env und prüft sie wie beim Start, ohne etwas zu übernehmen."""
        return self._check()[0]

    def _check(self) -> tuple[EnvFileCheck, dict[str, str]]:
        try:
            new_env, fingerprint = self._read_env_file()
        except ConfigError as exc:
            return EnvFileCheck(error=str(exc), fingerprint=""), {}
        return self._evaluate(new_env, fingerprint), new_env

    def _evaluate(self, new_env: Mapping[str, str], fingerprint: str) -> EnvFileCheck:
        # Seit 1.19.0 zählen nur Start-Werte; alles andere steht im Portal.
        keys = (set(new_env) | set(self.env)) & START_KEYS
        changed = tuple(sorted(k for k in keys if new_env.get(k) != self.env.get(k)))
        needs_restart = tuple(k for k in changed if k in STARTUP_KEYS)
        ignored = tuple(ignored_env_keys(new_env))
        try:
            resolve_settings(self._candidate(new_env))
        except ConfigError as exc:
            return EnvFileCheck(str(exc), fingerprint, changed, needs_restart, ignored)
        return EnvFileCheck(None, fingerprint, changed, needs_restart, ignored)

    async def reload_env_file(self, fingerprint: str) -> EnvFileCheck:
        """Übernimmt portal.env, aber nur in dem Stand, der geprüft wurde."""
        check, new_env = await asyncio.to_thread(self._check)
        if check.error is None and check.fingerprint != fingerprint:
            return EnvFileCheck(
                "Die Datei hat sich seit der Prüfung geändert. Bitte erneut prüfen.",
                check.fingerprint,
            )
        if check.can_reload:
            await self.reload(self._candidate(new_env))
        return check

    # --- ASGI -----------------------------------------------------------------------------------

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    await self._enter(self._app)
                except Exception as exc:
                    await send({"type": "lifespan.startup.failed", "message": str(exc)})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                if self._context is not None:
                    await self._context.__aexit__(None, None, None)
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        await self._app(scope, receive, send)
