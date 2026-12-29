"""Erwähnungen mit „@“ in Kommentaren.

Erwähnen lässt sich mit dem Anzeigenamen (auch mit Leerzeichen, „@Anna Beispiel“) oder dem
Benutzernamen („@anna“), ohne Rücksicht auf Groß- und Kleinschreibung. Aufgelöst wird einmal,
beim Speichern, unter den Personen, die der Aufrufer nennt; das Ergebnis steht mit Anfang und
Länge am Kommentar (``task_comment_mentions``). Eine spätere Umbenennung ändert damit nur die
Anzeige, nie die gemeinte Person.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence

from markupsafe import Markup, escape

from .models import Comment, Mention, Person

_START = re.compile(r"(?<![\w@])@")
# Danach geht der Name nicht weiter: „@anna“ steckt weder in „@annabell“ noch in „@anna.b“.
_END = r"(?![\w]|[.\-@\\][\w])"


def _clean(name: str) -> str:
    return " ".join(name.split())


# Verglichen wird mit lower(), nicht casefold(): Das machte aus „ß“ ein „ss“, und das Muster
# passte nicht mehr auf den getippten Namen.


def handles(people: Sequence[Person]) -> dict[int, str]:
    """Was hinter „@“ für genau diese Person steht: der Anzeigename, bei Namensgleichheit der
    Benutzername."""
    labels = Counter(_clean(p.label).lower() for p in people)
    usernames = {p.username.lower(): p.id for p in people}
    found = {}
    for person in people:
        label = _clean(person.label)
        key = label.lower()
        unique = labels[key] == 1 and usernames.get(key, person.id) == person.id
        found[person.id] = label if unique else person.username
    return found


def _owners(people: Sequence[Person]) -> dict[str, int | None]:
    """Person je Name in Kleinbuchstaben; None bei einem Anzeigenamen, den mehrere tragen."""
    owners: dict[str, int | None] = {}
    for person in people:
        key = _clean(person.label).lower()
        owners[key] = person.id if owners.get(key, person.id) == person.id else None
    # Der Benutzername ist eindeutig und geht einem gleichen Anzeigenamen vor.
    owners.update({p.username.lower(): p.id for p in people})
    return owners


def resolve(name: str, people: Sequence[Person]) -> int | None:
    """Die Person mit genau diesem Anzeige- oder Benutzernamen; None, wenn keine oder mehrere."""
    return _owners(people).get(_clean(name).lower())


def _names(people: Sequence[Person]) -> list[tuple[re.Pattern[str], int | None]]:
    """Muster je Name, das längste zuerst. Ein mehrdeutiger Name steht ohne Person drin: Er zählt
    für niemanden, auch nicht für jemanden mit dem Benutzernamen „Anna“, wenn „@Anna Beispiel“
    dasteht."""
    return [
        (re.compile("[ \\t]+".join(map(re.escape, key.split(" "))) + _END, re.IGNORECASE), owner)
        for key, owner in sorted(_owners(people).items(), key=lambda entry: -len(entry[0]))
        if key
    ]


def find(text: str, people: Sequence[Person]) -> tuple[Mention, ...]:
    """Die Erwähnungen im Text; je Stelle gewinnt der längste passende Name."""
    if "@" not in text:
        return ()
    names = _names(people)
    found: list[Mention] = []
    position = 0
    while (at := _START.search(text, position)) is not None:
        position = at.end()
        for pattern, owner in names:
            match = pattern.match(text, at.end())
            if match is not None:
                position = match.end()
                if owner is not None:
                    found.append(Mention(at.start(), position - at.start(), owner))
                break
    return tuple(found)


def html(comment: Comment, people: Mapping[int, Person], refs: Callable[[str], Markup]) -> Markup:
    """Text des Kommentars mit Verweisen (``refs``); Erwähnte mit ihrem heutigen Anzeigenamen."""
    out: list[Markup] = []
    position = 0
    for mention in comment.mentions:
        person = people.get(mention.user_id)
        if person is None or mention.start < position:
            continue
        out.append(refs(comment.text[position : mention.start]))
        out.append(Markup('<span class="mention">@{}</span>').format(escape(person.label)))
        position = mention.start + mention.length
    out.append(refs(comment.text[position:]))
    return Markup("").join(out)
