"""Dokumentation: Ordner, Dateien und Versionen unter dem eingestellten Pfad.

Die Ablage ist der Ordnerbaum selbst; eine Tabelle gibt es in dieser Stufe nicht. Der oberste
Ordner ist das Sachgebiet. Je oberstem Ordner liegt genau ein Ordner ``_Versionen``; darin steht
je Dokument ein Ordner mit dem Pfad des Dokuments und je Stand eine Datei
``v<Nummer>_<Zeitpunkt>_<Benutzer>.md``.

Gelesen und geschrieben wird mit den Rechten des Kontos, unter dem das Portal läuft; ist in den
Einstellungen ein Konto für die Freigabe eingetragen, über SMB mit diesem Konto (``docs.files``).
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from ..team_term import TERM
from .files import Files, Info, LocalFiles

VERSIONS_DIR = "_Versionen"
TEMPLATES_DIR = "_Vorlagen"
"""Je Sachgebiet: Markdown-Dateien in diesem Ordner sind Vorlagen für neue Dokumente. Sie
werden wie Dokumente bearbeitet, bekommen aber keine Nummer."""
MARKDOWN_SUFFIX = ".md"
MAX_TEXT_BYTES = 512 * 1024
MAX_TREE_ENTRIES = 2000
MAX_INDEX_ENTRIES = 20000
MAX_PATH_LENGTH = 400
EXTERNAL = "extern"
"""Verfasser eines Stands, der nicht über das Portal entstanden ist."""
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
MAX_IMAGE_BYTES = 10 * 1024 * 1024
"""So groß darf ein Bild sein, das über das Portal hochgeladen wird."""
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
"""So groß darf eine Datei sein, die über das Portal in einen Ordner hochgeladen wird; unter
der Grenze, die IIS ab Werk setzt (21 MiB)."""

_FORBIDDEN = re.compile(r'[<>:"|?*\\/\x00-\x1f\x7f]')
_AUTHOR = re.compile(r"[^A-Za-z0-9._-]")
_VERSION = re.compile(
    r"^v(?P<number>\d{4,6})_(?P<at>\d{8}T\d{6}Z)_(?P<author>[A-Za-z0-9._-]{1,64})\.(?:md|png)$",
    re.ASCII,
)
_STAMP = "%Y%m%dT%H%M%SZ"


class StoreError(Exception):
    """Fehler mit einer Meldung für die Oberfläche."""


class NotFoundError(StoreError):
    """Den Pfad gibt es nicht, oder er ist nicht erlaubt."""


class ConflictError(StoreError):
    """Das Dokument wurde geändert, seit das Formular geöffnet wurde."""


@dataclass(frozen=True)
class Entry:
    name: str
    rel: str
    """Pfad ab dem eingestellten Ordner, mit ``/`` getrennt."""
    is_dir: bool
    size: int = 0
    modified: datetime | None = None

    @property
    def kind(self) -> str:
        """Kürzel der Dateiart für das Etikett: MD, PDF, DOCX."""
        suffix = Path(self.name).suffix
        return suffix[1:].upper()[:5] if suffix else "DATEI"

    @property
    def is_markdown(self) -> bool:
        return not self.is_dir and self.name.lower().endswith(MARKDOWN_SUFFIX)

    @property
    def is_image(self) -> bool:
        return not self.is_dir and self.name.lower().endswith(IMAGE_SUFFIXES)

    @property
    def title(self) -> str:
        return self.name[: -len(MARKDOWN_SUFFIX)] if self.is_markdown else self.name


@dataclass(frozen=True)
class Node:
    entry: Entry
    children: tuple[Node, ...] = ()


@dataclass(frozen=True)
class Document:
    text: str
    digest: str
    modified: datetime
    size: int


@dataclass(frozen=True)
class Version:
    name: str
    number: int
    at: datetime
    author: str
    size: int

    @property
    def external(self) -> bool:
        return self.author == EXTERNAL


@dataclass(frozen=True)
class DiffLine:
    kind: str
    """``add``, ``del``, ``same`` oder ``gap``."""
    text: str


@dataclass
class _Walk:
    left: int = MAX_TREE_ENTRIES
    cut: bool = field(default=False)


def clean(raw: str) -> tuple[str, ...]:
    """Pfad aus einer Adresse als Namen der Ebenen; alles Unerlaubte gibt es nicht (404).

    Nicht erlaubt: leere Ebenen, ``.`` und ``..``, Namen mit führendem Punkt, der Ordner
    ``_Versionen``, Zeichen, die Windows in Namen nicht kennt, sowie ein Punkt oder Leerzeichen
    am Ende.
    """
    text = raw.strip("/")
    if not text:
        return ()
    if len(text) > MAX_PATH_LENGTH:
        raise NotFoundError("Der Pfad ist zu lang.")
    parts = tuple(text.split("/"))
    for part in parts:
        if (
            not part
            or part.startswith((".", "~$"))
            or part != part.strip()
            or part.endswith(".")
            or _FORBIDDEN.search(part)
            or part.casefold() == VERSIONS_DIR.casefold()
        ):
            raise NotFoundError("Den Pfad gibt es nicht.")
    return parts


def check_name(raw: str) -> str:
    """Name eines neuen Dokuments, immer mit der Endung ``.md``."""
    name = " ".join(raw.split())
    if name.lower().endswith(MARKDOWN_SUFFIX):
        name = name[: -len(MARKDOWN_SUFFIX)].rstrip()
    if not name:
        raise StoreError("Bitte einen Namen angeben.")
    if len(name) > 120:
        raise StoreError("Der Name ist zu lang (höchstens 120 Zeichen).")
    try:
        if len(clean(name)) != 1:
            raise NotFoundError(name)
    except NotFoundError:
        raise StoreError(
            'Der Name enthält ein Zeichen, das in Dateinamen nicht geht (< > : " | ? * \\ /), '
            "beginnt mit einem Punkt oder endet mit einem Punkt."
        ) from None
    return name + MARKDOWN_SUFFIX


def image_kind(data: bytes) -> str | None:
    """Endung, die zum Inhalt passt (``.png``, ``.jpg``, ``.gif``, ``.webp``); None, wenn die
    Daten kein solches Bild sind. Geprüft wird der Anfang der Datei, nicht ihr Name."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def image_name(raw: str, data: bytes, fallback: str) -> str:
    """Name eines hochgeladenen Bildes: der Dateiname ohne unerlaubte Zeichen, mit der Endung,
    die zum Inhalt passt. Ohne brauchbaren Namen (eingefügt aus der Zwischenablage heißt ein
    Bild meist ``image.png``) gilt ``fallback``."""
    kind = image_kind(data)
    if kind is None:
        raise StoreError("Die Datei ist kein Bild im Format PNG, JPEG, GIF oder WebP.")
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, suffix = base.rpartition(".")
    if not dot:
        stem, suffix = base, ""
    stem = " ".join(_FORBIDDEN.sub("-", stem).split()).lstrip(".~$ ")[:100].rstrip(". ")
    if not stem or stem.casefold() in ("image", "bild", "unbenannt", "untitled"):
        stem = fallback
    ending = "." + suffix.lower()
    return stem + (ending if image_kind_matches(ending, kind) else kind)


def upload_name(raw: str) -> str:
    """Name einer hochgeladenen Datei: ohne Pfad, ohne Zeichen, die in Dateinamen nicht gehen,
    ohne führende Punkte; die Endung bleibt."""
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = " ".join(_FORBIDDEN.sub("-", base).split()).lstrip(".~$ ")
    stem, dot, suffix = name.rpartition(".")
    if dot and stem and len(suffix) <= 12:
        name = stem[: 120 - len(suffix) - 1].rstrip(". ") + "." + suffix
    else:
        name = name[:120]
    name = name.rstrip(". ")
    try:
        ok = bool(name) and len(clean(name)) == 1
    except NotFoundError:
        ok = False
    if not ok:
        raise StoreError("Der Dateiname taugt nicht; bitte die Datei vorher umbenennen.")
    return name


def image_kind_matches(ending: str, kind: str) -> bool:
    """Ob die Endung zum erkannten Inhalt passt (``.jpeg`` zu JPEG)."""
    return ending == kind or (ending == ".jpeg" and kind == ".jpg")


def digest_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode(data: bytes) -> str:
    """UTF-8 (auch mit BOM); Dateien aus älteren Editoren als Windows-1252."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_STAMP)


def _modified(info: Info) -> datetime:
    return datetime.fromtimestamp(info.mtime, UTC)


class Store:
    """Die Ablage unter ``root``; ohne eingestellten Pfad gibt es sie nicht (``available``).

    ``files`` ist der Weg zu den Dateien (``docs.files``): lokal mit dem Konto des Portals oder
    über SMB mit dem Konto aus den Einstellungen."""

    def __init__(self, root: str, files: Files | None = None) -> None:
        self._root = root or None
        self._files: Files = files or LocalFiles()

    @property
    def configured(self) -> bool:
        return self._root is not None

    @property
    def root(self) -> str | None:
        return self._root

    def reachable(self) -> bool:
        return self._root is not None and self._files.is_dir(self._root)

    # --- Pfade ---------------------------------------------------------------------------

    def _path(self, parts: tuple[str, ...]) -> str:
        if self._root is None:
            raise NotFoundError("Der Ordner der Dokumentation ist nicht eingestellt.")
        path = self._files.join(self._root, *parts)
        try:
            # Eine Verknüpfung, die aus dem Ordner hinausführt, gibt es hier nicht.
            if not self._files.inside(path, self._root):
                raise NotFoundError("Den Pfad gibt es nicht.")
        except OSError:
            raise NotFoundError("Den Pfad gibt es nicht.") from None
        return path

    def _versions_dir(self, parts: tuple[str, ...]) -> str:
        if len(parts) < 2:
            raise NotFoundError("Den Pfad gibt es nicht.")
        if self._root is None:
            raise NotFoundError("Der Ordner der Dokumentation ist nicht eingestellt.")
        return self._files.join(self._root, parts[0], VERSIONS_DIR, *parts[1:])

    def versions_label(self, parts: tuple[str, ...]) -> str:
        """Wo die Versionen dieses Dokuments liegen, für die Anzeige."""
        return "/".join((parts[0], VERSIONS_DIR, *parts[1:]))

    def location(self, parts: tuple[str, ...]) -> str:
        """Voller Pfad der Datei, wie ihn der Explorer zeigt."""
        return self._path(parts)

    # --- Lesen ---------------------------------------------------------------------------

    def entry(self, parts: tuple[str, ...]) -> Entry:
        path = self._path(parts)
        try:
            info = self._files.info(path)
        except OSError:
            raise NotFoundError("Den Pfad gibt es nicht.") from None
        return Entry(
            parts[-1] if parts else "",
            "/".join(parts),
            info.is_dir,
            info.size,
            _modified(info),
        )

    def teams(self) -> list[str]:
        """Die obersten Ordner: je einer für ein Sachgebiet."""
        return [item.name for item in self.children(()) if item.is_dir]

    def children(self, parts: tuple[str, ...]) -> list[Entry]:
        """Inhalt eines Ordners: Ordner zuerst, dann Dateien, je nach Name."""
        path = self._path(parts)
        found: list[Entry] = []
        try:
            for name, info in self._files.listdir(path):
                try:
                    clean(name)
                except NotFoundError:
                    continue
                found.append(
                    Entry(name, "/".join((*parts, name)), info.is_dir, info.size, _modified(info))
                )
        except OSError:
            raise NotFoundError("Der Ordner ist nicht lesbar.") from None
        return sorted(found, key=lambda e: (not e.is_dir, e.name.casefold()))

    def tree(self, team: str) -> tuple[tuple[Node, ...], bool]:
        """Der Ordnerbaum eines Sachgebiets und ob er gekürzt ist."""
        walk = _Walk()
        return self._nodes((team,), walk), walk.cut

    def _nodes(self, parts: tuple[str, ...], walk: _Walk) -> tuple[Node, ...]:
        nodes: list[Node] = []
        for item in self.children(parts):
            if walk.left <= 0:
                walk.cut = True
                break
            walk.left -= 1
            below = self._nodes((*parts, item.name), walk) if item.is_dir else ()
            nodes.append(Node(item, below))
        return tuple(nodes)

    def files(self, team: str, wanted: Callable[[str], bool]) -> list[Entry]:
        """Alle Dateien eines Sachgebiets, deren Name ``wanted`` erfüllt, über alle Ordner."""
        found: list[Entry] = []

        def walk(nodes: tuple[Node, ...]) -> None:
            for node in nodes:
                if node.entry.is_dir:
                    walk(node.children)
                elif wanted(node.entry.name):
                    found.append(node.entry)

        walk(self._nodes((team,), _Walk(left=MAX_INDEX_ENTRIES)))
        return found

    def file_digest(self, parts: tuple[str, ...]) -> str:
        """Prüfsumme einer Datei beliebiger Größe; leer, wenn sie nicht lesbar ist."""
        try:
            digest = hashlib.sha256()
            with self._files.open_read(self._path(parts)) as handle:
                while block := handle.read(1024 * 1024):
                    digest.update(block)
            return digest.hexdigest()
        except (OSError, NotFoundError):
            return ""

    def read(self, parts: tuple[str, ...]) -> Document:
        data, info = self._bytes(parts)
        return Document(_decode(data), digest_of(data), _modified(info), len(data))

    def _bytes(self, parts: tuple[str, ...]) -> tuple[bytes, Info]:
        path = self._path(parts)
        try:
            info = self._files.info(path)
            if info.is_dir:
                raise NotFoundError("Das Dokument gibt es nicht.")
            if info.size > MAX_TEXT_BYTES:
                raise StoreError(
                    f"Das Dokument ist größer als {MAX_TEXT_BYTES // 1024} KiB und wird hier "
                    "nicht angezeigt."
                )
            return self._files.read(path), info
        except OSError:
            raise NotFoundError("Das Dokument gibt es nicht.") from None

    def file_entry(self, parts: tuple[str, ...]) -> Entry:
        """Eine vorhandene Datei (kein Ordner) zum Ausliefern."""
        found = self.entry(parts)
        if found.is_dir:
            raise NotFoundError("Die Datei gibt es nicht.")
        return found

    def file_key(self, parts: tuple[str, ...]) -> tuple[str, int, int]:
        """Ort, Größe und Änderungszeit (ns) einer Datei: Schlüssel für Zwischenspeicher."""
        found = self.file_entry(parts)
        stamp = found.modified.timestamp() if found.modified is not None else 0.0
        return (self._path(parts), found.size, int(stamp * 1e9))

    def local_file(self, parts: tuple[str, ...]) -> contextlib.AbstractContextManager[Path]:
        """Die Datei als lokaler Pfad für Programme, die einen brauchen (Tesseract, PDF, Word,
        ZIP); über SMB eine temporäre Kopie, die danach gelöscht wird."""
        self.file_entry(parts)
        return self._files.local(self._path(parts))

    def open_file(self, parts: tuple[str, ...]) -> contextlib.AbstractContextManager[IO[bytes]]:
        """Die Datei zum Lesen als Strom (Download)."""
        self.file_entry(parts)
        return self._files.open_read(self._path(parts))

    def local_path(self, parts: tuple[str, ...]) -> Path | None:
        """Der lokale Pfad einer Datei, wenn es einen gibt (nicht über SMB)."""
        if self._files.remote:
            return None
        self.file_entry(parts)
        return Path(self._path(parts))

    # --- Versionen -----------------------------------------------------------------------

    def versions(self, parts: tuple[str, ...]) -> list[Version]:
        """Die Stände eines Dokuments, der neueste zuerst."""
        folder = self._versions_dir(parts)
        found: list[Version] = []
        try:
            for name, info in self._files.listdir(folder):
                match = _VERSION.match(name)
                if match is None:
                    continue
                at = datetime.strptime(match["at"], _STAMP).replace(tzinfo=UTC)
                found.append(Version(name, int(match["number"]), at, match["author"], info.size))
        except OSError:
            return []
        return sorted(found, key=lambda v: v.number, reverse=True)

    def version_text(self, parts: tuple[str, ...], name: str) -> str:
        if _VERSION.match(name) is None:
            raise NotFoundError("Die Version gibt es nicht.")
        try:
            return _decode(self._files.read(self._files.join(self._versions_dir(parts), name)))
        except OSError:
            raise NotFoundError("Die Version gibt es nicht.") from None

    def changed_outside(self, parts: tuple[str, ...], document: Document) -> bool:
        """Ob der Stand der Datei von der letzten Version abweicht (direkt auf der Freigabe
        geändert oder noch nie über das Portal gespeichert)."""
        known = self.versions(parts)
        if not known:
            return True
        try:
            latest = self._files.read(self._files.join(self._versions_dir(parts), known[0].name))
        except OSError:
            return True
        return digest_of(latest) != document.digest

    def _keep(
        self,
        parts: tuple[str, ...],
        data: bytes,
        author: str,
        at: datetime,
        suffix: str = MARKDOWN_SUFFIX,
    ) -> str:
        folder = self._versions_dir(parts)
        self._files.makedirs(folder)
        who = _AUTHOR.sub("-", author)[:64] or "unbekannt"
        known = self.versions(parts)
        number = known[0].number + 1 if known else 1
        # Speichern zwei gleichzeitig, nimmt der zweite die nächste Nummer.
        for serial in range(number, number + 20):
            name = f"v{serial:04d}_{_stamp(at)}_{who}{suffix}"
            prefix = f"v{serial:04d}_"
            if any(item.startswith(prefix) for item, _ in self._files.listdir(folder)):
                continue
            try:
                self._files.create(self._files.join(folder, name), data)
            except FileExistsError:
                continue
            return name
        raise StoreError("Die Version konnte nicht abgelegt werden.")

    # --- Schreiben -----------------------------------------------------------------------

    def save(
        self,
        parts: tuple[str, ...],
        text: str,
        author: str,
        *,
        expected: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Schreibt das Dokument und legt den Stand unter ``_Versionen`` ab.

        ``expected`` ist die Prüfsumme des Stands, den das Formular gezeigt hat; weicht die
        Datei davon ab, wird nichts geschrieben (``ConflictError``). Ein Stand, der nicht über das
        Portal entstanden ist, wird vorher als Version von ``extern`` gesichert. Rückgabe: ob
        sich etwas geändert hat.
        """
        if len(parts) < 2 or not parts[-1].lower().endswith(MARKDOWN_SUFFIX):
            raise StoreError(f"Bearbeitet werden nur Markdown-Dokumente in einem {TERM.one}.")
        moment = now or datetime.now(UTC)
        path = self._path(parts)
        current: Document | None = None
        newline = "\n"
        if self._files.exists(path):
            current = self.read(parts)
            if expected is not None and current.digest != expected:
                raise ConflictError("Das Dokument wurde inzwischen geändert. Nichts gespeichert.")
            if current.text.count("\r\n") > current.text.count("\n") / 2:
                newline = "\r\n"
        elif expected is not None:
            raise ConflictError("Das Dokument gibt es nicht mehr. Nichts wurde gespeichert.")
        body = "\n".join(text.replace("\r\n", "\n").replace("\r", "\n").rstrip().split("\n"))
        data = (body + "\n").replace("\n", newline).encode("utf-8")
        if len(data) > MAX_TEXT_BYTES:
            raise StoreError(f"Das Dokument ist größer als {MAX_TEXT_BYTES // 1024} KiB.")
        if current is not None:
            if digest_of(data) == current.digest:
                return False
            if self.changed_outside(parts, current):
                old, info = self._bytes(parts)
                stamp = min(_modified(info), moment)
                self._keep(parts, old, EXTERNAL, stamp)
        try:
            self._files.makedirs(self._path(parts[:-1]))
            self._files.replace_with(path, data)
        except OSError as exc:
            raise StoreError(
                f"Das Dokument konnte nicht geschrieben werden ({type(exc).__name__})."
            ) from None
        try:
            self._keep(parts, data, author, moment)
        except OSError as exc:
            raise StoreError(
                "Das Dokument ist gespeichert, die Version konnte aber nicht abgelegt werden "
                f"({type(exc).__name__})."
            ) from None
        return True

    def templates(self, team: str) -> list[Entry]:
        """Die Vorlagen eines Sachgebiets (Markdown direkt in ``_Vorlagen``)."""
        try:
            return [e for e in self.children((team, TEMPLATES_DIR)) if e.is_markdown]
        except StoreError:
            return []

    def make_folder(self, parent: tuple[str, ...], name: str) -> tuple[str, ...]:
        """Legt einen Ordner in einem Sachgebiet an."""
        if not parent:
            raise StoreError(f"Ein Ordner liegt immer in einem {TERM.one}.")
        label = " ".join(name.split())
        try:
            ok = len(clean(label)) == 1 and len(label) <= 80
        except NotFoundError:
            ok = False
        if not ok:
            raise StoreError(
                "Der Name ist leer, zu lang oder enthält Zeichen, die in Ordnernamen nicht gehen."
            )
        if not self._files.is_dir(self._path(parent)):
            raise NotFoundError("Den Ordner gibt es nicht.")
        parts = (*parent, label)
        try:
            self._files.mkdir(self._path(parts))
        except FileExistsError:
            raise StoreError("Hier gibt es schon einen Eintrag mit diesem Namen.") from None
        except OSError as exc:
            raise StoreError(
                f"Der Ordner konnte nicht angelegt werden ({type(exc).__name__})."
            ) from None
        return parts

    def create(
        self, folder: tuple[str, ...], name: str, author: str, text: str | None = None
    ) -> tuple[str, ...]:
        """Legt ein Dokument an: mit ``text`` (aus einer Vorlage), sonst leer mit Überschrift.
        Den Namen prüft ``check_name``."""
        if not folder:
            raise StoreError(f"Ein Dokument liegt immer in einem {TERM.one}.")
        if not self._files.is_dir(self._path(folder)):
            raise NotFoundError("Den Ordner gibt es nicht.")
        parts = (*folder, name)
        if self._files.exists(self._path(parts)):
            raise StoreError("In diesem Ordner gibt es schon eine Datei mit diesem Namen.")
        self.save(parts, text or f"# {name[: -len(MARKDOWN_SUFFIX)]}\n", author)
        return parts

    def add_image(
        self, folder: tuple[str, ...], name: str, data: bytes, suffix: str = ""
    ) -> tuple[str, ...]:
        """Legt ein Bild ab (``add_file``) mit der Grenze für Bilder; den Namen liefert
        ``image_name``."""
        if len(data) > MAX_IMAGE_BYTES:
            raise StoreError(f"Das Bild ist größer als {MAX_IMAGE_BYTES // (1024 * 1024)} MiB.")
        return self.add_file(folder, name, data, suffix)

    def replace_image(
        self, parts: tuple[str, ...], data: bytes, author: str, *, expected: str
    ) -> bool:
        """Ersetzt eine Zeichnung durch ihren neuen Stand; der bisherige bleibt unter
        ``_Versionen``. Weicht die Datei von ``expected`` ab, wird nichts geschrieben."""
        path = self._path(parts)
        try:
            old, info = self._files.read(path), self._files.info(path)
            if digest_of(old) != expected:
                raise ConflictError(
                    "Die Zeichnung wurde inzwischen geändert. Nichts wurde gespeichert."
                )
            if old == data:
                return False
            known = self.versions(parts)
            folder = self._versions_dir(parts)
            if not known or self._files.read(self._files.join(folder, known[0].name)) != old:
                self._keep(parts, old, EXTERNAL, _modified(info), ".png")
            self._files.replace_with(path, data)
            self._keep(parts, data, author, datetime.now(UTC), ".png")
        except OSError as exc:
            raise StoreError(
                f"Die Zeichnung konnte nicht geschrieben werden ({type(exc).__name__})."
            ) from None
        return True

    def add_file(
        self, folder: tuple[str, ...], name: str, data: bytes, ending: str = ""
    ) -> tuple[str, ...]:
        """Legt eine Datei in einem Ordner eines Sachgebiets ab, ohne etwas zu überschreiben:
        Gibt es den Namen schon, bekommt die neue Datei eine Nummer (``Plan (2).png``). Den
        Namen prüft ``upload_name`` oder ``image_name``."""
        if len(data) > MAX_UPLOAD_BYTES:
            raise StoreError(f"Die Datei ist größer als {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB.")
        if not folder:
            raise StoreError(f"Eine Datei liegt immer in einem {TERM.one}.")
        if not self._files.is_dir(self._path(folder)):
            raise NotFoundError("Den Ordner gibt es nicht.")
        stem, dot, suffix = name.rpartition(".")
        if not dot or not stem:
            stem, dot, suffix = name, "", ""
        if ending and name.endswith(ending):
            stem, dot, suffix = name.removesuffix(ending), "", ending
        for number in range(1, 100):
            candidate = name if number == 1 else f"{stem} ({number}){dot}{suffix}"
            parts = (*folder, candidate)
            if len("/".join(parts)) > MAX_PATH_LENGTH:
                raise StoreError("Der Pfad der Datei wäre zu lang.")
            try:
                self._files.create(self._path(parts), data)
            except FileExistsError:
                continue
            except OSError as exc:
                raise StoreError(
                    f"Die Datei konnte nicht abgelegt werden ({type(exc).__name__})."
                ) from None
            return parts
        raise StoreError("In diesem Ordner gibt es schon zu viele Dateien mit diesem Namen.")


def diff(old: str, new: str) -> list[DiffLine]:
    """Unterschied zweier Stände zeilenweise, mit drei Zeilen Umgebung."""
    lines: list[DiffLine] = []
    found = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=3)
    # Nur die zwei Kopfzeilen überspringen: Eine entfernte Trennlinie „---“ steht im Vergleich
    # als „----“ und fiel bis 3.64.1 mit heraus.
    for index, line in enumerate(found):
        if index < 2:
            continue
        if line.startswith("@@"):
            lines.append(DiffLine("gap", ""))
        elif line.startswith("+"):
            lines.append(DiffLine("add", line[1:]))
        elif line.startswith("-"):
            lines.append(DiffLine("del", line[1:]))
        else:
            lines.append(DiffLine("same", line[1:]))
    return lines
