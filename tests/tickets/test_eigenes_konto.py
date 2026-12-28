"""Das eigene Konto in Azure DevOps (seit 4.6.0) liest das Portal mit dem Zugriffstoken der
Person; von Hand trägt es niemand mehr ein, und ein Token gilt nur mit seinem Konto."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.devopsaccounts import DevopsAccounts
from infraportal.integrations.azuredevops.client import (
    AzureDevOpsClient,
    AzureDevOpsError,
    account_name,
)
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.runtime_settings import key_env
from infraportal.secretstore import SecretBox, SecretError, key_file_path
from infraportal.web import create_app

from ..conftest import FakeDevops, base_env
from .test_special import OWN, Azure, client, settings  # noqa: F401
from .test_tickets import BASE, OTHER, as_user, task

SLASH = chr(92)
ERIKA = f"FIRMA{SLASH}erika"
USER_ID = "00000000-0000-4000-8000-000000000001"


@dataclass
class NamedAzure(Azure):
    """Azure DevOps, das zum eigenen Token ein Konto nennt; zum gemeinsamen keines."""

    account: str = ERIKA
    fail: bool = False

    def current_account(self) -> str:
        if self.fail:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 401")
        return self.account if self.pat == OWN else ""


@pytest.fixture
def azure() -> NamedAzure:
    return NamedAzure()


def send(client: TestClient, token: str, path: str = "/account/devops-name", **data: str) -> str:  # noqa: F811
    answer = client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)
    assert answer.status_code == 303
    return answer.headers["location"].split("msg=")[1].split("#")[0]


def name_of(settings: Settings, username: str = "erika") -> str:  # noqa: F811
    return Repository(Database(settings.database_path)).azdo_name_of(username)


def identity(**properties: str) -> dict[str, object]:
    return {
        "authenticatedUser": {
            "id": USER_ID,
            "providerDisplayName": "Erika Muster",
            "properties": {
                key: {"$type": "System.String", "$value": value}
                for key, value in properties.items()
            },
        }
    }


def named(account: str, **names: str) -> dict[str, object]:
    answer = identity(Account=account)
    user = answer["authenticatedUser"]
    assert isinstance(user, dict)
    user.update(names)
    return answer


# --- Konto-Seite --------------------------------------------------------------------------------


def tokens(settings: Settings) -> list[str]:  # noqa: F811
    with Database(settings.database_path).connect() as conn:
        return [row["secret"] for row in conn.execute("SELECT secret FROM user_devops_tokens")]


def actions(settings: Settings) -> list[tuple[str, str]]:  # noqa: F811
    with Database(settings.database_path).connect() as conn:
        rows = conn.execute("SELECT action, target FROM audit_log ORDER BY id").fetchall()
    return [tuple(row) for row in rows if "Azure-DevOps" in row["action"]]


def test_the_account_is_shown_and_not_entered_by_hand(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    # Auch wer nur lesen darf, sieht sein Konto; ein Feld dafür gibt es nicht mehr.
    token = as_user(client, settings, "erika", ROLE_VIEWER, pat=False)
    page = client.get("/account").text
    assert 'name="azdo_name"' not in page
    assert "Noch kein Konto eingetragen." in page
    assert 'name="read"' not in page

    assert send(client, token, azdo_name=ERIKA) == "devops_name_manual"
    assert name_of(settings) == ""
    assert "nicht mehr von Hand" in client.get("/account?msg=devops_name_manual").text

    # Bestand bleibt stehen, auch ein von Hand eingetragenes Konto; leeren geht hier nicht.
    Repository(Database(settings.database_path)).set_azdo_name("erika", "Erika Muster")
    assert "Erika Muster" in client.get("/account").text
    assert send(client, token, azdo_name="  ") == "devops_name_manual"
    assert send(client, token) == "devops_name_manual"
    assert name_of(settings) == "Erika Muster"
    assert actions(settings) == []


def test_token_is_saved_with_the_account_it_belongs_to(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert send(client, token, read="1") == "devops_name_no_token"

    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    assert name_of(settings) == ERIKA
    assert len(tokens(settings)) == 1
    page = client.get("/account").text
    assert ERIKA in page
    assert 'name="read"' in page
    assert "drücken" not in page
    assert actions(settings) == [
        ("Azure-DevOps-Token hinterlegen", "erika"),
        ("Eigenes Azure-DevOps-Konto setzen", f"erika: {ERIKA}"),
    ]


def test_read_only_users_store_a_token_to_become_assignable(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    """Das Konto kommt nur noch aus dem Token; also hinterlegt es auch, wer nur liest."""
    token = as_user(client, settings, "erika", ROLE_VIEWER, pat=False)
    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    assert Repository(Database(settings.database_path)).azdo_people() == [("erika", ERIKA)]
    assert send(client, token, "/account/devops", remove="1") == "devops_removed"


def test_saving_a_token_replaces_an_account_entered_before(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    Repository(Database(settings.database_path)).set_azdo_name("erika", "erika@example.test")
    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    assert name_of(settings) == ERIKA


@pytest.mark.parametrize(
    ("case", "message", "said"),
    [
        ("rejected", "devops_rejected", "hat das Token nicht angenommen"),
        ("failing", "devops_account_unread", "kein Konto dazu genannt"),
        ("nameless", "devops_account_unread", "kein Konto dazu genannt"),
        ("plain", "devops_account_plain", "Identität: Lesen"),
    ],
)
def test_token_is_not_saved_unless_azure_devops_names_the_account_with_its_domain(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
    case: str,
    message: str,
    said: str,
) -> None:
    """Drei Gründe, drei Meldungen: Token abgelehnt, Konto nicht lesbar, Konto ohne Domäne.
    Gespeichert wird dann nichts, und ein früheres Konto bleibt."""
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    Repository(Database(settings.database_path)).set_azdo_name("erika", "alt@example.test")
    pat = OWN
    if case == "rejected":
        pat = "b" * 52  # dieses Token lehnt das nachgebaute Azure DevOps ab
    elif case == "failing":
        azure.fail = True
    else:
        azure.account = "" if case == "nameless" else "erika"

    assert send(client, token, "/account/devops", pat=pat) == message
    assert tokens(settings) == []
    assert name_of(settings) == "alt@example.test"
    assert actions(settings) == []
    page = client.get(f"/account?msg={message}").text
    assert "Nicht gespeichert" in page
    assert said in page
    assert pat not in page
    # Ohne Token legt die Person weiter nichts an.
    assert client.post("/tickets/create", data=task(token)).status_code == 403
    assert azure.world.drafts == []


def test_a_refused_new_token_keeps_the_stored_one(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    before = tokens(settings)
    azure.account = "erika"
    assert send(client, token, "/account/devops", pat=OWN) == "devops_account_plain"
    assert tokens(settings) == before
    assert name_of(settings) == ERIKA


def test_account_stays_as_it_was_when_the_token_cannot_be_encrypted(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    Repository(Database(settings.database_path)).set_azdo_name("erika", "alt@example.test")

    def broken(self: DevopsAccounts, user_id: int, value: str, expires_on: object = None) -> None:
        raise SecretError("Schlüssel fehlt")

    monkeypatch.setattr(DevopsAccounts, "set", broken)
    assert send(client, token, "/account/devops", pat=OWN) == "devops_unsaved"
    assert tokens(settings) == []
    assert name_of(settings) == "alt@example.test"
    assert actions(settings) == []


def test_account_is_read_again_with_the_own_token(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    users = Repository(Database(settings.database_path))

    # Bestand: ein Konto ohne Domäne. Das Konto sagt, was zu tun ist; der Knopf ersetzt es.
    users.set_azdo_name("erika", "erika")
    assert "„Aus Azure DevOps lesen“ drücken" in client.get("/account").text
    assert send(client, token, read="1") == "devops_name_read"
    assert name_of(settings) == ERIKA
    users.set_azdo_name("erika", "")
    assert "noch kein Konto eingetragen" in client.get("/account").text
    assert send(client, token, read="1") == "devops_name_read"
    assert name_of(settings) == ERIKA

    # Ohne Domäne, ohne Konto oder ohne Antwort bleibt das eingetragene Konto.
    azure.account = "erika"
    assert send(client, token, read="1") == "devops_name_read_plain"
    azure.account = ""
    assert send(client, token, read="1") == "devops_name_unread"
    azure.account, azure.fail = ERIKA, True
    assert send(client, token, read="1") == "devops_name_unread"
    assert name_of(settings) == ERIKA


def test_removing_the_token_keeps_the_account(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    """Andere weisen der Person weiter Tickets zu; sie selbst legt keine mehr an."""
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    assert send(client, token, "/account/devops", remove="1") == "devops_removed"
    assert tokens(settings) == []
    assert name_of(settings) == ERIKA
    assert Repository(Database(settings.database_path)).azdo_people() == [("erika", ERIKA)]
    assert "Ohne eigenes Token legst du im Portal kein Ticket" in client.get("/account").text
    assert client.post("/tickets/create", data=task(token)).status_code == 403
    assert azure.world.drafts == []


# --- Anbindung ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (identity(Account="erika", Domain="FIRMA"), ERIKA),
        (identity(Account=ERIKA, Domain="FIRMA"), ERIKA),
        (identity(Account="erika@example.test", Domain="ein-mandant"), "erika@example.test"),
        (identity(Account="erika"), "erika"),
        (named("erika", providerDisplayName=ERIKA), ERIKA),
        (named("erika", uniqueName=ERIKA), ERIKA),
        (named("erika", providerDisplayName=f"FIRMA{SLASH}max"), "erika"),
        (identity(), "Erika Muster"),
        ({"authenticatedUser": {"id": "0" * 8 + "-0000-0000-0000-" + "0" * 12}}, ""),
        ({"authenticatedUser": {"providerDisplayName": "Anonymous"}}, ""),
        (identity(Account="x" * 201), ""),
        ({}, ""),
        ([], ""),
    ],
)
def test_account_name_from_the_answer(answer: object, expected: str) -> None:
    assert account_name(answer) == expected


def test_current_account_asks_without_a_version(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    handler.body = json.dumps(identity(Account="erika", Domain="FIRMA")).encode()
    config = AzureDevOpsConfig(url=url, pat="pat-geheim", work_item_type="Aufgabe")
    assert AzureDevOpsClient(config).current_account() == ERIKA
    path = handler.received[-1][0]
    assert path.endswith("/_apis/connectionData")
    assert "api-version" not in path


# --- Domäne nachschlagen (seit 4.7.2) -----------------------------------------------------------


def answering(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, object]
) -> tuple[AzureDevOpsClient, list[str]]:
    """Client, der je Adresse (Ende des Pfads) eine feste Antwort bekommt; ein
    ``AzureDevOpsError`` als Antwort wird ausgelöst. Dazu die Liste der gefragten Adressen."""
    config = AzureDevOpsConfig(
        url="https://devops.example.test/sammlung", pat="pat-geheim", work_item_type="Aufgabe"
    )
    asked: list[str] = []

    def fake(
        url: str, params: dict[str, str], *, body: object | None = None, versioned: bool = True
    ) -> object:
        asked.append(url.rsplit("/_apis/", 1)[-1])
        answer = answers[asked[-1]]
        if isinstance(answer, Exception):
            raise answer
        return answer

    found = AzureDevOpsClient(config)
    monkeypatch.setattr(found, "_json", fake)
    return found, asked


def assigned(unique: str, identity_id: str = USER_ID) -> dict[str, object]:
    person = {"displayName": "Erika Muster", "uniqueName": unique, "id": identity_id}
    return {"value": [{"id": 7, "fields": {"System.AssignedTo": person}}]}


DENIED = AzureDevOpsError("Azure DevOps antwortete mit HTTP 403")
OTHER_ID = "11111111-2222-3333-4444-555555555555"


def test_domain_comes_from_the_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    full = identity(Account="erika", Domain="FIRMA")["authenticatedUser"]
    found, asked = answering(
        monkeypatch,
        {"connectionData": identity(Account="erika"), "identities": {"value": [full]}},
    )
    assert found.current_account() == ERIKA
    assert asked == ["connectionData", "identities"]


def test_domain_comes_from_an_own_work_item(monkeypatch: pytest.MonkeyPatch) -> None:
    found, asked = answering(
        monkeypatch,
        {
            "connectionData": identity(Account="erika"),
            "identities": DENIED,
            "wit/wiql": {"workItems": [{"id": 7}]},
            "wit/workitemsbatch": assigned(ERIKA),
        },
    )
    assert found.current_account() == ERIKA
    assert asked == ["connectionData", "identities", "wit/wiql", "wit/workitemsbatch"]


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        # Gleiche Identität: Die Schreibweise gilt, auch mit anderem Kontonamen.
        (assigned(f"FIRMA{SLASH}e.muster"), f"FIRMA{SLASH}e.muster"),
        # Fremde Identität, aber der Name endet auf das Konto.
        (assigned(f"FIRMA{SLASH}ERIKA", OTHER_ID), f"FIRMA{SLASH}ERIKA"),
        # Fremde Identität und anderer Name: gilt nicht.
        (assigned(f"FIRMA{SLASH}max", OTHER_ID), "erika"),
        # Ohne Domäne hilft der Eintrag nicht.
        (assigned("erika"), "erika"),
        ({"value": []}, "erika"),
    ],
)
def test_own_work_item_must_name_the_same_account(
    monkeypatch: pytest.MonkeyPatch, items: dict[str, object], expected: str
) -> None:
    found, _asked = answering(
        monkeypatch,
        {
            "connectionData": identity(Account="erika"),
            "identities": {"value": []},
            "wit/wiql": {"workItems": [{"id": 7}]},
            "wit/workitemsbatch": items,
        },
    )
    assert found.current_account() == expected


def test_account_stays_plain_when_nothing_names_the_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found, asked = answering(
        monkeypatch,
        {"connectionData": identity(Account="erika"), "identities": DENIED, "wit/wiql": DENIED},
    )
    assert found.current_account() == "erika"
    assert asked == ["connectionData", "identities", "wit/wiql"]

    # Ohne zugewiesenes Arbeitselement fragt das Portal nicht weiter.
    found, asked = answering(
        monkeypatch,
        {
            "connectionData": identity(Account="erika"),
            "identities": {"value": []},
            "wit/wiql": {"workItems": []},
        },
    )
    assert found.current_account() == "erika"
    assert asked == ["connectionData", "identities", "wit/wiql"]


def test_no_further_question_when_the_answer_names_the_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found, asked = answering(
        monkeypatch, {"connectionData": identity(Account="erika", Domain="FIRMA")}
    )
    assert found.current_account() == ERIKA
    assert asked == ["connectionData"]
    found, asked = answering(monkeypatch, {"connectionData": {}})
    assert found.current_account() == ""
    assert asked == ["connectionData"]


# --- Seit 4.10.0: Härtungen aus der Sicherheitsprüfung ---------------------------------------


class Renewing:
    """Ein Client, der wie der echte mit einem anderen Token weiterarbeitet."""

    def __init__(self, pat: str = "") -> None:
        self.pat = pat

    def with_pat(self, pat: str) -> Renewing:
        return Renewing(pat)


def store_of(settings: Settings, url: str = BASE) -> tuple[DevopsAccounts, SecretBox]:  # noqa: F811
    box = SecretBox(key_file_path(key_env(settings.database_path)))
    database = Database(settings.database_path)
    return DevopsAccounts(database, lambda: box, url, settings.display_timezone), box


def user_id(settings: Settings, username: str) -> int:  # noqa: F811
    with Database(settings.database_path).connect() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    return int(row["id"])


def test_only_five_tokens_are_checked_in_a_quarter_of_an_hour(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    # Ein gespeichertes Token zählt nicht mit.
    for _ in range(6):
        assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    before = tokens(settings)
    azure.account = "erika"
    for _ in range(5):
        assert send(client, token, "/account/devops", pat=OWN) == "devops_account_plain"
    assert send(client, token, "/account/devops", pat=OWN) == "devops_throttled"
    assert send(client, token, read="1") == "devops_throttled"
    assert tokens(settings) == before
    assert "höchstens fünf" in client.get("/account?msg=devops_throttled").text
    # Die Grenze gilt je Person.
    client.cookies.clear()
    other = as_user(client, settings, "otto", ROLE_USER, pat=False)
    assert send(client, other, "/account/devops", pat=OWN) == "devops_account_plain"


def test_stored_token_names_its_user_and_is_refused_in_another_row(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    Repository(Database(settings.database_path)).create_user("otto", OTHER, ROLE_USER)
    erika, otto = user_id(settings, "erika"), user_id(settings, "otto")
    store, box = store_of(settings)
    (secret,) = tokens(settings)
    assert box.decrypt(secret) == f"azdo-pat|{erika}|{BASE}|{OWN}"
    assert store.own_client(erika, Renewing()).pat == OWN

    # Wer nur die Datenbank schreiben kann, kopiert den Wert in die eigene Zeile.
    with Database(settings.database_path).transaction() as conn:
        conn.execute(
            "INSERT INTO user_devops_tokens (user_id, secret, url, updated_at)"
            " SELECT ?, secret, url, updated_at FROM user_devops_tokens",
            (otto,),
        )
    with pytest.raises(AzureDevOpsError, match="neu eintragen"):
        store.own_client(otto, Renewing())
    with pytest.raises(AzureDevOpsError, match="neu eintragen"):
        store.client_for(otto, Renewing())
    assert store.own_client(erika, Renewing()).pat == OWN


def test_tokens_from_before_are_bound_once_and_unbound_ones_refused_afterwards(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    as_user(client, settings, "erika", ROLE_USER, pat=False)
    Repository(Database(settings.database_path)).create_user("otto", OTHER, ROLE_USER)
    erika, otto = user_id(settings, "erika"), user_id(settings, "otto")
    store, box = store_of(settings)

    def insert(uid: int, plain: str) -> None:
        with Database(settings.database_path).transaction() as conn:
            conn.execute(
                "INSERT INTO user_devops_tokens (user_id, secret, url, updated_at)"
                " VALUES (?, ?, ?, '2026-12-01T08:00:00+00:00')",
                (uid, box.encrypt(plain), BASE),
            )

    # Stand von vor 4.10.0: nur das Token, ohne Bindung.
    insert(erika, OWN)
    assert store.own_client(erika, Renewing()).pat == OWN
    (secret,) = tokens(settings)
    assert box.decrypt(secret) == f"azdo-pat|{erika}|{BASE}|{OWN}"

    # Danach taucht ein ungebundener Wert auf, etwa das gemeinsame Token: gilt nicht.
    insert(otto, "p" * 52)
    with pytest.raises(AzureDevOpsError, match="neu eintragen"):
        store.own_client(otto, Renewing())


def test_personal_tokens_need_https(tmp_path: Path) -> None:
    plain = "http://devops.example.test/Sammlung"
    changed = load_settings({**base_env(tmp_path), "AZDO_URL": plain, "AZDO_PAT": "p" * 52})
    Database(changed.database_path).migrate()
    azure = NamedAzure()
    app = create_app(changed, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as http_client:
        token = as_user(http_client, changed, "erika", ROLE_USER, pat=False)
        assert send(http_client, token, "/account/devops", pat=OWN) == "devops_http"
        assert tokens(changed) == []
        assert "ohne https" in http_client.get("/account?msg=devops_http").text

    # Ein Token, das schon da ist, verwendet das Portal dann auch nicht.
    store, _ = store_of(changed, plain)
    assert store.secure is False
    store.set(user_id(changed, "erika"), OWN)
    with pytest.raises(AzureDevOpsError, match="ohne https"):
        store.own_client(user_id(changed, "erika"), Renewing())
    assert store_of(changed)[0].secure is True


def test_locking_a_user_removes_the_token_and_keeps_the_account(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: NamedAzure,
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert send(client, token, "/account/devops", pat=OWN) == "devops_saved"
    repository = Repository(Database(settings.database_path))
    repository.set_disabled("erika", True, "Test")
    assert tokens(settings) == []
    assert name_of(settings) == ERIKA
    repository.set_disabled("erika", False)
    assert tokens(settings) == []
