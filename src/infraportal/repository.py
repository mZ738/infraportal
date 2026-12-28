"""Datenzugriff für Benutzer und Sitzungen des Portals."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from . import audit
from .appearance import ACCENTS, HOME_STYLE_CARDS, HOME_STYLES, MOTIONS, Look, valid_home_style
from .backgrounds import USER_CHOICES
from .db import Database, from_db_timestamp, to_db_timestamp, utc_now
from .people import names as people_names
from .security import (
    dummy_password_check,
    hash_password,
    hash_token,
    new_token,
    verify_password,
)
from .team_term import TERM
from .teamrestrictions import restricted_sql

ROLE_ADMIN = "admin"
ROLE_USER = "user"
ROLE_VIEWER = "viewer"
ROLE_TITLES = {ROLE_ADMIN: "Admin", ROLE_USER: "Benutzer", ROLE_VIEWER: "Nur-Lesen"}
# Rolle in einer Anwendung; ohne Eintrag hat ein Benutzer dort keinen Zugriff.
APP_ROLE_NONE = "none"
APP_ROLE_TITLES = {APP_ROLE_NONE: "Kein Zugriff", ROLE_VIEWER: "Nur-Lesen", ROLE_USER: "Benutzer"}
MAX_AZDO_NAME = 200
"""Wie „Zugewiesen an“ in der Anwendung Tickets (seit 3.58.0)."""

# So selten wird die letzte Aktivität geschrieben: nicht bei jedem Seitenaufruf.
_LAST_SEEN_STEP = timedelta(seconds=60)


THEMES: dict[str, str] = {
    "": "Wie das System (hell oder dunkel)",
    "light": "Hell",
    "grey": "Grau",
    "dark": "Dunkel",
}
"""Designs zur Auswahl im Konto (seit 3.16.0): Kennung → Beschriftung."""


@dataclass(frozen=True)
class User:
    id: int
    username: str
    role: str = ROLE_USER
    app_roles: tuple[tuple[str, str], ...] = ()
    """(Anwendung, Rolle) für Nicht-Admins; fehlt eine Anwendung, gibt es dort keinen Zugriff."""
    must_change_password: bool = False
    """Bis zur eigenen Passwortänderung führt jede Seite zur Konto-Seite."""
    ad_sid: str | None = None
    ad_domain: str = ""
    display_name: str = ""
    """Vor- und Nachname aus dem AD; leer bei lokalen Konten."""
    theme: str = ""
    """Gewähltes Design (seit 3.16.0): light, grey oder dark; leer = dem System folgen."""
    background: str = ""
    """Hintergrundbild (seit 3.53.0): leer = Bild der Verwaltung, none = kein Bild."""
    home_style: str = HOME_STYLE_CARDS
    """Stil der Startseite (seit 4.10.0, appearance.py): A, B oder D."""
    accent: str = ""
    """Akzentfarbe (seit 4.10.0): leer = Blau, sonst eine Kennung aus ACCENTS."""
    motion: str = ""
    """Bewegung (seit 4.10.0): leer = wie das System, off = aus."""
    teams: tuple[str, ...] | None = None
    """Seit 3.45.0: eingeschränkt auf diese Sachgebiete; None = nicht eingeschränkt. Für Admins
    immer None (teamscope.py)."""
    lead_teams: tuple[str, ...] = ()
    """Seit 3.51.0: Sachgebiete, die der Benutzer leitet (Verwaltung → Benutzer)."""

    def leads(self, team: str) -> bool:
        """Leitet der Benutzer dieses Sachgebiet? Admins gelten überall als Leitung."""
        if self.is_admin:
            return True
        wanted = team.strip().casefold()
        return any(wanted == own.casefold() for own in self.lead_teams)

    @property
    def label(self) -> str:
        """Zur Anzeige: der Name, sonst der Benutzername."""
        return self.display_name or self.username

    @property
    def look(self) -> Look:
        """Design, Akzentfarbe und Bewegung für das <html> jeder Seite (scope.PortalNav)."""
        return {"theme": self.theme, "accent": self.accent, "motion": self.motion}

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def can_write(self) -> bool:
        return self.role != ROLE_VIEWER

    def role_for(self, app: str) -> str:
        """Rolle in einer Anwendung: admin, user, viewer oder none."""
        if self.is_admin:
            return ROLE_ADMIN
        return dict(self.app_roles).get(app, APP_ROLE_NONE)

    def can_use(self, app: str) -> bool:
        return self.role_for(app) != APP_ROLE_NONE

    def within(self, app: str) -> User:
        """Derselbe Benutzer mit seiner Rolle in dieser Anwendung (für deren Seiten)."""
        role = self.role_for(app)
        return replace(self, role=ROLE_VIEWER if role == APP_ROLE_NONE else role)


@dataclass(frozen=True)
class UserRow:
    username: str
    role: str
    created_at: datetime
    app_roles: tuple[tuple[str, str], ...] = ()
    ad_account: str = ""
    must_change_password: bool = False
    last_login_at: datetime | None = None
    disabled_at: datetime | None = None
    disabled_reason: str = ""
    sessions: int = 0
    ad_label: str = ""
    """domäne\\konto, wenn der Benutzer mit einem AD-Konto verknüpft ist."""
    display_name: str = ""
    ad_groups: tuple[str, ...] = ()
    """Zugangsgruppen beim letzten Abgleich mit dem AD (seit 1.26.0)."""
    teams: tuple[str, ...] | None = None
    """Eingeschränkt auf diese Sachgebiete; None = nicht eingeschränkt. Abgeleitet aus den
    Schaltern der Sachgebiete (``teamrestrictions.py``); bei Admins immer None."""
    member_teams: tuple[str, ...] = ()
    """Seit 3.48.0: Sachgebiete, denen der Benutzer angehört, ob eingeschränkt oder nicht (auch
    bei Admins). Die Anwendung Aufgaben bietet ihn nur dort zur Auswahl an."""
    lead_teams: tuple[str, ...] = ()
    """Seit 3.51.0: Sachgebiete, die der Benutzer leitet; immer eine Teilmenge von
    ``member_teams``."""
    azdo_name: str = ""
    """Seit 3.58.0: Konto in Azure DevOps, wie „Zugewiesen an“ es annimmt; leer = keins."""

    @property
    def disabled(self) -> bool:
        return self.disabled_at is not None

    def role_for(self, app: str) -> str:
        if self.role == ROLE_ADMIN:
            return ROLE_ADMIN
        return dict(self.app_roles).get(app, APP_ROLE_NONE)


@dataclass(frozen=True)
class Session:
    user: User
    csrf_token: str
    expires_at: datetime
    ad_checked_at: datetime | None = None
    """Gesetzt bei einer Anmeldung mit dem AD-Konto: zuletzt gegen das AD geprüft."""

    @property
    def via_ad(self) -> bool:
        return self.ad_checked_at is not None


@dataclass(frozen=True)
class SessionInfo:
    """Eine Sitzung für die Übersicht; das Token selbst verlässt die Datenbank nie."""

    id: int
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    ip: str
    user_agent: str
    current: bool = False
    username: str = ""
    display_name: str = ""
    ad: bool = False
    """Für die Gesamtübersicht: wem die Sitzung gehört und ob er sich per AD anmeldet."""


# Ergebnis einer Anmeldung, für Meldung und Änderungsprotokoll.
LOGIN_OK = "ok"
LOGIN_WRONG = "fehlgeschlagen"
LOGIN_DISABLED = "gesperrt"
LOGIN_INACTIVE = "wegen Inaktivität gesperrt"
LOGIN_LOCAL_BLOCKED = "lokale Anmeldung nicht erlaubt"
LOGIN_AD_NAME = "AD-Kontoname nicht verwendbar"


class AdAccountNameError(ValueError):
    """Aus dem AD-Kontonamen lässt sich kein Benutzername des Portals bilden (seit 3.45.0)."""


_MAX_USER_AGENT = 200


class Repository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def _names_changed(self) -> None:
        """Nach dem COMMIT: Die angezeigten Namen (people.py) liest der nächste Aufruf neu."""
        people_names(self._db).forget()

    # --- Benutzer -------------------------------------------------------------------------

    def count_users(self) -> int:
        with self._db.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def create_user(
        self,
        username: str,
        password: str,
        role: str | None = None,
        *,
        apps: Iterable[str] | None = None,
        must_change_password: bool = False,
    ) -> User:
        """Ohne Angabe wird der erste Benutzer Admin, jeder weitere Benutzer.

        Ein Nicht-Admin bekommt seine Rolle in ``apps``, ohne Angabe in allen Anwendungen.
        """
        username = validate_username(username)
        if role is not None:
            _validate_role(role)
        password_hash = hash_password(password)
        granted = tuple(all_app_ids() if apps is None else apps)
        try:
            with self._db.transaction() as conn:
                audit.write_pending(conn)
                if role is None:
                    first = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
                    role = ROLE_ADMIN if first else ROLE_USER
                cursor = conn.execute(
                    "INSERT INTO users (username, password_hash, created_at, role,"
                    " must_change_password) VALUES (?, ?, ?, ?, ?)",
                    (
                        username,
                        password_hash,
                        to_db_timestamp(utc_now()),
                        role,
                        int(must_change_password),
                    ),
                )
                user_id = cursor.lastrowid or 0
                app_roles: tuple[tuple[str, str], ...] = ()
                if role != ROLE_ADMIN:
                    app_roles = tuple((app, role) for app in granted)
                    conn.executemany(
                        "INSERT INTO user_app_roles (user_id, app, role) VALUES (?, ?, ?)",
                        [(user_id, app, app_role) for app, app_role in app_roles],
                    )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Benutzer {username!r} existiert bereits") from exc
        self._names_changed()
        return User(
            id=user_id,
            username=username,
            role=role,
            app_roles=app_roles,
            must_change_password=must_change_password,
        )

    def create_first_admin(self, username: str, password: str) -> User | None:
        """Legt den ersten Admin an; None, wenn es inzwischen einen Benutzer gibt.

        Prüfung und Anlage in einer Schreibtransaktion: Von zwei gleichzeitigen Einrichtungen
        kann nur eine gewinnen.
        """
        username = validate_username(username)
        password_hash = hash_password(password)
        with self._db.transaction() as conn:
            if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
                return None
            cursor = conn.execute(
                "INSERT INTO users (username, password_hash, created_at, role) VALUES (?, ?, ?, ?)",
                (username, password_hash, to_db_timestamp(utc_now()), ROLE_ADMIN),
            )
        self._names_changed()
        return User(id=cursor.lastrowid or 0, username=username, role=ROLE_ADMIN)

    def set_role(self, username: str, role: str) -> None:
        """Beendet die Sitzungen: Neue Rechte gelten nur mit neuer Sitzung."""
        _validate_role(role)
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            row = conn.execute(
                "SELECT id, role, disabled_at FROM users WHERE username = ?", (username,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username!r} existiert nicht")
            if (
                row["role"] == ROLE_ADMIN
                and role != ROLE_ADMIN
                and row["disabled_at"] is None
                and _admin_count(conn) == 1
            ):
                raise ValueError("Der letzte Admin kann seine Rolle nicht abgeben")
            conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, row["id"]))
            if role == ROLE_ADMIN:
                conn.execute("DELETE FROM user_app_roles WHERE user_id = ?", (row["id"],))
            elif row["role"] == ROLE_ADMIN:
                # Ein Admin hatte alle Anwendungen: Er behält sie mit der neuen Rolle.
                conn.executemany(
                    "INSERT OR REPLACE INTO user_app_roles (user_id, app, role) VALUES (?, ?, ?)",
                    [(row["id"], app, role) for app in all_app_ids()],
                )
            else:
                # Benutzer ↔ Nur-Lesen gilt für alle Anwendungen, auf die er Zugriff hat.
                conn.execute(
                    "UPDATE user_app_roles SET role = ? WHERE user_id = ?", (role, row["id"])
                )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))

    def set_app_role(self, username: str, app: str, role: str) -> None:
        """Rolle in einer Anwendung: user, viewer oder none (kein Zugriff). Gilt sofort."""
        if role not in APP_ROLE_TITLES:
            raise ValueError(
                f"Unbekannte Rolle {role!r}; möglich sind {', '.join(APP_ROLE_TITLES)}"
            )
        if app not in all_app_ids():
            raise ValueError(
                f"Unbekannte Anwendung {app!r}; möglich sind {', '.join(all_app_ids())}"
            )
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            row = conn.execute(
                "SELECT id, role FROM users WHERE username = ?", (username,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username!r} existiert nicht")
            if row["role"] == ROLE_ADMIN:
                raise ValueError("Admins haben Zugriff auf alle Anwendungen")
            if role == APP_ROLE_NONE:
                conn.execute(
                    "DELETE FROM user_app_roles WHERE user_id = ? AND app = ?", (row["id"], app)
                )
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO user_app_roles (user_id, app, role) VALUES (?, ?, ?)",
                    (row["id"], app, role),
                )

    def ad_account(self, user_id: int) -> str:
        """AD-Kontoname des Benutzers (für AD-Aufträge als StartUser), leer wenn keiner."""
        with self._db.connect() as conn:
            row = conn.execute("SELECT ad_account FROM users WHERE id = ?", (user_id,)).fetchone()
        return row["ad_account"] if row else ""

    def set_ad_account(self, username: str, account: str) -> None:
        account = account.strip()
        if len(account) > 104 or any(c in account for c in '"/[]:;|=+*?<>,'):
            raise ValueError(
                "Der AD-Kontoname ist ungültig (höchstens 104 Zeichen, ohne Sonderzeichen)"
            )
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            row = conn.execute(
                "SELECT ad_account, ad_sid FROM users WHERE username = ?", (username,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username!r} existiert nicht")
            # Seit 1.25.1: Bei einem AD-Benutzer kommt das Konto aus der Anmeldung. Ein anderes
            # stünde sonst als StartUser in AD-Aufträgen und löste die Verknüpfung.
            if row["ad_sid"] and account.casefold() != row["ad_account"].casefold():
                raise ValueError(
                    f"{username} meldet sich mit dem AD an; das AD-Konto lässt sich nicht ändern"
                )
            conn.execute("UPDATE users SET ad_account = ? WHERE username = ?", (account, username))
        self._names_changed()

    def set_azdo_name(self, username: str, name: str) -> None:
        """Seit 3.58.0: Konto des Benutzers in Azure DevOps (``DOMÄNE\\konto``, E-Mail-Adresse
        oder Anzeigename, wie „Zugewiesen an“ es annimmt). Leer nimmt ihn aus der Auswahl der
        Anwendung Tickets; auch AD-Benutzer bekommen ihn hier, nicht aus der Anmeldung."""
        name = " ".join(name.split())
        if len(name) > MAX_AZDO_NAME or not name.isprintable():
            raise ValueError(
                f"Der Name in Azure DevOps ist ungültig (höchstens {MAX_AZDO_NAME} Zeichen)"
            )
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            cursor = conn.execute(
                "UPDATE users SET azdo_name = ? WHERE username = ?", (name, username)
            )
            if cursor.rowcount == 0:
                raise ValueError(f"Benutzer {username!r} existiert nicht")

    def azdo_name_of(self, username: str) -> str:
        """Seit 4.6.0: das eingetragene Konto in Azure DevOps, leer ohne Eintrag."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT azdo_name FROM users WHERE username = ?", (username,)
            ).fetchone()
        return row["azdo_name"] if row else ""

    def azdo_people(self) -> list[tuple[str, str]]:
        """Seit 3.58.0: (Anzeige, Konto in Azure DevOps) aller nicht gesperrten Benutzer mit
        eingetragenem Konto, nach Anzeige sortiert. Anzeige ist der Name aus dem AD, sonst der
        Benutzername."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT username, display_name, azdo_name FROM users"
                " WHERE azdo_name != '' AND disabled_at IS NULL"
            ).fetchall()
        people = [(row["display_name"] or row["username"], row["azdo_name"]) for row in rows]
        return sorted(people, key=lambda person: (person[0].casefold(), person[1].casefold()))

    def user_rows(self) -> list[UserRow]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, username, role, created_at, ad_account, must_change_password,"  # noqa: S608 - fester Ausdruck
                " last_login_at, disabled_at, disabled_reason, ad_sid, ad_domain, display_name,"
                f" ad_groups, {restricted_sql('users')} AS teams_restricted, azdo_name,"
                " (SELECT COUNT(*) FROM sessions s WHERE s.user_id = users.id AND s.expires_at > ?)"
                " AS sessions FROM users ORDER BY username COLLATE NOCASE",
                (to_db_timestamp(utc_now()),),
            ).fetchall()
            roles = _all_app_roles(conn)
            teams = _all_user_teams(conn)
            leads = _all_user_teams(conn, leads=True)
        return [
            UserRow(
                row["username"],
                row["role"],
                from_db_timestamp(row["created_at"]),
                roles.get(row["id"], ()),
                row["ad_account"],
                bool(row["must_change_password"]),
                _optional_time(row["last_login_at"]),
                _optional_time(row["disabled_at"]),
                row["disabled_reason"],
                row["sessions"],
                f"{row['ad_domain']}\\{row['ad_account']}" if row["ad_sid"] else "",
                row["display_name"],
                _json_names(row["ad_groups"]),
                teams.get(row["id"], ()) if row["teams_restricted"] else None,
                teams.get(row["id"], ()),
                leads.get(row["id"], ()),
                row["azdo_name"],
            )
            for row in rows
        ]

    def member_teams(self, user_id: int) -> tuple[str, ...]:
        """Sachgebiete, denen der Benutzer angehört, ob eingeschränkt oder nicht."""
        with self._db.connect() as conn:
            return _user_teams(conn, user_id)

    def set_teams(
        self,
        username: str,
        teams: tuple[str, ...] | None,
        *,
        leads: tuple[str, ...] = (),
    ) -> None:
        """Sachgebiete des Benutzers setzen; None = keine. Das ist die Zugehörigkeit. Ob der
        Benutzer dadurch eingeschränkt ist, folgt seit Migration 134 aus dem Schalter der
        Sachgebiete (``teamrestrictions.py``), nicht mehr aus einer Angabe am Benutzer. Gilt
        mit der nächsten Anfrage. ``leads`` (seit 3.51.0): Sachgebiete, die der Benutzer
        leitet; nur solche, denen er angehört."""
        clean: dict[str, str] = {}
        for team in teams or ():
            text = " ".join(team.split())
            if text:
                clean.setdefault(text.casefold(), text)
        leading = {" ".join(team.split()).casefold() for team in leads}
        if leading - set(clean):
            raise ValueError(f"Leitung setzt voraus, dass der Benutzer zum {TERM.one} gehört.")
        with self._db.transaction() as conn:
            row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username} gibt es nicht")
            conn.execute("DELETE FROM user_teams WHERE user_id = ?", (row["id"],))
            conn.executemany(
                "INSERT INTO user_teams (user_id, team, leads) VALUES (?, ?, ?)",
                [(row["id"], team, 1 if key in leading else 0) for key, team in clean.items()],
            )

    def set_password(
        self, username: str, password: str, *, must_change_password: bool = False
    ) -> None:
        """Setzt das Passwort. ``must_change_password`` verlangt die nächste Änderung durch den
        Benutzer selbst; ohne Angabe ist eine solche Pflicht damit erfüllt."""
        password_hash = hash_password(password)
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            row = conn.execute(
                "SELECT id, ad_sid FROM users WHERE username = ?", (username,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username!r} existiert nicht")
            if row["ad_sid"]:
                # Seit 1.25.1: Ein AD-Benutzer meldet sich nie lokal an (local_role), ein lokales
                # Passwort hätte keine Wirkung.
                raise ValueError(
                    f"{username} meldet sich mit dem AD an und hat kein Portal-Passwort"
                )
            conn.execute(
                "UPDATE users SET password_hash = ?, must_change_password = ? WHERE id = ?",
                (password_hash, int(must_change_password), row[0]),
            )
            # Bestehende Sitzungen beenden, damit ein kompromittiertes Passwort nicht weiterwirkt.
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (row[0],))

    def user_for_ad(
        self,
        sid: str,
        sam: str,
        domain: str,
        *,
        link_by_name: bool = False,
        display_name: str = "",
        groups: tuple[str, ...] | None = None,
    ) -> tuple[User, str]:
        """Der Portal-Benutzer zu einem AD-Konto und wie er gefunden wurde.

        Zuerst über die SID. Mit ``link_by_name`` (nur sinnvoll, wenn genau eine Domäne erlaubt ist,
        denn ``ad_account`` kennt keine Domäne) sonst ein noch nicht verknüpfter, nicht gesperrter
        Benutzer mit diesem AD-Kontonamen, genau einer; er behält seine Rollen. Sonst ein neuer
        Benutzer ohne Anwendungen und Rechte.
        """
        # Seit 2026-12-17: scrypt braucht rund 128 MiB und Zeit; nicht unter der Schreibsperre.
        # Den Ersatz-Hash braucht nur die Verknüpfung über den Namen, also nur ohne Treffer per SID.
        replacement_hash = ""
        if link_by_name:
            with self._db.connect() as conn:
                known = conn.execute("SELECT 1 FROM users WHERE ad_sid = ?", (sid,)).fetchone()
            if known is None:
                replacement_hash = hash_password(new_token())
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT username, disabled_at FROM users WHERE ad_sid = ?", (sid,)
            ).fetchone()
            how = "vorhanden"
            if row is None and link_by_name:
                rows = conn.execute(
                    "SELECT id, username, disabled_at, role FROM users"
                    " WHERE ad_sid IS NULL AND ad_account = ? COLLATE NOCASE",
                    (sam,),
                ).fetchall()
                if len(rows) == 1 and rows[0]["disabled_at"] is None:
                    conn.execute(
                        "UPDATE users SET ad_sid = ?, ad_domain = ? WHERE id = ?",
                        (sid, domain, rows[0]["id"]),
                    )
                    if rows[0]["role"] != ROLE_ADMIN:
                        # Ab jetzt entscheidet das AD: Das bisherige Portal-Passwort gilt nicht
                        # mehr, sonst käme ein im AD gesperrtes Konto damit weiter herein.
                        # Admins behalten es als Notfallzugang.
                        # Ohne vorab berechneten Hash nur, wenn die SID zwischen beiden
                        # Abfragen verschwand.
                        conn.execute(
                            "UPDATE users SET password_hash = ? WHERE id = ?",
                            (replacement_hash or hash_password(new_token()), rows[0]["id"]),
                        )
                    row, how = rows[0], "verknüpft"
        if row is None:
            row = self._create_ad_user(sid, sam, domain, password_hash=replacement_hash)
            how = "angelegt"
        if row["disabled_at"] is not None:
            raise ValueError("gesperrt")
        if display_name:
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE users SET display_name = ? WHERE username = ?",
                    (display_name, row["username"]),
                )
        self._names_changed()
        if groups is not None:
            self.set_ad_groups(row["username"], groups)
        with self._db.connect() as conn:
            user_row = conn.execute(
                "SELECT id, username, role, must_change_password, display_name FROM users"
                " WHERE username = ?",
                (row["username"],),
            ).fetchone()
            app_roles = _app_roles(conn, user_row["id"])
        user = User(
            id=user_row["id"],
            username=user_row["username"],
            role=user_row["role"],
            app_roles=app_roles,
            must_change_password=bool(user_row["must_change_password"]),
            ad_sid=sid,
            ad_domain=domain,
            display_name=user_row["display_name"],
        )
        return user, how

    def _create_ad_user(self, sid: str, sam: str, domain: str, *, password_hash: str = ""):
        """Legt den Benutzer an. Gewinnt eine gleichzeitige Erstanmeldung, gilt deren Benutzer.

        Seit 2026-12-17 in einer Schreibtransaktion: SID prüfen, freien Namen suchen und den
        Benutzer samt SID anlegen. Vorher lagen Namenssuche, Anlage und SID in getrennten
        Schritten, und eine gleichzeitige Anlage desselben Namens ließ die Anmeldung scheitern.
        Der Hash des Zufallspassworts (``password_hash``, sonst neu) entsteht vor der Sperre.
        """
        password_hash = password_hash or hash_password(new_token())
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT username, disabled_at FROM users WHERE ad_sid = ?", (sid,)
            ).fetchone()
            if row is not None:
                return row
            taken = {r[0].lower() for r in conn.execute("SELECT username FROM users")}
            name = self._free_username(taken, sam, domain)
            conn.execute(
                "INSERT INTO users (username, password_hash, created_at, role,"
                " must_change_password, ad_sid, ad_domain, ad_account)"
                " VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
                (name, password_hash, to_db_timestamp(utc_now()), ROLE_USER, sid, domain, sam),
            )
        return {"username": name, "disabled_at": None}

    @staticmethod
    def _free_username(taken: set[str], sam: str, domain: str) -> str:
        """Ein freier Benutzername aus dem AD-Kontonamen; ``taken`` in Kleinbuchstaben.

        Seit 3.45.0 werden Zeichen außerhalb der Benutzernamen-Regel durch ``_`` ersetzt; der
        AD-Kontoname selbst bleibt unverändert in ``ad_account``. Bis dahin endete ein solcher
        Name in einem ValueError, und die Anmeldung meldete „gesperrt“.
        """
        safe_sam = _safe_name(sam)
        safe_domain = _safe_name(domain)
        base = safe_sam if len(safe_sam) >= 3 else f"{safe_sam}@{safe_domain}"
        candidates = [base, f"{safe_sam}@{safe_domain}"]
        candidates += [f"{safe_sam}{number}" for number in range(2, 100)]
        for candidate in candidates:
            if candidate.lower() in taken or len(candidate) > 64:
                continue
            try:
                return validate_username(candidate)
            except ValueError:
                continue
        raise AdAccountNameError(f"Kein freier Benutzername für {sam}")

    def set_must_change_password(self, username: str, required: bool) -> None:
        """Verlangt (oder erlässt) die Passwortänderung bei der nächsten Anmeldung.

        Laufende Sitzungen merken es beim nächsten Seitenaufruf, sie bleiben bestehen.
        """
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            row = conn.execute(
                "SELECT ad_sid FROM users WHERE username = ?", (username,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username!r} existiert nicht")
            # Seit 1.25.1 nicht für AD-Benutzer; aufheben bleibt möglich (Altbestand).
            if required and row["ad_sid"]:
                raise ValueError(
                    f"{username} meldet sich mit dem AD an und hat kein Portal-Passwort"
                )
            conn.execute(
                "UPDATE users SET must_change_password = ? WHERE username = ?",
                (int(required), username),
            )

    def set_disabled(self, username: str, disabled: bool, reason: str = "") -> None:
        """Sperrt ein Konto (Sitzungen enden sofort) oder gibt es wieder frei.

        Nach dem Freigeben beginnt die Frist für inaktive Konten neu.
        """
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            row = conn.execute(
                "SELECT id, role, disabled_at FROM users WHERE username = ?", (username,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username!r} existiert nicht")
            if disabled:
                if (
                    row["role"] == ROLE_ADMIN
                    and row["disabled_at"] is None
                    and _admin_count(conn) == 1
                ):
                    raise ValueError("Der letzte aktive Admin kann nicht gesperrt werden")
                conn.execute(
                    "UPDATE users SET disabled_at = COALESCE(disabled_at, ?), disabled_reason = ?"
                    " WHERE id = ?",
                    (now, reason, row["id"]),
                )
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
                # Seit 4.10.0: Das eigene Zugriffstoken für Azure DevOps geht mit der Sperre.
                conn.execute("DELETE FROM user_devops_tokens WHERE user_id = ?", (row["id"],))
            else:
                conn.execute(
                    "UPDATE users SET disabled_at = NULL, disabled_reason = '', reactivated_at = ?"
                    " WHERE id = ?",
                    (now, row["id"]),
                )

    def delete_user(self, username: str) -> None:
        """Entfernt den Zugang zum Portal (Sitzungen enden sofort, ON DELETE CASCADE)."""
        with self._db.transaction() as conn:
            audit.write_pending(conn)
            row = conn.execute(
                "SELECT role, disabled_at FROM users WHERE username = ?", (username,)
            ).fetchone()
            others = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 1
            active_admin = (
                row is not None and row["role"] == ROLE_ADMIN and row["disabled_at"] is None
            )
            if active_admin and others and _admin_count(conn) == 1:
                raise ValueError("Der letzte Admin kann nicht gelöscht werden")
            deleted = conn.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount
            if not deleted:
                # Seit 3.70.2 in der Transaktion: Der Protokolleintrag rollt mit zurück.
                raise ValueError(f"Benutzer {username!r} existiert nicht")
        self._names_changed()

    def list_users(self) -> list[str]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT username FROM users ORDER BY username COLLATE NOCASE")
            return [row["username"] for row in rows]

    def authenticate(self, username: str, password: str) -> User | None:
        """Der Benutzer zu Name und Passwort; None auch für gesperrte Konten."""
        return self.check_login(username, password)[0]

    def check_login(
        self,
        username: str,
        password: str,
        *,
        inactive_days: int = 0,
        now: datetime | None = None,
    ) -> tuple[User | None, str]:
        """Prüft eine Anmeldung. Ein Konto ohne Anmeldung seit ``inactive_days`` Tagen wird dabei
        gesperrt; Admins sind davon ausgenommen, damit sich niemand aussperrt. Gesperrt und
        inaktiv meldet nur, wer das richtige Passwort kennt."""
        now = now or utc_now()
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT id, username, password_hash, role, must_change_password, created_at,"
                " last_login_at, disabled_at, reactivated_at FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        if row is None:
            dummy_password_check(password)
            return None, LOGIN_WRONG
        if not verify_password(password, row["password_hash"]):
            return None, LOGIN_WRONG
        if row["disabled_at"] is not None:
            return None, LOGIN_DISABLED
        if inactive_days > 0 and row["role"] != ROLE_ADMIN:
            since = max(
                from_db_timestamp(value)
                for value in (row["created_at"], row["last_login_at"], row["reactivated_at"])
                if value
            )
            if now - since > timedelta(days=inactive_days):
                self.set_disabled(
                    row["username"], True, f"keine Anmeldung seit mehr als {inactive_days} Tagen"
                )
                return None, LOGIN_INACTIVE
        with self._db.connect() as conn:
            app_roles = _app_roles(conn, row["id"])
        user = User(
            id=row["id"],
            username=row["username"],
            role=row["role"],
            app_roles=app_roles,
            must_change_password=bool(row["must_change_password"]),
        )
        return user, LOGIN_OK

    def local_role(self, username: str) -> str | None:
        """Rolle eines lokalen, nicht mit dem AD verknüpften Kontos dieses Namens, sonst None."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT role FROM users WHERE username = ? AND ad_sid IS NULL", (username,)
            ).fetchone()
        return row["role"] if row else None

    def record_login(self, user: User, now: datetime | None = None) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE users SET last_login_at = ? WHERE id = ?",
                (to_db_timestamp(now or utc_now()), user.id),
            )

    # --- Sitzungen ------------------------------------------------------------------------

    def create_session(
        self,
        user: User,
        ttl: timedelta,
        *,
        ip: str = "",
        user_agent: str = "",
        via_ad: bool = False,
    ) -> tuple[str, Session]:
        token = new_token()
        now = utc_now()
        session = Session(
            user=user,
            csrf_token=new_token(),
            expires_at=now + ttl,
            ad_checked_at=now if via_ad else None,
        )
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (to_db_timestamp(now),))
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at,"
                " ip, user_agent, ad_checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    hash_token(token),
                    user.id,
                    session.csrf_token,
                    to_db_timestamp(now),
                    to_db_timestamp(session.expires_at),
                    ip[:64],
                    " ".join(user_agent.split())[:_MAX_USER_AGENT],
                    to_db_timestamp(now) if via_ad else None,
                ),
            )
        return token, session

    def set_theme(self, username: str, theme: str) -> None:
        """Design des Kontos; gilt sofort in allen seinen Sitzungen."""
        if theme not in THEMES:
            raise ValueError("Unbekanntes Design")
        with self._db.transaction() as conn:
            conn.execute("UPDATE users SET theme = ? WHERE username = ?", (theme, username))

    def set_background(self, username: str, choice: str) -> None:
        """Hintergrundbild des Kontos (seit 3.53.0): leer = Bild der Verwaltung, none = keins."""
        if choice not in USER_CHOICES:
            raise ValueError("Unbekannte Wahl")
        with self._db.transaction() as conn:
            conn.execute("UPDATE users SET background = ? WHERE username = ?", (choice, username))

    def set_appearance(
        self,
        username: str,
        *,
        home_style: str | None = None,
        accent: str | None = None,
        motion: str | None = None,
    ) -> None:
        """Stil der Startseite, Akzentfarbe und Bewegung des Kontos (seit 4.10.0); None lässt
        den Wert stehen. Gilt sofort in allen Sitzungen des Kontos."""
        for value, allowed in ((home_style, HOME_STYLES), (accent, ACCENTS), (motion, MOTIONS)):
            if value is not None and value not in allowed:
                raise ValueError("Unbekannte Wahl")
        with self._db.transaction() as conn:
            if home_style is not None:
                conn.execute(
                    "UPDATE users SET home_style = ? WHERE username = ?", (home_style, username)
                )
            if accent is not None:
                conn.execute("UPDATE users SET accent = ? WHERE username = ?", (accent, username))
            if motion is not None:
                conn.execute("UPDATE users SET motion = ? WHERE username = ?", (motion, username))

    def set_start_page(self, username: str, path: str) -> None:
        """Standardseite des Kontos (seit 4.7.0): ein Pfad aus der Auswahl unter „Konto“, leer =
        Startseite. Ob der Benutzer die Seite wählen darf, prüft die Oberfläche vorher und bei
        jeder Anmeldung erneut (web/start_page.py)."""
        with self._db.transaction() as conn:
            conn.execute("UPDATE users SET start_page = ? WHERE username = ?", (path, username))

    def start_page_of(self, username: str) -> str:
        """Seit 4.7.0: die gewählte Standardseite, leer ohne Wahl."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT start_page FROM users WHERE username = ?", (username,)
            ).fetchone()
        return row["start_page"] if row else ""

    def active_user(self, user_id: int) -> User | None:
        """Der Benutzer mit Rollen und Sachgebieten wie in einer Sitzung; None, wenn es ihn
        nicht gibt oder er gesperrt ist (seit 3.53.0, Anmeldung mit Token in der Anwendung Git)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT id, username, role, must_change_password, ad_sid, ad_domain,"  # noqa: S608 - fester Ausdruck
                f" display_name, {restricted_sql('users')} AS teams_restricted FROM users"
                " WHERE id = ? AND disabled_at IS NULL",
                (user_id,),
            ).fetchone()
            if row is None:
                return None
            restricted = row["teams_restricted"] and row["role"] != ROLE_ADMIN
            return User(
                id=row["id"],
                username=row["username"],
                role=row["role"],
                app_roles=_app_roles(conn, row["id"]),
                must_change_password=bool(row["must_change_password"]),
                ad_sid=row["ad_sid"],
                ad_domain=row["ad_domain"],
                display_name=row["display_name"],
                teams=_user_teams(conn, row["id"]) if restricted else None,
                lead_teams=_user_teams(conn, row["id"], leads=True),
            )

    def get_session(self, token: str, *, idle: timedelta | None = None) -> Session | None:
        """Die gültige Sitzung. Mit ``idle`` endet sie außerdem nach so langer Inaktivität."""
        now = utc_now()
        token_hash = hash_token(token)
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT s.csrf_token, s.expires_at, s.created_at,"  # noqa: S608 - fester Ausdruck
                " COALESCE(s.last_seen_at, s.created_at) AS last_seen,"
                " s.ad_checked_at, u.id AS user_id, u.username, u.role, u.must_change_password,"
                " u.ad_sid, u.ad_domain, u.display_name, u.theme, u.background,"
                " u.home_style, u.accent, u.motion,"
                f" {restricted_sql('u')} AS teams_restricted"
                " FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled_at IS NULL",
                (token_hash, to_db_timestamp(now)),
            ).fetchone()
            app_roles = _app_roles(conn, row["user_id"]) if row is not None else ()
            teams = (
                _user_teams(conn, row["user_id"])
                if row is not None and row["teams_restricted"] and row["role"] != ROLE_ADMIN
                else None
            )
            lead_teams = _user_teams(conn, row["user_id"], leads=True) if row is not None else ()
        if row is None:
            return None
        last_seen = from_db_timestamp(row["last_seen"])
        if idle is not None and now - last_seen >= idle:
            self.delete_session(token)
            return None
        # Höchstens die halbe Frist warten: Bei SESSION_IDLE_MINUTES=1 endete die Sitzung bis
        # 2.6.3 trotz Aktivität nach 60 Sekunden, weil der Zeitpunkt erst dann geschrieben wurde.
        if idle is not None and now - last_seen >= min(_LAST_SEEN_STEP, idle / 2):
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                    (to_db_timestamp(now), token_hash),
                )
        return Session(
            user=User(
                id=row["user_id"],
                username=row["username"],
                role=row["role"],
                app_roles=app_roles,
                must_change_password=bool(row["must_change_password"]),
                ad_sid=row["ad_sid"],
                ad_domain=row["ad_domain"],
                display_name=row["display_name"],
                theme=row["theme"] if row["theme"] in THEMES else "",
                background=row["background"] if row["background"] in USER_CHOICES else "",
                home_style=valid_home_style(row["home_style"]),
                accent=row["accent"] if row["accent"] in ACCENTS else "",
                motion=row["motion"] if row["motion"] in MOTIONS else "",
                teams=teams,
                lead_teams=lead_teams,
            ),
            csrf_token=row["csrf_token"],
            expires_at=from_db_timestamp(row["expires_at"]),
            ad_checked_at=_optional_time(row["ad_checked_at"]),
        )

    def set_ad_groups(self, username: str, groups: tuple[str, ...]) -> None:
        """Zugangsgruppen aus dem letzten Abgleich mit dem AD (Anmeldung, Nachprüfung)."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE users SET ad_groups = ? WHERE username = ?",
                (json.dumps(list(groups), ensure_ascii=False), username),
            )

    def mark_ad_checked(self, token: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET ad_checked_at = ? WHERE token_hash = ?",
                (to_db_timestamp(utc_now()), hash_token(token)),
            )

    def delete_session(self, token: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))

    def list_sessions(
        self, username: str, *, current_token: str | None = None
    ) -> list[SessionInfo]:
        """Die gültigen Sitzungen eines Benutzers, die zuletzt genutzte zuerst."""
        current = hash_token(current_token) if current_token else None
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.rowid AS id, s.token_hash, s.created_at, s.expires_at, s.ip,"
                " s.user_agent,"
                " COALESCE(s.last_seen_at, s.created_at) AS last_seen"
                " FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE u.username = ? AND s.expires_at > ? ORDER BY last_seen DESC",
                (username, to_db_timestamp(utc_now())),
            ).fetchall()
        return [
            SessionInfo(
                id=row["id"],
                created_at=from_db_timestamp(row["created_at"]),
                last_seen_at=from_db_timestamp(row["last_seen"]),
                expires_at=from_db_timestamp(row["expires_at"]),
                ip=row["ip"],
                user_agent=row["user_agent"],
                current=row["token_hash"] == current,
            )
            for row in rows
        ]

    def count_open_sessions(self) -> tuple[int, int]:
        """(gültige Sitzungen, Benutzer mit mindestens einer) für die Gesamtübersicht."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n, COUNT(DISTINCT user_id) AS u FROM sessions"
                " WHERE expires_at > ?",
                (to_db_timestamp(utc_now()),),
            ).fetchone()
        return row["n"], row["u"]

    def open_sessions(
        self, *, current_token: str | None = None, limit: int = 200, offset: int = 0
    ) -> list[SessionInfo]:
        """Alle gültigen Sitzungen aller Benutzer, die zuletzt aktive zuerst."""
        current = hash_token(current_token) if current_token else None
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.rowid AS id, s.token_hash, s.created_at, s.expires_at, s.ip,"
                " s.user_agent, u.username, u.display_name, u.ad_sid,"
                " COALESCE(s.last_seen_at, s.created_at) AS last_seen"
                " FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.expires_at > ? ORDER BY last_seen DESC, s.rowid DESC"
                " LIMIT ? OFFSET ?",
                (to_db_timestamp(utc_now()), limit, offset),
            ).fetchall()
        return [
            SessionInfo(
                id=row["id"],
                created_at=from_db_timestamp(row["created_at"]),
                last_seen_at=from_db_timestamp(row["last_seen"]),
                expires_at=from_db_timestamp(row["expires_at"]),
                ip=row["ip"],
                user_agent=row["user_agent"],
                current=row["token_hash"] == current,
                username=row["username"],
                display_name=row["display_name"],
                ad=row["ad_sid"] is not None,
            )
            for row in rows
        ]

    def end_session_by_id(
        self, session_id: int, *, keep_token: str | None = None, owner: str | None = None
    ) -> str | None:
        """Beendet eine Sitzung, nie die eigene; liefert den Benutzernamen, None wenn es sie nicht
        (mehr) gibt.

        ``owner`` ist der Benutzer, dessen Sitzung die Seite gezeigt hat: Die Nummer (rowid)
        vergibt SQLite neu, nach Ab- und Anmelden kann sie eine andere Sitzung meinen.
        """
        keep = hash_token(keep_token) if keep_token else ""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT u.username FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.rowid = ? AND s.token_hash != ?",
                (session_id, keep),
            ).fetchone()
            if row is None or (owner is not None and row["username"] != owner):
                return None
            conn.execute("DELETE FROM sessions WHERE rowid = ?", (session_id,))
        return row["username"]

    def end_sessions(
        self, username: str, *, session_id: int | None = None, keep_token: str | None = None
    ) -> int:
        """Beendet eine Sitzung (``session_id``) oder alle, auf Wunsch außer der eigenen."""
        keep = hash_token(keep_token) if keep_token else ""
        with self._db.transaction() as conn:
            row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
            if row is None:
                raise ValueError(f"Benutzer {username!r} existiert nicht")
            if session_id is not None:
                return conn.execute(
                    "DELETE FROM sessions WHERE rowid = ? AND user_id = ? AND token_hash != ?",
                    (session_id, row["id"], keep),
                ).rowcount
            return conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (row["id"], keep)
            ).rowcount


def all_app_ids() -> tuple[str, ...]:
    """Alle Anwendungen, die es gibt (nicht nur die eingeschalteten)."""
    from .config import KNOWN_APPS  # spät, sonst Import-Kreis über config

    return tuple(app.id for app in KNOWN_APPS)


def _app_roles(conn: sqlite3.Connection, user_id: int) -> tuple[tuple[str, str], ...]:
    rows = conn.execute(
        "SELECT app, role FROM user_app_roles WHERE user_id = ? ORDER BY app", (user_id,)
    ).fetchall()
    return tuple((row["app"], row["role"]) for row in rows)


def _user_teams(conn: sqlite3.Connection, user_id: int, *, leads: bool = False) -> tuple[str, ...]:
    """Sachgebiete des Benutzers; mit ``leads`` nur die, die er leitet (seit 3.51.0)."""
    rows = conn.execute(
        "SELECT team FROM user_teams WHERE user_id = ? AND leads >= ? ORDER BY team COLLATE NOCASE",
        (user_id, 1 if leads else 0),
    ).fetchall()
    return tuple(row["team"] for row in rows)


def _all_user_teams(conn: sqlite3.Connection, *, leads: bool = False) -> dict[int, tuple[str, ...]]:
    result: dict[int, list[str]] = {}
    for row in conn.execute(
        "SELECT user_id, team FROM user_teams WHERE leads >= ? ORDER BY team COLLATE NOCASE",
        (1 if leads else 0,),
    ):
        result.setdefault(row["user_id"], []).append(row["team"])
    return {user_id: tuple(teams) for user_id, teams in result.items()}


def _all_app_roles(conn: sqlite3.Connection) -> dict[int, tuple[tuple[str, str], ...]]:
    result: dict[int, list[tuple[str, str]]] = {}
    for row in conn.execute("SELECT user_id, app, role FROM user_app_roles ORDER BY app"):
        result.setdefault(row["user_id"], []).append((row["app"], row["role"]))
    return {user_id: tuple(roles) for user_id, roles in result.items()}


def _validate_role(role: str) -> None:
    if role not in ROLE_TITLES:
        raise ValueError(f"Unbekannte Rolle {role!r}; möglich sind {', '.join(ROLE_TITLES)}")


def _admin_count(conn: sqlite3.Connection) -> int:
    """Aktive Admins: Ein gesperrter Admin hilft nicht, wenn alle anderen weg sind."""
    return conn.execute(
        "SELECT COUNT(*) FROM users WHERE role = ? AND disabled_at IS NULL", (ROLE_ADMIN,)
    ).fetchone()[0]


def _optional_time(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


def _safe_name(value: str) -> str:
    """Zeichen außerhalb der Benutzernamen-Regel durch ``_`` ersetzt."""
    return "".join(c if c.isalnum() or c in "._-@" else "_" for c in value.strip())


def validate_username(username: str) -> str:
    cleaned = username.strip()
    if not 3 <= len(cleaned) <= 64:
        raise ValueError("Der Benutzername muss 3 bis 64 Zeichen lang sein")
    if not all(c.isalnum() or c in "._-@" for c in cleaned):
        raise ValueError("Der Benutzername darf nur Buchstaben, Ziffern und . _ - @ enthalten")
    return cleaned


def _json_names(raw: str | None) -> tuple[str, ...]:
    """JSON-Liste aus der Datenbank; Unlesbares zählt als leer."""
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return ()
    return tuple(str(v) for v in value) if isinstance(value, list) else ()
