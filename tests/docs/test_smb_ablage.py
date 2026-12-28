"""Dokumentation über SMB mit eigenem Konto (seit 3.54.0).

``smbclient`` wird durch eine Nachbildung ersetzt, die UNC-Pfade auf einen lokalen Ordner
abbildet und Fehler so meldet wie die Bibliothek: ``OSError`` mit errno, nie als
``FileExistsError`` oder ``FileNotFoundError``.
"""

from __future__ import annotations

import io
import os
import sys
import types
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.docs import files as files_module
from infraportal.docs.export import write_zip
from infraportal.docs.files import LOGIN_PAUSE_SECONDS, LocalFiles, SmbFiles, files_for
from infraportal.docs.store import ConflictError, Store, StoreError
from infraportal.host import PortalHost
from infraportal.integrations.smb import errors as smb_errors
from infraportal.runtime_settings import SECRET_TARGETS, SettingsStore, resolve_settings

from ..conftest import base_env, csrf_from, login

UNC = "\\\\fileserver\\doku"
SECRET = "nur-ein-testpasswort-1"


class _Entry:
    def __init__(self, path: Path) -> None:
        self.name = path.name
        self.path = str(path)
        self._path = path

    def is_dir(self) -> bool:
        return self._path.is_dir()

    def is_file(self) -> bool:
        return self._path.is_file()

    def is_symlink(self) -> bool:
        return self._path.is_symlink()

    def stat(self) -> os.stat_result:
        return self._path.stat()


class FakeSmb(types.ModuleType):
    """Nachbildung der benutzten Teile von ``smbclient``."""

    def __init__(self, base: Path) -> None:
        super().__init__("smbclient")
        self.base = base
        self.calls: list[dict[str, Any]] = []
        self.fail: Exception | None = None
        self.resets = 0
        self.registers = 0

    def _local(self, path: str, kwargs: dict[str, Any]) -> Path:
        self.calls.append(kwargs)
        if self.fail is not None:
            raise self.fail
        assert path.casefold().startswith(UNC.casefold()), path
        return self.base.joinpath(*[p for p in path[len(UNC) :].split("\\") if p])

    @staticmethod
    def _oserror(exc: OSError) -> OSError:
        # Wie SMBOSError: nur OSError mit errno, keine Unterklasse.
        return OSError(exc.errno, "STATUS_X")

    def register_session(self, server: str, **kwargs: Any) -> None:
        self.registers += 1
        self.calls.append(kwargs)
        if self.fail is not None:
            raise self.fail

    def stat(self, path: str, **kwargs: Any) -> os.stat_result:
        try:
            return self._local(path, kwargs).stat()
        except OSError as exc:
            raise self._oserror(exc) from None

    def scandir(self, path: str, **kwargs: Any) -> Iterator[_Entry]:
        try:
            items = list(self._local(path, kwargs).iterdir())
        except OSError as exc:
            raise self._oserror(exc) from None
        return iter([_Entry(item) for item in items])

    def open_file(self, path: str, mode: str = "r", share_access: str | None = None, **kw: Any):
        target = self._local(path, kw)
        try:
            return target.open(mode)
        except OSError as exc:
            raise self._oserror(exc) from None

    def mkdir(self, path: str, **kwargs: Any) -> None:
        try:
            self._local(path, kwargs).mkdir()
        except OSError as exc:
            raise self._oserror(exc) from None

    def makedirs(self, path: str, exist_ok: bool = False, **kwargs: Any) -> None:
        self._local(path, kwargs).mkdir(parents=True, exist_ok=exist_ok)

    def replace(self, src: str, dst: str, **kwargs: Any) -> None:
        self._local(src, kwargs).replace(self._local(dst, kwargs))

    def remove(self, path: str, **kwargs: Any) -> None:
        try:
            self._local(path, kwargs).unlink()
        except OSError as exc:
            raise self._oserror(exc) from None

    def reset_connection_cache(self, **kwargs: Any) -> None:
        self.resets += 1


@pytest.fixture
def smb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeSmb:
    base = tmp_path / "freigabe"
    base.mkdir()
    fake = FakeSmb(base)
    monkeypatch.setitem(sys.modules, "smbclient", fake)
    return fake


def smb_store(smb: FakeSmb) -> Store:
    (smb.base / "Betrieb").mkdir(exist_ok=True)
    return Store(UNC, files_for(UNC, SmbFiles("DOM\\doku", SECRET)))


def test_unc_paths_use_smb_only_with_an_account() -> None:
    account = SmbFiles("DOM\\doku", SECRET)
    assert files_for(UNC, account) is account
    assert files_for("//fileserver/doku", account) is account
    assert isinstance(files_for(UNC, None), LocalFiles)
    assert isinstance(files_for("/srv/doku", account), LocalFiles)


def test_documents_are_saved_versioned_and_read_over_smb(smb: FakeSmb) -> None:
    store = smb_store(smb)
    assert store.reachable()
    parts = store.create(("Betrieb",), "Plan.md", "anna")
    assert (smb.base / "Betrieb" / "Plan.md").read_bytes() == b"# Plan\n"
    document = store.read(parts)
    assert store.save(parts, "# Plan\n\nneu", "bernd", expected=document.digest)
    assert [v.author for v in store.versions(parts)] == ["bernd", "anna"]
    assert store.version_text(parts, store.versions(parts)[-1].name) == "# Plan\n"
    with pytest.raises(ConflictError):
        store.save(parts, "x", "anna", expected=document.digest)
    assert [e.name for e in store.children(("Betrieb",))] == ["Plan.md"]
    # Kein Entwurf bleibt liegen.
    assert not [p for p in (smb.base / "Betrieb").iterdir() if p.name.startswith(".")]
    # Jeder Aufruf mit dem Konto und verlangter Signatur.
    assert all(c.get("username") == "DOM\\doku" for c in smb.calls)
    assert all(c.get("require_signing") is True for c in smb.calls)


def test_existing_names_are_recognised_over_smb(smb: FakeSmb) -> None:
    store = smb_store(smb)
    first = store.add_file(("Betrieb",), "Plan.png", b"eins")
    second = store.add_file(("Betrieb",), "Plan.png", b"zwei")
    assert (first[-1], second[-1]) == ("Plan.png", "Plan (2).png")
    store.make_folder(("Betrieb",), "Netz")
    with pytest.raises(StoreError, match="schon einen Eintrag"):
        store.make_folder(("Betrieb",), "Netz")
    with pytest.raises(StoreError, match="schon eine Datei"):
        store.create(("Betrieb",), "Plan.png", "anna")


def test_programs_get_a_local_copy_that_is_removed(smb: FakeSmb) -> None:
    store = smb_store(smb)
    (smb.base / "Betrieb" / "Bericht.pdf").write_bytes(b"%PDF-1.4 Inhalt")
    parts = ("Betrieb", "Bericht.pdf")
    with store.local_file(parts) as copy:
        assert copy.read_bytes() == b"%PDF-1.4 Inhalt"
        assert copy.suffix == ".pdf"
        assert not copy.is_relative_to(smb.base)
    assert not copy.exists()
    assert store.local_path(parts) is None
    assert store.file_digest(parts)


def test_export_reads_files_over_smb(smb: FakeSmb) -> None:
    store = smb_store(smb)
    store.create(("Betrieb",), "Plan.md", "anna")
    (smb.base / "Betrieb" / "Bild.png").write_bytes(b"\x89PNG\r\n\x1a\nxx")
    buffer = io.BytesIO()
    write_zip(store, ("Betrieb",), buffer, stamp="10.12.2026 10:00")
    names = zipfile.ZipFile(buffer).namelist()
    assert "Betrieb/Bild.png" in names
    assert any(name.startswith("Betrieb/Plan") for name in names)


def test_errors_carry_no_library_text_and_reset_the_connection(smb: FakeSmb) -> None:
    store = smb_store(smb)
    smb.fail = RuntimeError(f"Anmeldung DOM\\doku mit {SECRET} fehlgeschlagen")
    assert not store.reachable()
    with pytest.raises(StoreError) as caught:
        store.children(("Betrieb",))
    assert SECRET not in str(caught.value)
    assert "doku" not in str(caught.value)
    assert smb.resets >= 1


def test_local_accounts_get_the_server_as_domain(smb: FakeSmb) -> None:
    """Seit 3.54.1: SSPI unter Windows lehnt ein Konto ohne Domäne ab (0x8009030D)."""
    assert smb_errors.qualified("doku", "fileserver") == "fileserver\\doku"
    assert smb_errors.qualified(" doku ", "fileserver") == "fileserver\\doku"
    assert smb_errors.qualified("DOM\\doku", "fileserver") == "DOM\\doku"
    assert smb_errors.qualified("doku@firma.example", "fileserver") == "doku@firma.example"
    assert smb_errors.qualified("", "fileserver") == ""
    (smb.base / "Betrieb").mkdir()
    store = Store(UNC, SmbFiles("doku", SECRET))
    assert store.teams() == ["Betrieb"]
    assert {call["username"] for call in smb.calls} == {"fileserver\\doku"}


def test_a_failed_login_is_not_repeated_at_once(
    smb: FakeSmb, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seit 3.54.1: Nach einer gescheiterten Anmeldung fünf Minuten kein neuer Versuch."""
    now = [1000.0]
    monkeypatch.setattr(files_module.time, "monotonic", lambda: now[0])
    store = smb_store(smb)
    smb.fail = RuntimeError("abgelehnt")
    for _ in range(5):
        assert not store.reachable()
    with pytest.raises(StoreError):
        store.children(("Betrieb",))
    assert smb.registers == 1
    smb.fail = None
    now[0] += LOGIN_PAUSE_SECONDS - 1
    assert not store.reachable()
    assert smb.registers == 1
    now[0] += 2
    assert store.reachable()
    assert smb.registers == 2


def test_files_outside_the_root_do_not_exist(smb: FakeSmb) -> None:
    files = SmbFiles("DOM\\doku", SECRET)
    assert files.inside(UNC + "\\Betrieb\\x.md", UNC)
    assert files.inside(UNC.upper(), UNC)
    assert not files.inside("\\\\fileserver\\dokumente\\x.md", UNC)


# --- Einstellungen -------------------------------------------------------------------------


@pytest.fixture
def admin(tmp_path: Path) -> Iterator[tuple[TestClient, dict[str, str]]]:
    env = base_env(tmp_path)
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        yield client, env


def save(client: TestClient, tab: str, **fields: str):
    page = client.get("/admin/settings")
    return client.post(
        "/admin/settings",
        data={"csrf_token": csrf_from(page.text), "app": tab, **fields},
        follow_redirects=False,
    )


def test_account_is_stored_encrypted_and_bound_to_both_folders(
    admin: tuple[TestClient, dict[str, str]],
) -> None:
    client, env = admin
    assert SECRET_TARGETS["DOCS_SHARE_PASSWORD"] == (
        "DOCS_ROOT",
        "DOCS_EXPORT_DIR",
        "DOCS_SHARE_USER",
    )
    assert save(client, "docs", DOCS_ROOT=UNC).status_code == 303
    response = save(client, "anbindungen", DOCS_SHARE_USER="DOM\\doku", DOCS_SHARE_PASSWORD=SECRET)
    assert response.status_code == 303
    stored = SettingsStore(Database(Path(env["DATABASE_PATH"]))).values()
    assert SECRET not in stored["DOCS_SHARE_PASSWORD"]
    settings, problem = resolve_settings(env)
    assert problem is None
    assert (settings.docs_share_user, settings.docs_share_password) == ("DOM\\doku", SECRET)
    assert SECRET not in repr(settings)
    # Ein anderer Ordner nimmt das Passwort nicht mit; die Meldung sagt, wo es steht.
    moved = save(client, "docs", DOCS_ROOT="\\\\anderer\\doku")
    assert moved.status_code == 400
    assert "Anbindungen" in moved.text
    assert SECRET not in moved.text
