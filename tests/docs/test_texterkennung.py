"""Seit 3.52.0 (Stufe C): Texterkennung aus Fotos mit Tesseract. Die Tests rufen statt des
Programms ein kleines Skript auf, das sich wie Tesseract verhält, und statt der Bibliothek
tesserocr eine Attrappe. Ein Test liest ein echtes Bild; er läuft nur, wo die Bibliothek und
ihre Sprachdaten vorhanden sind."""

from __future__ import annotations

import os
import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.docs import ocr
from infraportal.docs.ocr import (
    Engine,
    ImageRepository,
    Library,
    check_languages,
    describe,
    find,
    recognize,
    tidy,
)
from infraportal.docs.repository import STATUS_DRAFT, DocRepository
from infraportal.docs.web import app as docs_app
from infraportal.env import ConfigError

from ..conftest import base_env
from .test_dokumente import World, as_user
from .test_dokumente import world as world

FAKE = """
import sys
data = open(sys.argv[1], "rb").read()
assert sys.argv[2:] == ["stdout", "-l", "deu"], sys.argv
if b"KAPUTT" in data:
    sys.exit(3)
if b"LEER" not in data:
    text = "Seriennummer  SN-48213\\n\\n\\n\\nGerät: USV Keller   Größe 2\\n"
    sys.stdout.buffer.write(text.encode("utf-8"))
"""
IMAGE = "/docs/view/Betrieb/Notfall/Schaltschrank.png"
IMAGE_PATH = "Betrieb/Notfall/Schaltschrank.png"
REAL_LIBRARY = ocr.load_library
PICTURE = Path(__file__).parent / "daten" / "texterkennung.png"


class FakeApi:
    """Verhält sich wie ``tesserocr.PyTessBaseAPI``, soweit das Portal sie benutzt."""

    starts: bool = True
    names: list[str] = []  # noqa: RUF012 - je Test geleert (fake_library)

    def __init__(self, path: str, lang: str) -> None:
        if not self.starts:
            raise RuntimeError("Failed to init API, possibly an invalid tessdata path")
        self.data = b""

    def __enter__(self) -> FakeApi:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    @staticmethod
    def Version() -> str:  # noqa: N802 - Name der Bibliothek
        return "5.5.4"

    def SetImageFile(self, name: str) -> None:  # noqa: N802 - Name der Bibliothek
        self.names.append(name)
        self.data = Path(name).read_bytes()
        if b"KAPUTT" in self.data:
            # So meldet tesserocr 2.13.0 ein unlesbares Bild, wenn Pillow fehlt.
            raise NameError("name 'Image' is not defined")

    def Recognize(self, timeout: int) -> bool:  # noqa: N802 - Name der Bibliothek
        assert timeout == ocr.TIMEOUT_SECONDS * 1000
        return b"SCHEITERT" not in self.data

    def GetUTF8Text(self) -> str:  # noqa: N802 - Name der Bibliothek
        if b"ABSTURZ" in self.data:
            raise RuntimeError("intern")
        return (
            ""
            if b"LEER" in self.data
            else "Seriennummer  SN-48213\n\n\n\nGerät: USV Keller   Größe 2\n"
        )


@pytest.fixture
def fake_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Library:
    """tesserocr als Attrappe, mit ``deu.traineddata`` im mitgelieferten Ordner daneben."""
    module = types.ModuleType("tesserocr")
    module.__file__ = str(tmp_path / "paket" / "tesserocr" / "__init__.py")
    module.__version__ = "2.13.0"  # type: ignore[attr-defined]
    module.PyTessBaseAPI = FakeApi  # type: ignore[attr-defined]
    tessdata = tmp_path / "paket" / "tessdata"
    tessdata.mkdir(parents=True)
    (tessdata / "deu.traineddata").write_bytes(b"x")
    monkeypatch.setattr(FakeApi, "starts", True)
    monkeypatch.setattr(FakeApi, "names", [])
    monkeypatch.setattr(ocr, "load_library", lambda: module)
    return Library(tessdata, "deu", "tesserocr 2.13.0, Tesseract 5.5.4")


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    script = tmp_path / "tesseract_ersatz.py"
    script.write_text(FAKE, encoding="utf-8")
    return Engine((sys.executable, str(script)))


@pytest.fixture(autouse=True)
def with_engine(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)
    monkeypatch.setattr(docs_app, "find", lambda _path, _languages: engine)
    # Ohne Bibliothek, auch wo tesserocr installiert ist: Die Tests wählen den Weg selbst.
    monkeypatch.setattr(ocr, "load_library", lambda: None)
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)


def post(client: TestClient, token: str, address: str) -> str:
    answer = client.post(address, data={"csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 303, answer.status_code
    return answer.headers["location"]


# --- Programm -------------------------------------------------------------------------------


def test_text_keeps_its_lines_without_ragged_space() -> None:
    assert tidy("  a   b \r\n\n\n\n c ") == "a b\n\nc"


def test_recognize_reads_text_and_names_problems(tmp_path: Path, engine: Engine) -> None:
    good = tmp_path / "gut.png"
    good.write_bytes(b"\x89PNG")
    empty = tmp_path / "leer.png"
    empty.write_bytes(b"LEER")
    broken = tmp_path / "kaputt.png"
    broken.write_bytes(b"KAPUTT")
    assert recognize(engine, good).text == "Seriennummer SN-48213\n\nGerät: USV Keller Größe 2"
    assert recognize(engine, good).problem == ""
    assert recognize(engine, empty).problem == "kein Text erkannt"
    assert recognize(engine, broken).problem == "Texterkennung fehlgeschlagen (Code 3)"
    assert "nicht ausführbar" in recognize(Engine((str(tmp_path / "fehlt"),)), good).problem
    assert recognize(engine, tmp_path / "fehlt.png").problem.startswith("Texterkennung nicht")


def test_a_slow_program_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: Engine
) -> None:
    slow = tmp_path / "langsam.py"
    slow.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    image = tmp_path / "bild.png"
    image.write_bytes(b"x")
    monkeypatch.setattr(ocr, "TIMEOUT_SECONDS", 1)
    assert "abgebrochen" in recognize(Engine((sys.executable, str(slow))), image).problem


def test_the_program_is_found_only_where_it_exists(tmp_path: Path) -> None:
    program = tmp_path / "tesseract.exe"
    assert find(str(program)) is None
    program.write_bytes(b"")
    found = find(str(program), "deu+eng")
    assert found == Engine((str(program),), "deu+eng")


def test_without_setting_and_search_path_the_windows_package_location_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Der Windows-Installer legt Tesseract nach Programme\Tesseract-OCR, ohne Suchpfad.
    monkeypatch.setattr(ocr.shutil, "which", lambda _name: None)
    program = tmp_path / "Tesseract-OCR" / "tesseract.exe"
    monkeypatch.setattr(ocr, "windows_default", lambda: str(program))
    assert find("") is None
    program.parent.mkdir()
    program.write_bytes(b"")
    assert find("") == Engine((str(program),))
    assert find(str(tmp_path / "anderswo.exe")) is None


@pytest.mark.skipif(sys.platform != "win32", reason="pathlib legt Windows-Pfade nur dort an")
def test_the_windows_location_is_below_program_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    monkeypatch.setattr(ocr.os, "name", "nt")
    assert ocr.windows_default() == str(tmp_path / "Tesseract-OCR" / "tesseract.exe")
    monkeypatch.setattr(ocr.os, "name", "posix")
    assert ocr.windows_default() == ""


def test_languages_follow_the_form_of_tesseract(tmp_path: Path) -> None:
    assert check_languages("") == "deu"
    assert check_languages("deu+eng") == "deu+eng"
    with pytest.raises(ValueError, match="deu"):
        check_languages("deu; rm")
    assert load_settings(base_env(tmp_path)).docs_ocr_languages == "deu"
    with pytest.raises(ConfigError, match="DOCS_OCR_LANGUAGES"):
        load_settings({**base_env(tmp_path), "DOCS_OCR_LANGUAGES": "-l x"})


# --- Bibliothek -----------------------------------------------------------------------------


def test_the_library_comes_first_then_the_program_then_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    program = tmp_path / "tesseract.exe"
    program.write_bytes(b"")
    monkeypatch.setattr(ocr.shutil, "which", lambda _name: None)
    monkeypatch.setattr(ocr, "windows_default", lambda: "")
    # Sind beide da, führt die Bibliothek und merkt sich das Programm als Rückfall je Bild.
    assert find(str(program)) == replace(fake_library, fallback=Engine((str(program),)))
    assert find("") == fake_library
    monkeypatch.setattr(ocr, "load_library", lambda: None)
    assert find(str(program)) == Engine((str(program),))
    assert find("") is None


def test_without_the_language_data_the_program_takes_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    program = tmp_path / "tesseract.exe"
    program.write_bytes(b"")
    # Mitgeliefert ist nur Deutsch: Für deu+eng fehlt eng.traineddata.
    assert find(str(program), "deu+eng") == Engine((str(program),), "deu+eng")
    (fake_library.tessdata / "eng.traineddata").write_bytes(b"x")
    found = find(str(program), "deu+eng")
    assert isinstance(found, Library)
    assert found.languages == "deu+eng"
    (fake_library.tessdata / "deu.traineddata").unlink()
    assert find(str(program)) == Engine((str(program),))


def test_a_folder_named_by_the_server_serves_what_the_bundled_one_lacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    own = tmp_path / "eigene"
    own.mkdir()
    for name in ("deu", "eng"):
        (own / f"{name}.traineddata").write_bytes(b"x")
    monkeypatch.setenv("TESSDATA_PREFIX", str(own))
    assert ocr.find_library("deu") == fake_library  # mitgeliefert geht vor
    found = ocr.find_library("deu+eng")
    assert found is not None
    assert (found.tessdata, found.languages) == (own, "deu+eng")
    # Ohne mitgelieferten Ordner (Docker-Image) zählt allein der genannte.
    (fake_library.tessdata / "deu.traineddata").unlink()
    found = ocr.find_library("deu")
    assert found is not None
    assert found.tessdata == own


def test_a_library_that_does_not_start_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    program = tmp_path / "tesseract.exe"
    program.write_bytes(b"")
    monkeypatch.setattr(FakeApi, "starts", False)
    assert ocr.find_library("deu") is None
    assert find(str(program)) == Engine((str(program),))


def test_a_library_that_does_not_load_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_name: str) -> types.ModuleType:
        raise OSError("DLL load failed")

    monkeypatch.setattr(ocr.importlib, "import_module", broken)
    assert REAL_LIBRARY() is None


def test_the_library_reads_text_and_names_problems(tmp_path: Path, fake_library: Library) -> None:
    def picture(name: str, data: bytes) -> Path:
        path = tmp_path / name
        path.write_bytes(data)
        return path

    good = recognize(fake_library, picture("gut.png", b"\x89PNG"))
    assert (good.text, good.problem) == ("Seriennummer SN-48213\n\nGerät: USV Keller Größe 2", "")
    assert recognize(fake_library, picture("leer.png", b"LEER")).problem == "kein Text erkannt"
    assert (
        recognize(fake_library, picture("kaputt.png", b"KAPUTT")).problem
        == "Texterkennung fehlgeschlagen (Bild nicht lesbar)"
    )
    assert (
        recognize(fake_library, picture("scheitert.png", b"SCHEITERT")).problem
        == "Texterkennung fehlgeschlagen (Bibliothek)"
    )
    assert (
        recognize(fake_library, picture("absturz.png", b"ABSTURZ")).problem
        == "Texterkennung fehlgeschlagen (RuntimeError)"
    )
    assert recognize(fake_library, tmp_path / "fehlt.png").problem.startswith("Texterkennung nicht")


def test_the_program_reads_only_what_the_library_cannot_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library, engine: Engine
) -> None:
    calls: list[Path] = []

    def program(_engine: Engine, path: Path) -> ocr.Recognized:
        calls.append(path)
        return ocr.Recognized("vom Programm")

    monkeypatch.setattr(ocr, "_with_program", program)
    both = replace(fake_library, fallback=engine)

    def picture(name: str, data: bytes) -> Path:
        path = tmp_path / name
        path.write_bytes(data)
        return path

    # Die Bibliothek liest: Das Programm wird nicht gefragt.
    assert recognize(both, picture("gut.png", b"x")).text.startswith("Seriennummer")
    # Kein Text, gescheitert oder Zeit überschritten: auch dann nicht.
    assert recognize(both, picture("leer.png", b"LEER")).problem == "kein Text erkannt"
    scheitert = picture("scheitert.png", b"SCHEITERT")
    assert recognize(both, scheitert).problem == "Texterkennung fehlgeschlagen (Bibliothek)"
    with monkeypatch.context() as patch:
        patch.setattr(ocr, "TIMEOUT_SECONDS", 0)
        assert recognize(both, scheitert).problem == "Texterkennung nach 0 s abgebrochen"
    assert calls == []
    # Die Bibliothek kann das Bild nicht öffnen: Dieses eine liest das Programm.
    broken = picture("kaputt.gif", b"KAPUTT")
    assert recognize(both, broken) == ocr.Recognized("vom Programm")
    assert calls == [broken]
    # Ohne Programm bleibt es beim Problem.
    assert recognize(fake_library, broken).problem == ocr.UNREADABLE
    assert calls == [broken]


def test_the_fallback_runs_the_real_program_call(
    tmp_path: Path, fake_library: Library, engine: Engine
) -> None:
    # Die Programm-Attrappe meldet KAPUTT mit Code 3: Das Ergebnis des Programms zählt.
    broken = tmp_path / "kaputt.gif"
    broken.write_bytes(b"KAPUTT")
    result = recognize(replace(fake_library, fallback=engine), broken)
    assert result.problem == "Texterkennung fehlgeschlagen (Code 3)"


def test_a_library_that_gives_up_after_the_time_limit_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    image = tmp_path / "langsam.png"
    image.write_bytes(b"SCHEITERT")
    monkeypatch.setattr(ocr, "TIMEOUT_SECONDS", 0)
    assert recognize(fake_library, image).problem == "Texterkennung nach 0 s abgebrochen"


def test_a_library_that_vanished_is_a_problem_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    image = tmp_path / "bild.png"
    image.write_bytes(b"x")
    monkeypatch.setattr(ocr, "load_library", lambda: None)
    assert "Bibliothek fehlt" in recognize(fake_library, image).problem


@pytest.mark.skipif(os.name != "nt", reason="die Kopie gibt es nur unter Windows")
def test_on_windows_a_name_with_umlaut_is_read_from_a_plain_copy(
    tmp_path: Path, fake_library: Library
) -> None:
    plain = tmp_path / "bild.png"
    plain.write_bytes(b"x")
    recognize(fake_library, plain)
    if str(plain).isascii():
        assert FakeApi.names == [str(plain)]
    FakeApi.names.clear()
    image = tmp_path / "Schaltschrank Größe.PNG"
    image.write_bytes(b"x")
    assert recognize(fake_library, image).problem == ""
    (name,) = FakeApi.names
    assert Path(name).name == "bild.png"
    assert not Path(name).exists()  # die Kopie ist wieder weg


def test_elsewhere_the_library_gets_the_file_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    image = tmp_path / "Schaltschrank Größe.png"
    image.write_bytes(b"x")
    with monkeypatch.context() as patch:
        patch.setattr(ocr.os, "name", "posix")
        with ocr._plain_name(image) as readable:
            assert readable == image


def test_the_way_is_named_for_display() -> None:
    library = Library(Path("x"), "deu", "tesserocr 2.13.0, Tesseract 5.5.4")
    assert describe(library) == "Bibliothek tesserocr 2.13.0, Tesseract 5.5.4, Sprachen deu"
    both = describe(replace(library, fallback=Engine(("tesseract",))))
    assert both == describe(library) + "; Programm Tesseract als Rückfall"
    assert describe(Engine(("tesseract",), "deu+eng")) == "Programm Tesseract, Sprachen deu+eng"
    assert describe(None) == "aus"


def test_the_real_library_reads_a_picture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Liest ein Bild mit bekanntem Text; nur mit tesserocr und deutschen Sprachdaten (neben
    der Bibliothek im Ordner ``tessdata`` oder in ``TESSDATA_PREFIX``)."""
    if REAL_LIBRARY() is None:
        pytest.skip("tesserocr ist nicht installiert")
    monkeypatch.undo()  # die Sperre der Bibliothek und von TESSDATA_PREFIX aufheben
    library = ocr.find_library("deu")
    if library is None:
        pytest.skip("deu.traineddata fehlt (Ordner tessdata neben tesserocr oder TESSDATA_PREFIX)")
    assert find("") == library
    assert library.version.startswith("tesserocr ")
    result = recognize(library, PICTURE)
    assert result.problem == ""
    assert result.text.split("\n") == [
        "Schaltschrank Keller",
        "Seriennummer SN-48213",
        "Gerät: USV, Größe 2",
        "Prüfung fällig im März",
    ]
    umlaut = tmp_path / "Schaltschrank Größe.png"
    umlaut.write_bytes(PICTURE.read_bytes())
    assert recognize(library, umlaut).text == result.text
    broken = tmp_path / "kaputt.png"
    broken.write_bytes(b"KAPUTT")
    assert recognize(library, broken).problem == "Texterkennung fehlgeschlagen (Bild nicht lesbar)"


# --- Seiten ---------------------------------------------------------------------------------


def test_the_hourly_run_reads_new_and_changed_pictures_once(
    world: tuple[TestClient, World], tmp_path: Path
) -> None:
    _client, w = world
    settings = load_settings({**base_env(tmp_path), "DOCS_ROOT": str(w.root)})
    job = docs_app.create_app(settings, w.database, server_products=lambda: []).state.ocr_job
    images = ImageRepository(w.database)
    assert job() == 1
    assert job() == 0
    found = images.get(IMAGE_PATH)
    assert found is not None
    assert "Größe 2" in found.text
    (w.root / "Betrieb" / "Notfall" / "Schaltschrank.png").write_bytes(b"LEER, anderer Stand")
    assert job() == 1
    changed = images.get(IMAGE_PATH)
    assert changed is not None
    assert (changed.text, changed.problem) == ("", "kein Text erkannt")
    (w.root / "Betrieb" / "Notfall" / "Schaltschrank.png").unlink()
    assert job() == 0
    assert images.get(IMAGE_PATH) is None


def test_recognized_text_is_shown_and_found(world: tuple[TestClient, World]) -> None:
    client, _w = world
    token = as_user(client, "anna")
    page = client.get(IMAGE).text
    assert "Noch nicht gelesen" in page
    assert "Text jetzt erkennen" in page
    assert post(client, token, "/docs/ocr/" + IMAGE_PATH).endswith("msg=ocr_done")
    page = client.get(IMAGE).text
    assert "Seriennummer SN-48213" in page
    assert "Als Dokument übernehmen" in page
    assert "Neu erkennen" in page
    hits = client.get("/docs/search", params={"q": "sn-48213 GRÖSSE"}).text
    assert "Schaltschrank.png</a>" in hits
    assert ">Foto</span>" in hits
    assert (
        "Schaltschrank.png</a>"
        in client.get("/docs/search", params={"q": "usv", "kind": "foto"}).text
    )
    assert "Schaltschrank" not in client.get("/docs/search", params={"q": "usv", "kind": "md"}).text
    assert (
        "Kein Treffer" in client.get("/docs/search", params={"q": "sn-48213", "team": "Netz"}).text
    )


def test_photo_hits_stay_inside_the_own_team(world: tuple[TestClient, World]) -> None:
    client, _w = world
    token = as_user(client, "anna")
    post(client, token, "/docs/ocr/" + IMAGE_PATH)
    as_user(client, "carla")
    assert "Kein Treffer" in client.get("/docs/search", params={"q": "sn-48213"}).text
    assert client.get(IMAGE).status_code == 404


def test_text_becomes_a_draft_next_to_the_picture(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    assert post(client, token, "/docs/ocr-draft/" + IMAGE_PATH).endswith("msg=ocr_empty")
    post(client, token, "/docs/ocr/" + IMAGE_PATH)
    target = post(client, token, "/docs/ocr-draft/" + IMAGE_PATH)
    assert "/docs/edit/Betrieb/Notfall/Schaltschrank%20%28Text%29.md" in target
    text = (w.root / "Betrieb" / "Notfall" / "Schaltschrank (Text).md").read_text("utf-8")
    assert text.startswith("# Schaltschrank (Text)\n\n![Schaltschrank](Schaltschrank.png)\n\n")
    assert "Gerät: USV Keller Größe 2" in text
    doc = DocRepository(w.database).by_path("Betrieb/Notfall/Schaltschrank (Text).md")
    assert doc is not None
    assert doc.status == STATUS_DRAFT
    assert doc.owner_name
    assert post(client, token, "/docs/ocr-draft/" + IMAGE_PATH).endswith("msg=ocr_exists")
    shown = client.get("/docs/view/Betrieb/Notfall/Schaltschrank%20(Text).md").text
    assert 'src="/docs/raw/Betrieb/Notfall/Schaltschrank.png"' in shown


def test_a_failed_picture_says_why(world: tuple[TestClient, World]) -> None:
    client, w = world
    (w.root / "Netz" / "Kaputt.jpg").write_bytes(b"KAPUTT")
    token = as_user(client, "anna")
    assert post(client, token, "/docs/ocr/Netz/Kaputt.jpg").endswith("msg=ocr_failed")
    page = client.get("/docs/view/Netz/Kaputt.jpg").text
    assert "Texterkennung fehlgeschlagen (Code 3)" in page
    assert "Als Dokument übernehmen" not in page


def test_readers_and_documents_get_no_recognition(world: tuple[TestClient, World]) -> None:
    client, _w = world
    token = as_user(client, "bert")
    answer = client.post(
        "/docs/ocr/" + IMAGE_PATH, data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code != 303 or "msg=ocr_done" not in answer.headers["location"]
    assert "Text jetzt erkennen" not in client.get(IMAGE).text
    token = as_user(client, "anna")
    answer = client.post(
        "/docs/ocr/Betrieb/Notfall/Stromlaufplan.pdf",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 404


def test_without_the_program_the_page_says_so(
    world: tuple[TestClient, World], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ..conftest import login, make_client

    monkeypatch.setattr(docs_app, "find", lambda _path, _languages: None)
    _client, w = world
    env = {**base_env(tmp_path / "ohne"), "DOCS_ROOT": str(w.root)}
    (tmp_path / "ohne").mkdir()
    settings = load_settings(env)
    with make_client(settings) as client:
        assert login(client).status_code == 303
        page = client.get(IMAGE).text
        assert "nicht eingerichtet" in page
        assert "Text jetzt erkennen" not in page
    assert (
        docs_app.create_app(settings, w.database, server_products=lambda: []).state.ocr_job() == 0
    )


def test_the_page_names_the_way_in_use(
    world: tuple[TestClient, World], monkeypatch: pytest.MonkeyPatch, fake_library: Library
) -> None:
    client, _w = world
    as_user(client, "anna")
    assert (
        "Texterkennung auf diesem Server: Programm Tesseract, Sprachen deu."
        in client.get(IMAGE).text
    )
    as_user(client, "bert")
    assert "Texterkennung auf diesem Server" not in client.get(IMAGE).text


def test_with_the_library_the_hourly_run_survives_a_failing_picture(
    world: tuple[TestClient, World],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_library: Library,
) -> None:
    from ..conftest import login, make_client

    monkeypatch.setattr(docs_app, "find", lambda _path, _languages: fake_library)
    _client, w = world
    (w.root / "Netz" / "Absturz.jpg").write_bytes(b"ABSTURZ")
    (tmp_path / "bibliothek").mkdir()
    settings = load_settings({**base_env(tmp_path / "bibliothek"), "DOCS_ROOT": str(w.root)})
    job = docs_app.create_app(settings, w.database, server_products=lambda: []).state.ocr_job
    assert job() == 2
    assert job() == 0
    images = ImageRepository(w.database)
    failed = images.get("Netz/Absturz.jpg")
    assert failed is not None
    assert failed.problem == "Texterkennung fehlgeschlagen (RuntimeError)"
    good = images.get(IMAGE_PATH)
    assert good is not None
    assert "Größe 2" in good.text
    with make_client(settings) as client:
        assert login(client).status_code == 303
        page = client.get(IMAGE).text
        assert (
            "Texterkennung auf diesem Server: Bibliothek tesserocr 2.13.0, Tesseract 5.5.4,"
            " Sprachen deu." in page
        )
