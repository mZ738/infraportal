"""Seit 4.6.0: Bilder am Formular der Anwendung Tickets - Anhang hochladen, hinter den Text."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from infraportal.integrations.azuredevops.client import (
    AzureDevOpsClient,
    AzureDevOpsError,
    WorkItemDraft,
)
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.tickets import images
from infraportal.tickets.form import FormError
from infraportal.tickets.images import (
    MAX_IMAGE_BYTES,
    MAX_IMAGES,
    TicketImage,
    attach,
    image_name,
    read_images,
)
from infraportal.tickets.web.common import _MAX_BODY_BYTES

from ..conftest import FakeDevops
from .test_tickets import BASE, FORM_ALPHA, FakeAzure, as_admin, client, settings, task  # noqa: F401

PNG = bytes.fromhex("89504e470d0a1a0a") + b"png-inhalt"
JPEG = bytes.fromhex("ffd8ffe0") + b"jpeg-inhalt"
GIF = b"GIF89a" + b"gif-inhalt"
WEBP = b"RIFF" + bytes(4) + b"WEBP" + b"webp-inhalt"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
TEXT_HTML = "<div>Zeile 1</div><div>&lt;b&gt;fett&lt;/b&gt;</div><div><br></div><div>Zeile 4</div>"
SCRIPT = {"X-Portal-Fetch": "1"}


@dataclass
class ImageAzure(FakeAzure):
    """Azure DevOps mit Anhängen: merkt sich jeden Upload und vergibt eine Adresse."""

    uploads: list[tuple[str, str, bytes]] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    fail_upload_at: int = 0
    """Beim wievielten Upload der Fehler kommt; 0 = nie."""

    def upload_attachment(self, project: str, file_name: str, data: bytes) -> str:
        if self.fail_upload_at == len(self.uploads) + 1:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 413")
        self.uploads.append((project, file_name, data))
        self.order.append("upload")
        return f"{BASE}/_apis/wit/attachments/guid-{len(self.uploads)}?fileName=bild"

    def create(self, draft: WorkItemDraft) -> int:
        self.order.append("create")
        return super().create(draft)


@pytest.fixture
def azure() -> ImageAzure:
    return ImageAzure()


def files(*entries: tuple[str, bytes]) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("images", (name, data, "application/octet-stream")) for name, data in entries]


def _client(url: str) -> AzureDevOpsClient:
    return AzureDevOpsClient(AzureDevOpsConfig(url=url, pat="pat-geheim", work_item_type="Aufgabe"))


def _answer(url: str) -> bytes:
    return json.dumps({"id": "00000000-0000-4000-8000-000000000001", "url": url}).encode()


# --- Anbindung ----------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [200, 201])
def test_upload_sends_the_file_and_returns_its_address(
    devops: tuple[str, type[FakeDevops]], status: int
) -> None:
    url, handler = devops
    address = f"{url}/_apis/wit/attachments/00000000?fileName=Screenshot%201.png"
    handler.status, handler.body = status, _answer(address)
    assert _client(url).upload_attachment("Projekt B", "Screenshot 1.png", PNG) == address

    ((path, headers, body),) = handler.received
    assert path == (
        "/Sammlung/Projekt%20B/_apis/wit/attachments?fileName=Screenshot%201.png&api-version=7.0"
    )
    assert headers["Content-Type"] == "application/octet-stream"
    assert base64.b64decode(headers["Authorization"].removeprefix("Basic ")) == b":pat-geheim"
    assert body == PNG


def test_upload_uses_the_token_of_the_person(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    handler.body = _answer(f"{url}/Projekt/_apis/wit/attachments/abc")
    _client(url).with_pat("eigenes-token").upload_attachment("Projekt", "a.png", PNG)
    _, headers, _ = handler.received[0]
    assert base64.b64decode(headers["Authorization"].removeprefix("Basic ")) == b":eigenes-token"


@pytest.mark.parametrize(
    "address",
    [
        "https://fremd.example.com/Sammlung/_apis/wit/attachments/abc",
        "{origin}.fremd.example.com/Sammlung/_apis/wit/attachments/abc",
        "{origin}@fremd.example.com/Sammlung/_apis/wit/attachments/abc",
        "http://127.0.0.1:1/Sammlung/_apis/wit/attachments/abc",
        "{origin}/Andere/_apis/wit/attachments/abc",
        "{origin}/Sammlung/_apis/wit/workitems/1",
        "{origin}/Sammlung/../x/_apis/wit/attachments/abc",
        "{origin}/Sammlung/_apis/wit/attachments/abc def",
        "//fremd.example.com/Sammlung/_apis/wit/attachments/abc",
        "javascript:alert(1)",
        "",
    ],
)
def test_upload_refuses_an_address_outside_the_configured_server(
    devops: tuple[str, type[FakeDevops]], address: str
) -> None:
    url, handler = devops
    handler.body = _answer(address.format(origin=url.removesuffix("/Sammlung")))
    with pytest.raises(AzureDevOpsError, match="außerhalb der eingetragenen"):
        _client(url).upload_attachment("Projekt", "a.png", PNG)


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, b"", "HTTP 401$"),
        (413, b'{"message": "Die Datei ist zu gross."}', "HTTP 413: Die Datei ist zu gross"),
        (203, b"<html>Anmelden</html>", "HTTP 203 statt 200"),
        (200, b"<html></html>", "keine Adresse des Anhangs"),
        (200, b'{"id": "abc"}', "keine Adresse des Anhangs"),
        (200, b'{"id": "abc", "url": 7}', "außerhalb der eingetragenen"),
    ],
)
def test_upload_errors_never_contain_the_token(
    devops: tuple[str, type[FakeDevops]], status: int, body: bytes, message: str
) -> None:
    url, handler = devops
    handler.status, handler.body = status, body
    with pytest.raises(AzureDevOpsError, match=message) as error:
        _client(url).upload_attachment("Projekt", "a.png", PNG)
    assert "pat-geheim" not in str(error.value)
    assert "cGF0LWdlaGVpbQ" not in str(error.value)
    assert len(handler.received) == 1


def test_document_links_the_attachments_after_the_parent() -> None:
    plain = WorkItemDraft(project="Alpha", title="Titel", description_html="<div>x</div>")
    with_parent = WorkItemDraft(
        project="Alpha", title="Titel", description_html="<div>x</div>", parent_id=111
    )
    first, second = (f"{BASE}/_apis/wit/attachments/{name}" for name in ("a", "b"))
    devops_client = _client(BASE)
    before = devops_client.build_document(with_parent)
    draft = attach(
        with_parent,
        (TicketImage("a.png", PNG), TicketImage("b <1>.jpg", JPEG)),
        lambda project, name, data: first if name == "a.png" else second,
    )
    document = devops_client.build_document(draft)
    assert document[-2:] == [
        {"op": "add", "path": "/relations/-", "value": {"rel": "AttachedFile", "url": first}},
        {"op": "add", "path": "/relations/-", "value": {"rel": "AttachedFile", "url": second}},
    ]
    assert document[-3] == before[-1]
    assert document[-3]["value"]["rel"] == "System.LinkTypes.Hierarchy-Reverse"
    description = next(op for op in document if op["path"] == "/fields/System.Description")
    assert description["value"] == (
        f'<div>x</div><div><img src="{first}" alt="a.png"></div>'
        f'<div><img src="{second}" alt="b &lt;1&gt;.jpg"></div>'
    )
    # Ohne Bild bleibt das Ticket dasselbe Objekt, und das Dokument nennt keinen Anhang.
    assert attach(plain, (), lambda *_: pytest.fail("kein Upload ohne Bild")) is plain
    assert "AttachedFile" not in json.dumps(devops_client.build_document(plain))
    assert "AttachedFile" not in json.dumps(before)


# --- Prüfung der Bilder -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "data", "expected"),
    [
        ("Fehler.png", PNG, "Fehler.png"),
        ("C:\\Users\\jemand\\Bilder\\Fehler <1>.PNG", PNG, "Fehler -1.png"),
        ("../../etc/passwd", PNG, "passwd.png"),
        ("image.png", JPEG, "Screenshot 3.jpg"),
        ("", GIF, "Screenshot 3.gif"),
        ("foto.jpeg", JPEG, "foto.jpeg"),
        ("getarnt.png", WEBP, "getarnt.webp"),
        ("Fehler 12.30 Uhr", PNG, "Fehler 12.30 Uhr.png"),
        ("Übersicht (neu)_2.gif", GIF, "Übersicht (neu)_2.gif"),
        ('a"b&c.png', PNG, "a-b-c.png"),
        (".png", PNG, "Screenshot 3.png"),
        ("x" * 200 + ".png", PNG, "x" * 80 + ".png"),
    ],
)
def test_names_are_cleaned_and_end_as_the_content_says(
    raw: str, data: bytes, expected: str
) -> None:
    kind = images.image_kind(data)
    assert kind is not None
    assert image_name(raw, kind, 3) == expected


def test_images_are_checked_by_their_first_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    read = read_images([("", b""), ("a.gif", PNG), ("b.png", JPEG), ("c", GIF), ("d", WEBP)])
    assert [image.name for image in read] == ["a.png", "b.jpg", "c.gif", "d.webp"]
    assert read_images([]) == ()
    assert read_images([("", b"")]) == ()
    for wrong, message in (
        ([("bild.png", SVG)], "Bild 1 ist kein Bild im Format PNG, JPEG, GIF oder WebP"),
        ([("a.png", PNG), ("bild.png", b"%PDF-1.7")], "Bild 2 ist kein Bild"),
        ([("a.png", b"")], "Bild 1 ist leer"),
        ([("a.png", PNG + bytes(MAX_IMAGE_BYTES))], "Bild 1 ist größer als 5 MiB"),
        ([("a.png", PNG)] * (MAX_IMAGES + 1), "Höchstens 5 Bilder"),
    ):
        with pytest.raises(FormError, match=message) as error:
            read_images(wrong)
        assert error.value.field == "images"
    monkeypatch.setattr(images, "MAX_IMAGES_BYTES", 2 * len(PNG))
    assert len(read_images([("a.png", PNG)] * 2)) == 2
    with pytest.raises(FormError, match="zusammen größer"):
        read_images([("a.png", PNG)] * 3)


def test_the_form_with_all_images_stays_below_the_limit_of_the_web_server() -> None:
    assert images.MAX_IMAGES_BYTES < _MAX_BODY_BYTES < 21 * 1024 * 1024


# --- Formular -----------------------------------------------------------------------------------


def test_the_form_offers_images_and_says_where_they_end_up(client: TestClient) -> None:  # noqa: F811
    as_admin(client)
    page = client.get("/tickets/", params=FORM_ALPHA).text
    assert 'id="task" enctype="multipart/form-data"' in page
    assert '<label for="field-images">Bilder' in page
    assert 'type="file" id="field-images" name="images"' in page
    assert 'accept="image/png,image/jpeg,image/gif,image/webp" multiple' in page
    assert "Im Ticket stehen die Bilder am Ende des Beschreibungstextes" in page
    assert "höchstens 5, je höchstens 5 MiB, zusammen höchstens 20 MiB" in page
    assert 'aria-describedby="field-images-hint"' in page
    assert 'id="images-status" role="status" aria-live="polite"' in page
    script = client.get("/tickets/static/ticket.js").text
    assert "readAsDataURL" in script
    assert "createObjectURL" not in script


def test_images_follow_the_text_and_are_attached(
    client: TestClient,  # noqa: F811
    azure: ImageAzure,
) -> None:
    token = as_admin(client)
    answer = client.post(
        "/tickets/create",
        data=task(token),
        files=files(("C:\\Bilder\\Fehler <1>.PNG", PNG), ("image.png", JPEG)),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert azure.order == ["upload", "upload", "create"]
    assert azure.uploads == [("Alpha", "Fehler -1.png", PNG), ("Alpha", "Screenshot 2.jpg", JPEG)]
    (draft,) = azure.drafts
    first, second = (f"{BASE}/_apis/wit/attachments/guid-{n}?fileName=bild" for n in (1, 2))
    assert draft.description_html == (
        TEXT_HTML
        + f'<div><img src="{first}" alt="Fehler -1.png"></div>'
        + f'<div><img src="{second}" alt="Screenshot 2.jpg"></div>'
    )
    assert draft.attachments == (first, second)
    assert draft.parent_id == 111
    assert "(Bilder: 2)" in client.get("/admin/audit").text


def test_without_an_image_the_ticket_is_as_before(
    client: TestClient,  # noqa: F811
    azure: ImageAzure,
) -> None:
    token = as_admin(client)
    plain = client.post("/tickets/create", data=task(token), follow_redirects=False)
    # So schickt der Browser das Formular mit unbenutzter Dateiauswahl.
    empty = client.post(
        "/tickets/create", data=task(token), files=files(("", b"")), follow_redirects=False
    )
    assert plain.status_code == empty.status_code == 303
    assert azure.uploads == []
    assert azure.order == ["create", "create"]
    assert azure.drafts[0] == azure.drafts[1]
    assert azure.drafts[0].description_html == TEXT_HTML
    assert azure.drafts[0].attachments == ()
    assert "Bilder:" not in client.get("/admin/audit").text


@pytest.mark.parametrize(
    ("sent", "message"),
    [
        ([("bild.svg", SVG)], "Bild 1 ist kein Bild im Format PNG, JPEG, GIF oder WebP."),
        (
            [("bild.png", b"MZ" + bytes(64))],
            "Bild 1 ist kein Bild im Format PNG, JPEG, GIF oder WebP.",
        ),
        ([("a.png", PNG), ("leer.png", b"")], "Bild 2 ist leer."),
        ([("gross.png", PNG + bytes(MAX_IMAGE_BYTES))], "Bild 1 ist größer als 5 MiB."),
        ([("a.png", PNG)] * (MAX_IMAGES + 1), "Höchstens 5 Bilder je Ticket."),
    ],
)
def test_wrong_images_create_nothing_and_keep_the_text(
    client: TestClient,  # noqa: F811
    azure: ImageAzure,
    sent: list[tuple[str, bytes]],
    message: str,
) -> None:
    token = as_admin(client)
    answer = client.post("/tickets/create", data=task(token), files=files(*sent))
    assert answer.status_code == 400
    assert message + " Die Bilder bitte neu auswählen." in answer.text
    assert 'href="#field-images"' in answer.text
    assert 'aria-describedby="field-images-hint field-images-error" aria-invalid="true"' in (
        answer.text
    )
    assert 'value="  Zertifikat web01   tauschen "' in answer.text
    assert "&lt;b&gt;fett&lt;/b&gt;" in answer.text
    assert azure.uploads == []
    assert azure.drafts == []
    # Mit ticket.js bleibt die Seite stehen, und die Bilder sind noch gewählt.
    by_script = client.post("/tickets/create", data=task(token), files=files(*sent), headers=SCRIPT)
    assert by_script.status_code == 400
    assert by_script.json()["field"] == "images"
    assert by_script.json()["error"].endswith(message)


def test_other_errors_are_checked_before_any_upload(
    client: TestClient,  # noqa: F811
    azure: ImageAzure,
) -> None:
    token = as_admin(client)
    answer = client.post(
        "/tickets/create", data=task(token, title=" "), files=files(("a.png", PNG))
    )
    assert answer.status_code == 400
    assert "Bitte einen Titel angeben. Die Bilder bitte neu auswählen." in answer.text
    assert azure.uploads == []
    assert azure.drafts == []


@pytest.mark.parametrize("fail_at", [1, 2])
def test_a_failed_upload_creates_no_ticket(
    client: TestClient,  # noqa: F811
    azure: ImageAzure,
    fail_at: int,
) -> None:
    token = as_admin(client)
    azure.fail_upload_at = fail_at
    answer = client.post(
        "/tickets/create", data=task(token), files=files(("a.png", PNG), ("b.png", PNG))
    )
    assert answer.status_code == 502
    assert (
        "Azure DevOps hat ein Bild nicht angenommen: Azure DevOps antwortete mit HTTP 413."
        " Es ist keine Aufgabe entstanden. Die Bilder bitte neu auswählen."
    ) in answer.text
    assert "&lt;b&gt;fett&lt;/b&gt;" in answer.text
    assert len(azure.uploads) == fail_at - 1
    assert azure.drafts == []
    assert "create" not in azure.order
    assert "Noch keine Aufgabe angelegt." in client.get("/tickets/orders").text
    audit = client.get("/admin/audit").text
    assert "fehlgeschlagen" in audit
    assert "(Bild: Azure DevOps antwortete mit HTTP 413)" in audit


def test_a_refused_ticket_after_the_upload_says_to_choose_again(
    client: TestClient,  # noqa: F811
    azure: ImageAzure,
) -> None:
    token = as_admin(client)
    azure.fail = "create"
    answer = client.post("/tickets/create", data=task(token), files=files(("a.png", PNG)))
    assert answer.status_code == 502
    assert "Azure DevOps hat die Aufgabe abgelehnt" in answer.text
    assert "Die Bilder bitte neu auswählen." in answer.text
    assert len(azure.uploads) == 1
    assert azure.drafts == []
    by_script = client.post(
        "/tickets/create", data=task(token), files=files(("a.png", PNG)), headers=SCRIPT
    )
    assert "neu auswählen" not in by_script.json()["error"]
