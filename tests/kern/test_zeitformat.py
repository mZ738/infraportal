"""Datum und Uhrzeit im Portal: überall TT.MM.JJJJ und 24 Stunden, nie AM/PM."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from infraportal.dates import (
    field_clock,
    field_moment,
    format_clock,
    format_moment,
    parse_clock,
    parse_day,
    parse_moment,
)

SOURCE = Path(__file__).parents[2] / "src" / "infraportal"
BERLIN = ZoneInfo("Europe/Berlin")
NATIVE = re.compile(r"""type\s*=\s*["']?(date|time|datetime-local|month|week)\b""")
"""Eingabefelder, deren Anzeige der Sprache des Browsers folgt."""
TWELVE_HOURS = re.compile(r"%I|%p\b|hour12|\bAM/PM\b")


def _files(*suffixes: str) -> list[Path]:
    found = [p for s in suffixes for p in SOURCE.rglob(f"*{s}") if "vendor" not in p.parts]
    assert len(found) > 50
    return found


def test_no_template_uses_a_native_date_or_time_field() -> None:
    bad = [
        f"{p.relative_to(SOURCE)}: {m.group(0)}"
        for p in _files(".html", ".js")
        for m in NATIVE.finditer(p.read_text(encoding="utf-8"))
    ]
    assert bad == [], "Makros day_input, time_input und moment_input aus _form.html nehmen"


def test_nothing_formats_with_twelve_hours() -> None:
    bad = [
        str(p.relative_to(SOURCE))
        for p in _files(".html", ".js", ".py")
        if p.name != "dates.py" and TWELVE_HOURS.search(p.read_text(encoding="utf-8"))
    ]
    assert bad == []


def test_clock_takes_24_hours_only() -> None:
    assert parse_clock("22:00") == time(22)
    assert parse_clock(" 7:05 ") == time(7, 5)
    assert parse_clock("00:00:00") == time(0)
    assert format_clock(time(7, 5)) == "07:05"
    assert (field_clock("7:05"), field_clock(""), field_clock("abends")) == ("07:05", "", "abends")
    for bad in ("", "24:00", "12:60", "10:00 PM", "10 Uhr", "22:00:30", "22"):
        with pytest.raises(ValueError, match="HH:MM"):
            parse_clock(bad)


def test_moment_takes_german_and_iso() -> None:
    wanted = datetime(2026, 12, 29, 22, 15, tzinfo=BERLIN)
    for text in ("29.12.2026 22:15", "29.12.2026, 22:15", "2026-12-29T22:15", "2026-12-29 22:15"):
        assert parse_moment(text, BERLIN) == wanted, text
    assert format_moment(wanted.astimezone(UTC), BERLIN) == "29.12.2026 22:15"
    assert format_moment(None, BERLIN) == ""
    assert field_moment("2026-12-29T22:15") == "29.12.2026 22:15"
    assert field_moment("morgen") == "morgen"
    for bad in (
        "",
        "29.12.2026",
        "22:15",
        "29.12.2026 24:00",
        "31.02.2026 10:00",
        "29.12.2026 10:00 PM",
        "2026-12-29T22:15+01:00",
    ):
        with pytest.raises(ValueError, match=r"TT\.MM\.JJJJ HH:MM"):
            parse_moment(bad, BERLIN)


def test_days_that_do_not_exist_are_refused() -> None:
    assert parse_day("28.02.2027") == date(2027, 2, 28)
    with pytest.raises(ValueError, match=r"TT\.MM\.JJJJ"):
        parse_day("31.02.2027")


def test_moment_in_the_nights_of_the_clock_change() -> None:
    # 02:30 gibt es am 28.03.2027 nicht: eine Stunde später, 03:30 Sommerzeit.
    spring = parse_moment("28.03.2027 02:30", BERLIN)
    assert spring.astimezone(UTC) == datetime(2027, 3, 28, 1, 30, tzinfo=UTC)
    assert format_moment(spring.astimezone(UTC), BERLIN) == "28.03.2027 03:30"
    # 02:30 gibt es am 31.10.2027 zweimal: gemeint ist das erste Mal (Sommerzeit).
    autumn = parse_moment("31.10.2027 02:30", BERLIN)
    assert autumn.astimezone(UTC) == datetime(2027, 10, 31, 0, 30, tzinfo=UTC)
