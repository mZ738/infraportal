"""Kommandozeile: Webserver starten, Benutzer verwalten, Konfiguration prüfen."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import logging
import logging.handlers
import os
import sqlite3
import sys
from pathlib import Path

from . import __version__, runtime_settings, team_term
from .adcompare.targets import DEFAULT_TEMPLATE as ADCOMPARE_TEMPLATE
from .apitokens import has_tokens
from .audit import (
    ACTOR_CLI,
    ACTOR_SYSTEM,
    AuditLog,
    Pending,
    note_version,
    pending,
    record_before_update,
    remember_previous_version,
)
from .backup import (
    UPDATE_KEEP,
    BackupSettings,
    create_update_backup,
    run_backup,
    stored_value,
)
from .certificates.repository import Repository as CertificateRepository
from .certificates.ticket_template import DEFAULT_TEMPLATE
from .certificates.tickets import build_service, format_outcomes
from .config import KNOWN_APPS, Settings
from .db import Database
from .env import ConfigError, apply_env_file, env_str
from .firewall.config import DEFAULT_TEMPLATE as FIREWALL_TEMPLATE
from .integrations.azuredevops.client import AzureDevOpsClient, AzureDevOpsError
from .repository import APP_ROLE_TITLES, ROLE_TITLES, Repository
from .runtime_settings import (
    APPS_IMPORTED_KEY,
    ENV_IMPORTED_KEY,
    LEGACY_APPS_KEY,
    SettingsStore,
    decrypt_values,
    ignored_env_keys,
    secret_box,
)
from .secretstore import check_key_file, create_key_file, key_file_path
from .security import PasswordPolicyError
from .setup_code import code_path, ensure_code


def _tolerant_console() -> None:
    """Konsolenausgabe darf nie an der Kodierung scheitern (Windows-Konsole/Umleitung: cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")


def _configure_logging() -> None:
    """Standard: stderr (Docker). Mit LOG_FILE zusätzlich rotierende Datei (Windows-Dienst).

    stdout bleibt Befehlsausgaben vorbehalten (der Installer liest setup-code von dort).
    """
    level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    log_file = os.environ.get("LOG_FILE", "").strip()
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
        )
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _read_password(args: argparse.Namespace) -> str:
    if args.password_env:
        # Umgebungsvariablen sind unter Windows Unicode: keine Codepage zwischen Installer und App.
        value = os.environ.get(args.password_env)
        if value is None:
            raise ValueError(f"Umgebungsvariable {args.password_env} ist nicht gesetzt")
        return value
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Passwort: ")
    second = getpass.getpass("Passwort wiederholen: ")
    if first != second:
        raise ValueError("Die Passwörter stimmen nicht überein")
    return first


def resolve_settings() -> tuple[Settings, str | None]:
    """Die wirksamen Einstellungen; Ausgaben und Meldungen nennen das eingestellte Wort."""
    settings, problem = runtime_settings.resolve_settings()
    team_term.configure(settings.team_term)
    return settings, problem


def _repository() -> Repository:
    database = Database(resolve_settings()[0].database_path)
    database.migrate()
    return Repository(database)


def _recorded(action: str, target: str) -> contextlib.AbstractContextManager[Pending]:
    """Seit 3.70.2: Konto-Befehle stehen im Änderungsprotokoll, wie dieselbe Aktion in der
    Verwaltung; der Eintrag entsteht in der Transaktion der Änderung (``audit.write_pending``).
    Akteur ist „Kommandozeile (<Konto des Betriebssystems>)“."""
    try:
        account = getpass.getuser()
    except (OSError, KeyError):
        account = ""
    actor = f"{ACTOR_CLI} ({account})" if account else ACTOR_CLI
    return pending(Pending(actor, "", action, target=target))


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .host import PortalHost

    host = PortalHost(env_file=args.env_file, base_env=args.base_env)
    # Erst nach dem Aufbau: Dann ist die Datenbank migriert. Darf den Start nie verhindern.
    try:
        note_version(_database_path(), __version__)
    except sqlite3.Error as exc:
        logging.getLogger(__name__).warning(
            "Versionswechsel nicht protokolliert: %s", type(exc).__name__
        )
    uvicorn.run(
        host,
        host=args.host,
        port=args.port,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        server_header=False,
        log_config=None,
    )
    return 0


def _cmd_create_user(args: argparse.Namespace) -> int:
    repository = _repository()
    if args.if_no_users and repository.count_users() > 0:
        # Für wiederholbare Installationen: vorhandene Benutzer bleiben unberührt.
        print("Es existiert bereits ein Benutzer; es wurde keiner angelegt.")
        return 0
    password = _read_password(args)
    with _recorded("Benutzer anlegen", args.username):
        user = repository.create_user(
            args.username,
            password,
            args.role,
            must_change_password=args.must_change_password,
        )
    note = (
        ", muss das Passwort bei der ersten Anmeldung ändern" if args.must_change_password else ""
    )
    print(f"Benutzer {user.username!r} angelegt, Rolle {user.role}{note}.")
    return 0


def _cmd_setup_code(_: argparse.Namespace) -> int:
    """Zeigt den Code der Ersteinrichtung; ist sie abgeschlossen, bleibt stdout leer."""
    settings, _problem = resolve_settings()
    database = Database(settings.database_path)
    database.migrate()
    if Repository(database).count_users() > 0:
        print("Die Ersteinrichtung ist abgeschlossen.", file=sys.stderr)
        return 0
    print(ensure_code(code_path(settings.database_path)))
    return 0


def _cmd_set_password(args: argparse.Namespace) -> int:
    repository, password = _repository(), _read_password(args)
    with _recorded("Passwort setzen", args.username):
        repository.set_password(
            args.username, password, must_change_password=args.must_change_password
        )
    print(f"Passwort für {args.username!r} geändert; bestehende Sitzungen wurden beendet.")
    if args.must_change_password:
        print("Bei der nächsten Anmeldung muss es geändert werden.")
    return 0


def _cmd_require_password_change(args: argparse.Namespace) -> int:
    repository = _repository()
    target = f"{args.username}: {'aufgehoben' if args.off else 'verlangt'}"
    with _recorded("Passwortänderung verlangen", target):
        repository.set_must_change_password(args.username, not args.off)
    if args.off:
        print(f"{args.username!r} muss das Passwort nicht mehr ändern.")
    else:
        print(f"{args.username!r} muss das Passwort bei der nächsten Anmeldung ändern.")
    return 0


def _cmd_delete_user(args: argparse.Namespace) -> int:
    repository = _repository()
    with _recorded("Benutzer löschen", args.username):
        repository.delete_user(args.username)
    print(f"Benutzer {args.username!r} gelöscht; bestehende Sitzungen wurden beendet.")
    return 0


def _cmd_list_users(_: argparse.Namespace) -> int:
    for row in _repository().user_rows():
        note = ", muss Passwort ändern" if row.must_change_password else ""
        print(f"{row.username} ({row.role}{note})")
    return 0


def _cmd_set_role(args: argparse.Namespace) -> int:
    repository = _repository()
    with _recorded("Rolle ändern", f"{args.username}: {args.role}"):
        repository.set_role(args.username, args.role)
    print(f"Rolle von {args.username!r}: {args.role}; bestehende Sitzungen wurden beendet.")
    return 0


def _cmd_set_app_role(args: argparse.Namespace) -> int:
    repository = _repository()
    with _recorded("Rolle in Anwendung ändern", f"{args.username}: {args.app}={args.role}"):
        repository.set_app_role(args.username, args.app, args.role)
    print(f"Rolle von {args.username!r} in {args.app}: {args.role}")
    return 0


def _cmd_set_ad_account(args: argparse.Namespace) -> int:
    repository = _repository()
    with _recorded("AD-Konto setzen", f"{args.username}: {args.account.strip() or '(leer)'}"):
        repository.set_ad_account(args.username, args.account)
    shown = args.account.strip() or "(leer)"
    print(f"AD-Konto von {args.username!r}: {shown}")
    return 0


def _has_encrypted(env: dict[str, str]) -> bool:
    path = Path(env_str(env, "DATABASE_PATH", "data/portal.sqlite3") or "")
    if not path.is_file():
        return False
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute(
                "SELECT 1 FROM app_settings WHERE value LIKE 'enc:v1:%' LIMIT 1"
            ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _cmd_secret_key(args: argparse.Namespace) -> int:
    """Schlüsseldatei für Secrets anlegen (Installer), prüfen oder wechseln (``--rotate``).

    Gibt nie einen Schlüssel oder Wert aus.
    """
    path = key_file_path(dict(os.environ))
    if args.rotate:
        # Neuer Schlüssel vorn, alle Werte neu verschlüsselt, alte bleiben lesbar.
        from .secretstore import SecretError, rotate_key

        if args.create or args.force:
            print("--rotate geht nicht zusammen mit --create oder --force.", file=sys.stderr)
            return 2
        database = Path(env_str(dict(os.environ), "DATABASE_PATH", "data/portal.sqlite3") or "")
        try:
            result = rotate_key(path, database)
        except SecretError as exc:
            print(f"Schlüssel nicht gewechselt: {exc}", file=sys.stderr)
            return 1
        print(
            f"Neuer Schlüssel vorn in {path}; {result.values} Werte neu verschlüsselt,"
            f" {result.keys - 1} bisherige Schlüssel bleiben zum Lesen. Datei jetzt neu sichern."
        )
        return 0
    if args.create:
        if not path.exists() and _has_encrypted(dict(os.environ)) and not args.force:
            print(
                f"Schlüsseldatei fehlt: {path}. Es gibt verschlüsselte Werte; ein neuer Schlüssel"
                " machte sie unlesbar. Datei zurücklegen, oder bewusst --force.",
                file=sys.stderr,
            )
            return 1
        created = create_key_file(path)
        print(f"Schlüsseldatei {'angelegt' if created else 'vorhanden'}: {path}")
        return 0
    check_key_file(dict(os.environ))
    print(f"Schlüsseldatei lesbar: {path}")
    return 0


def _cmd_portal_env_cleanup(args: argparse.Namespace) -> int:
    """Nach der Übernahme ins Portal: Einstellungen in portal.env auskommentieren (ohne Wert).

    Läuft erst, wenn die Übernahme erledigt ist; Start-Werte bleiben unberührt.
    """
    _settings, problem = resolve_settings()  # führt die einmalige Übernahme aus
    database = Database(
        Path(env_str(dict(os.environ), "DATABASE_PATH", "data/portal.sqlite3") or "")
    )
    store = SettingsStore(database)
    if not store.meta(ENV_IMPORTED_KEY) or problem:
        # Lieber eine Zeile zu viel in portal.env als ein verlorener Wert.
        print("portal.env bleibt unverändert: Übernahme unvollständig oder ein Problem.")
        return 0
    stored, _ = decrypt_values(store.values(), secret_box(os.environ, store))
    raw = args.file.read_bytes()
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    removed: list[str] = []
    kept: list[str] = []
    for index, line in enumerate(lines):
        key, sep, _value = line.strip().partition("=")
        key = key.strip()
        if not sep or key not in ignored_env_keys({key: ""}):
            continue
        # ENABLED_APPS (bis 1.39) steht nach der einmaligen Übernahme als Auswahl im Portal.
        if key == LEGACY_APPS_KEY:
            if store.meta(APPS_IMPORTED_KEY):
                lines[index] = (
                    f"# {key}: ins Portal übernommen ({__version__}), gilt hier nicht mehr"
                )
                removed.append(key)
            else:
                kept.append(key)
            continue
        # Nur austragen, was nachweislich gleich in der Datenbank steht.
        if _value.strip() and stored.get(key) != _value.strip():
            kept.append(key)
            continue
        lines[index] = f"# {key}: ins Portal übernommen ({__version__}), gilt hier nicht mehr"
        removed.append(key)
    if removed:
        args.file.write_bytes((newline.join(lines) + newline).encode("utf-8"))
    print(f"In portal.env ausgetragen: {', '.join(removed) if removed else 'nichts'}")
    if kept:
        print(f"Nicht ausgetragen, Wert weicht vom Portal ab: {', '.join(kept)}")
    return 0


def _cmd_check(_: argparse.Namespace) -> int:
    """Prüft Konfiguration und Datenbank, ohne Geheimnisse auszugeben (für Installation/CI)."""
    settings, problem = resolve_settings()
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database).count_users()
    if problem:
        # Kein Abbruch: Der Start geht auch so, Verwaltung > Portal > Allgemein nennt es ebenfalls.
        print(
            f"Warnung: Einstellungen im Portal gelten nicht vollständig: {problem}", file=sys.stderr
        )
    print(f"Datenbank: {settings.database_path} (Benutzer: {users})")
    print(f"SQLite: {sqlite3.sqlite_version}")
    print(f"Cookies nur über HTTPS: {'ja' if settings.cookie_secure else 'nein'}")
    print("Anwendungen: " + ", ".join(f"{app.title} ({app.path}/)" for app in settings.apps))
    devops = settings.azure_devops
    if devops is not None:
        print(
            f"Azure DevOps: {devops.url}, Typ {devops.work_item_type}, "
            f"Projekt Zertifikate {settings.certificates.tickets.project or '-'}, "
            f"Projekt Firewall {settings.firewall_tickets.project or '-'}; "
            f"Tickets für Zertifikate automatisch: "
            f"{'ja' if settings.certificates.tickets.auto else 'nein'}"
        )
    api = "an" if has_tokens(database) else "aus (kein API-Token angelegt)"
    print(f"API für Skripte: {api}")
    # Seit 1.19.0 immer an (config.py); bis 3.70.1 stand hier „aus (BACKUP_DIR fehlt)“.
    backup = settings.backup
    print(f"Backup: {backup.directory if backup else '-'}")
    return 0


def _database_path() -> Database:
    """Die Datenbank laut Umgebung, ohne sie anzufassen (resolve_settings migriert)."""
    return Database(Path(env_str(dict(os.environ), "DATABASE_PATH", "data/portal.sqlite3") or ""))


def _cmd_backup_before_update(args: argparse.Namespace) -> int:
    """Sicherung vor einem Update: ohne Migration, also im Schema der bisherigen Version."""
    database = _database_path()
    if not database.path.is_file():
        print("Keine Datenbank vorhanden, nichts zu sichern (neue Installation).")
        return 0
    # Seit 1.19.0 steht BACKUP_DIR im Portal; gelesen ohne Migration, ältere aus der Umgebung.
    configured = stored_value(database.path, "BACKUP_DIR") or env_str(
        dict(os.environ), "BACKUP_DIR"
    )
    directory = args.output or (Path(configured) if configured else database.path.parent / "backup")
    keep = UPDATE_KEEP if args.keep is None else args.keep
    result = create_update_backup(database.path, directory, args.before_update, keep=keep)
    remember_previous_version(database, args.before_update)
    record_before_update(database, "Backup vor Update", f"{args.before_update}: {result.path.name}")
    print(
        f"Backup vor dem Update geprüft und geschrieben: {result.path} ({result.size_bytes} Bytes)"
    )
    for name in result.removed:
        print(f"Älteres Backup vor einem Update entfernt: {name}")
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    if args.before_update is not None:
        return _cmd_backup_before_update(args)
    settings, _ = resolve_settings()
    configured = settings.backup
    directory = args.output or (configured.directory if configured else None)
    if directory is None:
        print("Kein Ziel: BACKUP_DIR setzen oder --output angeben.", file=sys.stderr)
        return 1
    database = Database(settings.database_path)
    database.migrate()
    default = configured.keep if configured else BackupSettings(directory).keep
    keep = default if args.keep is None else args.keep
    target = BackupSettings(directory=directory, keep=keep)
    result = run_backup(database, settings.database_path, target)
    print(f"Backup geprüft und geschrieben: {result.path} ({result.size_bytes} Bytes)")
    for name in result.removed:
        print(f"Altes Backup entfernt: {name}")
    return 0


def _cmd_import_server_fields(args: argparse.Namespace) -> int:
    """Produkte und Umgebung der Server aus einer CSV ergänzen (seit 3.35.0), siehe fieldimport."""
    from .firewall import fieldimport

    settings, _ = resolve_settings()
    database = Database(settings.database_path)
    database.migrate()
    columns = fieldimport.Columns(
        server=args.server_column,
        products=args.products_column,
        environment=args.environment_column,
        domain=args.domain_column,
    )
    sources = fieldimport.read_sources(fieldimport.decode(args.csv.read_bytes()), columns)
    decisions = fieldimport.plan(database, sources)
    for line in fieldimport.summary(decisions):
        print(line)
    for name, title in fieldimport.FIELD_TITLES.items():
        values = fieldimport.distinct_values(decisions, name)
        if values:
            print(f"{title}, die ergänzt würden (Zahl der Server):")
            for value, count in values[:40]:
                print(f"  {count:5d}  {value}")
            if len(values) > 40:
                print(f"  … und {len(values) - 40} weitere, alle im Bericht")
    if args.report is not None:
        fieldimport.write_report(args.report, decisions)
        print(f"Bericht geschrieben: {args.report}")
    if not args.apply:
        print("Probelauf: nichts geändert. Mit --apply schreiben.")
        return 0
    changed = fieldimport.apply(database, decisions)
    AuditLog(database, retention_days=None).record(
        ACTOR_SYSTEM,
        "",
        "Server aus CSV ergänzen",
        target=f"{changed} Server geändert, Datei {args.csv.name}",
    )
    print(f"Geschrieben: {changed} Server geändert.")
    return 0


def _cmd_certificate_tickets(args: argparse.Namespace) -> int:
    settings, _ = resolve_settings()
    database = Database(settings.database_path)
    database.migrate()
    devops = settings.azure_devops
    service = build_service(
        CertificateRepository(database),
        settings.certificates,
        devops,
        AzureDevOpsClient(devops) if devops else None,
    )
    if service is None:
        print(
            "Azure DevOps ist nicht konfiguriert (AZDO_URL, AZDO_PAT, CERT_TICKETS_PROJECT).",
            file=sys.stderr,
        )
        return 1
    if args.validate:
        try:
            name = service.validate()
        except AzureDevOpsError as exc:
            print(f"FEHLER {exc}", file=sys.stderr)
            return 1
        print(f"Azure DevOps hat das Ticket für {name!r} geprüft und nichts gespeichert.")
        return 0
    run = service.run_once(dry_run=args.dry_run)
    for line in format_outcomes(run.created):
        print(line)
    for line in format_outcomes(run.failed):
        print(line, file=sys.stderr)
    if run.not_attempted:
        print(f"{run.not_attempted} weitere nach dem Fehler nicht versucht.", file=sys.stderr)
    if not run.created and not run.failed:
        print("Kein Zertifikat ist fällig.")
    return 1 if run.failed else 0


def _cmd_ticket_template(args: argparse.Namespace) -> int:
    """Gibt die mitgelieferte Vorlage aus oder legt sie als Datei an (bestehende bleibt)."""
    source = {"firewall": FIREWALL_TEMPLATE, "adcompare": ADCOMPARE_TEMPLATE}.get(
        args.app, DEFAULT_TEMPLATE
    )
    content = source.read_bytes()
    if args.output is None:
        sys.stdout.write(content.decode("utf-8"))
        return 0
    if args.output.exists():
        print(f"Datei besteht bereits und bleibt unverändert: {args.output}")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(content)
    print(f"Ticket-Vorlage angelegt: {args.output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="infraportal", description="Infrastruktur-Portal")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=os.environ.get("PORTAL_ENV_FILE") or None,
        help="KEY=WERT-Datei mit der Konfiguration (Umgebungsvariablen haben Vorrang)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Webserver starten")
    serve.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))  # noqa: S104
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    serve.set_defaults(func=_cmd_serve)

    for name, func, text in (
        ("create-user", _cmd_create_user, "Benutzer anlegen"),
        ("set-password", _cmd_set_password, "Passwort setzen (beendet Sitzungen)"),
    ):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("username")
        source = cmd.add_mutually_exclusive_group()
        source.add_argument(
            "--password-stdin", action="store_true", help="Passwort aus stdin lesen (Automation)"
        )
        source.add_argument(
            "--password-env",
            metavar="NAME",
            help="Passwort aus dieser Umgebungsvariable lesen (Automation, Windows-Installer)",
        )
        cmd.add_argument(
            "--must-change-password",
            action="store_true",
            help="Der Benutzer muss das Passwort bei der nächsten Anmeldung selbst ändern",
        )
        if name == "create-user":
            cmd.add_argument(
                "--if-no-users",
                action="store_true",
                help="Nur anlegen, wenn noch kein Benutzer existiert (wiederholbare Installation)",
            )
            cmd.add_argument(
                "--role",
                choices=tuple(ROLE_TITLES),
                help="Rolle; ohne Angabe wird der erste Benutzer admin, jeder weitere user",
            )
        cmd.set_defaults(func=func)

    setup_code = sub.add_parser("setup-code", help="Code der Ersteinrichtung anzeigen")
    setup_code.set_defaults(func=_cmd_setup_code)

    delete = sub.add_parser("delete-user", help="Benutzer löschen (beendet Sitzungen)")
    delete.add_argument("username")
    delete.set_defaults(func=_cmd_delete_user)

    role = sub.add_parser("set-role", help="Rolle setzen (beendet Sitzungen)")
    role.add_argument("username")
    role.add_argument("role", choices=tuple(ROLE_TITLES))
    role.set_defaults(func=_cmd_set_role)

    app_role = sub.add_parser(
        "set-app-role", help="Rolle in einer Anwendung setzen: user, viewer oder none"
    )
    app_role.add_argument("username")
    app_role.add_argument("app", choices=tuple(app.id for app in KNOWN_APPS))
    app_role.add_argument("role", choices=tuple(APP_ROLE_TITLES))
    app_role.set_defaults(func=_cmd_set_app_role)

    ad_account = sub.add_parser(
        "set-ad-account", help="AD-Kontoname setzen (StartUser der AD-Aufträge); leer = entfernen"
    )
    ad_account.add_argument("username")
    ad_account.add_argument("account")
    ad_account.set_defaults(func=_cmd_set_ad_account)

    require = sub.add_parser(
        "require-password-change",
        help="Passwortänderung bei der nächsten Anmeldung verlangen (--off: erlassen)",
    )
    require.add_argument("username")
    require.add_argument("--off", action="store_true", help="Pflicht wieder aufheben")
    require.set_defaults(func=_cmd_require_password_change)

    listing = sub.add_parser("list-users", help="Benutzer auflisten")
    listing.set_defaults(func=_cmd_list_users)

    check = sub.add_parser("check", help="Konfiguration prüfen und Datenbank migrieren")
    check.set_defaults(func=_cmd_check)

    key = sub.add_parser("secret-key", help="Schlüsseldatei für Secrets prüfen oder anlegen")
    key.add_argument("--create", action="store_true", help="anlegen, falls sie fehlt")
    key.add_argument(
        "--force",
        action="store_true",
        help="auch anlegen, wenn verschlüsselte Werte da sind (die werden unlesbar)",
    )
    key.add_argument(
        "--rotate",
        action="store_true",
        help="neuen Schlüssel vorn anstellen und alle Werte neu verschlüsseln; alte bleiben lesbar",
    )
    key.set_defaults(func=_cmd_secret_key)

    cleanup = sub.add_parser(
        "portal-env-cleanup",
        help="Ins Portal übernommene Einstellungen in portal.env austragen (ohne Wert)",
    )
    cleanup.add_argument("--file", type=Path, required=True, help="die portal.env")
    cleanup.set_defaults(func=_cmd_portal_env_cleanup)

    backup = sub.add_parser("backup", help="Datenbank im laufenden Betrieb sichern und prüfen")
    backup.add_argument("--output", type=Path, help="Zielordner statt BACKUP_DIR")
    backup.add_argument("--keep", type=int, help="So viele Backups aufbewahren (mindestens 1)")
    backup.add_argument(
        "--before-update",
        metavar="VERSION",
        help="vor einem Update: Stand der bisherigen VERSION sichern, ohne Migration",
    )
    backup.set_defaults(func=_cmd_backup)

    tickets = sub.add_parser(
        "certificate-tickets",
        help="Tickets in Azure DevOps für bald ablaufende Zertifikate anlegen",
    )
    mode = tickets.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Nur anzeigen, für welche Zertifikate eines entstünde",
    )
    mode.add_argument(
        "--validate",
        action="store_true",
        help="Ein Ticket vom Server prüfen lassen, ohne es zu speichern (Zugang, Felder, Regeln)",
    )
    tickets.set_defaults(func=_cmd_certificate_tickets)

    fields = sub.add_parser(
        "import-server-fields",
        help="Produkte und Umgebung der Server aus einer CSV ergänzen; ohne --apply nur Vorschau",
    )
    fields.add_argument(
        "--csv", type=Path, required=True, help="die CSV, eine oder viele Zeilen je Server"
    )
    fields.add_argument("--apply", action="store_true", help="schreiben (sonst nur Vorschau)")
    fields.add_argument("--report", type=Path, help="alle Entscheidungen als CSV in diese Datei")
    fields.add_argument("--server-column", default="Server", help="Spalte mit dem Servernamen")
    fields.add_argument("--products-column", default="Produkte", help="Spalte für Produkte")
    fields.add_argument("--environment-column", default="Umgebung", help="Spalte für Umgebung")
    fields.add_argument(
        "--domain-column",
        default="Domäne",
        help="Spalte mit der Domäne; entscheidet, wenn ein Kurzname auf mehrere Server passt",
    )
    fields.set_defaults(func=_cmd_import_server_fields)

    template = sub.add_parser(
        "ticket-template", help="Mitgelieferte Ticket-Vorlage ausgeben (bearbeitet im Portal)"
    )
    template.add_argument(
        "--app",
        choices=("certmanager", "firewall", "adcompare"),
        default="certmanager",
        help="Vorlage welcher Anwendung",
    )
    template.add_argument("--output", type=Path, help="Datei anlegen statt ausgeben")
    template.set_defaults(func=_cmd_ticket_template)

    args = parser.parse_args(argv)
    try:
        _tolerant_console()
        # Was vor der Datei schon in der Umgebung stand, gewinnt auch beim Neueinlesen im Portal.
        args.base_env = dict(os.environ)
        if args.env_file is not None:
            apply_env_file(args.env_file)
        _configure_logging()
        return args.func(args)
    except (ConfigError, PasswordPolicyError, ValueError, OSError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
