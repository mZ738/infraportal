"""SSH mit dem Schlüssel des Portals (asyncssh): Schlüssel und ein Skriptaufruf.

Bis 3.70.x in ``systems/linux.py``; seit 3.68.0 nutzt es auch die Portprüfung der Firewall-Regeln.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable

# --- Schlüssel des Portals ------------------------------------------------------------------
# Gespeichert wird der private Schlüssel im OpenSSH-Format ohne Kopf- und Fußzeile und ohne
# Zeilenumbrüche (eine Zeile, wie jedes Secret der Einstellungen), verschlüsselt.

_BEGIN = "-----BEGIN OPENSSH PRIVATE KEY-----"
_END = "-----END OPENSSH PRIVATE KEY-----"
KEY_COMMENT = "infraportal"


def generate_key() -> str:
    """Neuer Ed25519-Schlüssel als eine Zeile zum Speichern."""
    import asyncssh

    pem = asyncssh.generate_private_key("ssh-ed25519", comment=KEY_COMMENT).export_private_key()
    body = pem.decode("ascii").replace(_BEGIN, "").replace(_END, "")
    return "".join(body.split())


def _load_key(stored: str):
    import asyncssh

    body = "".join(stored.split())
    base64.b64decode(body, validate=True)  # ValueError bei Unsinn, bevor asyncssh es liest
    lines = [body[i : i + 70] for i in range(0, len(body), 70)]
    return asyncssh.import_private_key("\n".join([_BEGIN, *lines, _END, ""]))


def public_key(stored: str) -> tuple[str, str]:
    """(öffentlicher Schlüssel für authorized_keys, Fingerabdruck SHA256:…)."""
    key = _load_key(stored)
    return key.export_public_key().decode("ascii").strip(), key.get_fingerprint()


HostKeyCheck = Callable[[str, int, str], str]
"""(Host, Port, Hostschlüssel als Zeile) → "" wenn vertraut, sonst Grund."""


class SshQueryError(Exception):
    """Abfrage über SSH gescheitert; ``reason`` ist ein Kurzwort (auth, timeout, …)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def ssh_run(
    host: str,
    *,
    username: str,
    stored_key: str,
    port: int,
    timeout: int,
    check_host_key: HostKeyCheck,
    script: str,
    end_marker: str,
) -> str:
    """Führt ein Shell-Skript mit dem Schlüssel des Portals aus (``sh -s``) und liefert stdout.

    Seit 3.68.0 auch für die Portprüfung der Firewall-Regeln. Ein Exit ungleich 0 ist nur dann
    ein Fehler, wenn ``end_marker`` fehlt: Das Skript ist dann nicht bis zum Ende gelaufen.
    """
    import asyncssh

    try:
        key = _load_key(stored_key)
    except (ValueError, asyncssh.KeyImportError) as exc:
        raise SshQueryError("no_account", "Der SSH-Schlüssel des Portals ist nicht lesbar") from exc

    async def run() -> str:
        async with asyncssh.connect(
            host,
            port=port,
            username=username,
            client_keys=[key],
            known_hosts=None,
            agent_path=None,
            config=[],
            preferred_auth="publickey",
            connect_timeout=timeout,
            login_timeout=timeout,
        ) as conn:
            server_key = conn.get_server_host_key()
            line = server_key.export_public_key().decode("ascii").strip() if server_key else ""
            problem = check_host_key(host, port, line)
            if problem:
                raise SshQueryError("hostkey", problem)
            done = await conn.run("sh -s", input=script, timeout=timeout)
            output = done.stdout if isinstance(done.stdout, str) else ""
            if done.exit_status not in (0, None) and end_marker not in output:
                raise SshQueryError("query", f"Sammelteil endete mit Exit {done.exit_status}")
            return output

    try:
        return asyncio.run(run())
    except SshQueryError:
        raise
    except asyncssh.PermissionDenied as exc:
        raise SshQueryError("auth", "Anmeldung mit dem Schlüssel des Portals abgelehnt") from exc
    except (asyncssh.TimeoutError, TimeoutError) as exc:
        raise SshQueryError("timeout", "Keine Antwort in der Zeitgrenze") from exc
    except ConnectionRefusedError as exc:
        raise SshQueryError("unreachable", f"Keine Verbindung zum SSH-Port {port}") from exc
    except OSError as exc:
        raise SshQueryError("unreachable", f"Keine Verbindung ({type(exc).__name__})") from exc
    except asyncssh.Error as exc:
        raise SshQueryError("query", f"SSH-Fehler ({type(exc).__name__})") from exc
