"""Einstellungen der AD-Berechtigungen: Anmeldung am AD und Ablage der Aufträge."""

from __future__ import annotations

from pathlib import Path

from ..env import ConfigError, env_bool, env_int, env_str
from ..integrations.ldap.settings import BIND_METHODS, AdSettings


def load_ad_settings(env: dict[str, str]) -> AdSettings:
    user = env_str(env, "AD_BIND_USER")
    password = env_str(env, "AD_BIND_PASSWORD")
    if (user is None) != (password is None):
        raise ConfigError("AD_BIND_USER und AD_BIND_PASSWORD müssen gemeinsam gesetzt werden")
    method = (env_str(env, "AD_BIND_METHOD") or "negotiate").lower()
    if method not in BIND_METHODS:
        raise ConfigError(f"AD_BIND_METHOD muss {' oder '.join(BIND_METHODS)} sein")
    if method == "negotiate" and (user or "").upper().startswith("CN="):
        raise ConfigError(
            "AD_BIND_METHOD=negotiate braucht AD_BIND_USER als UPN (benutzer@firma.example) "
            "oder DOMÄNE\\Benutzer, nicht als CN=…"
        )
    ca_file = env_str(env, "AD_CA_FILE")
    if ca_file is not None and not Path(ca_file).is_file():
        raise ConfigError(f"AD_CA_FILE: Datei nicht gefunden: {ca_file}")
    add = env_str(env, "AD_CSV_PATH_ADD")
    remove = env_str(env, "AD_CSV_PATH_REMOVE")
    for key, value in (("AD_CSV_PATH_ADD", add), ("AD_CSV_PATH_REMOVE", remove)):
        if value is not None and not value.lower().endswith(".csv"):
            raise ConfigError(f"{key} muss auf eine .csv-Datei zeigen (Vorlage für den Namen)")
        if value and value.startswith(("\\\\", "//")) and (user or "").upper().startswith("CN="):
            # SMB meldet sich mit UPN oder DOMÄNE\Benutzer an, nicht mit einem Distinguished Name.
            raise ConfigError(
                f"{key} liegt auf einer Freigabe: AD_BIND_USER dafür als UPN "
                "(benutzer@firma.example) oder DOMÄNE\\Benutzer angeben, nicht als CN=…"
            )
    return AdSettings(
        bind_user=user,
        bind_password=password,
        bind_method=method,
        ca_file=Path(ca_file) if ca_file else None,
        tls_verify=env_bool(env, "AD_TLS_VERIFY", True),
        timeout_seconds=env_int(env, "AD_TIMEOUT_SECONDS", 10, 1, 120),
        csv_add_path=add,
        csv_remove_path=remove,
        order_late_hours=env_int(env, "AD_ORDER_LATE_HOURS", 24, 0, 240),
    )
