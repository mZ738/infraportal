"""Installationsfenster je Umgebung (seit 3.45.0)."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from infraportal.software.windows import (
    ANYTIME,
    WindowError,
    parse_window,
    parse_windows,
    window_for,
)

BERLIN = ZoneInfo("Europe/Berlin")


def at(text: str) -> datetime:
    """Wanduhrzeit in Berlin als UTC."""
    return datetime.fromisoformat(text).replace(tzinfo=BERLIN).astimezone(UTC)


def test_overnight_window_on_workdays_and_the_whole_weekend() -> None:
    window = parse_window("Mo-Fr 18:00-06:00; Sa-So")
    # 2026-12-07 ist ein Montag.
    assert not window.contains(at("2026-12-07 12:00"), BERLIN)
    assert window.contains(at("2026-12-07 18:00"), BERLIN)
    assert window.contains(at("2026-12-08 05:59"), BERLIN)
    assert not window.contains(at("2026-12-08 06:00"), BERLIN)
    # Freitagabend geht nahtlos ins Wochenende, das bis Montag 0:00 reicht.
    assert window.contains(at("2026-12-12 03:00"), BERLIN)
    assert window.contains(at("2026-12-13 23:59"), BERLIN)
    assert not window.contains(at("2026-12-14 00:30"), BERLIN)
    assert window.next_start(at("2026-12-07 12:00"), BERLIN) == at("2026-12-07 18:00")
    assert window.next_start(at("2026-12-14 00:30"), BERLIN) == at("2026-12-14 18:00")
    inside = at("2026-12-07 19:00")
    assert window.next_start(inside, BERLIN) == inside


def test_window_after_sunday_wraps_into_next_week() -> None:
    window = parse_window("So 22:00-02:00")
    assert window.contains(at("2026-12-14 01:00"), BERLIN)  # Montag 1 Uhr
    assert window.next_start(at("2026-12-14 03:00"), BERLIN) == at("2026-12-20 22:00")


def test_next_start_across_daylight_saving_change() -> None:
    window = parse_window("So 03:00-04:00")
    # Am 2027-03-28 springt die Uhr von 2:00 auf 3:00 (Sommerzeit, UTC+2).
    assert window.next_start(at("2027-03-27 12:00"), BERLIN) == datetime(
        2027, 3, 28, 1, 0, tzinfo=UTC
    )


def test_always_and_lookup_by_environment() -> None:
    windows = parse_windows(
        ["Produktion: Mo-Fr 18:00-06:00; Sa-So", "Test: jederzeit", "*: täglich 20:00-22:00"]
    )
    assert window_for(windows, "produktion").text == "Mo-Fr 18:00-06:00; Sa-So"
    assert window_for(windows, "Test").always
    assert window_for(windows, "Entwicklung").text == "täglich 20:00-22:00"
    assert window_for(windows, "").text == "täglich 20:00-22:00"
    assert window_for(parse_windows([]), "Produktion") is ANYTIME
    assert parse_window("täglich").always


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (["Produktion Mo-Fr"], "Zeile 1: als „Umgebung: Regeln“"),
        (["Produktion: Mx-Fr"], "Tage „Mx-Fr“ unbekannt"),
        (["Produktion: Mo 25:00-06:00"], "Uhrzeit „25:00“ ungültig"),
        (["Produktion: Mo 18:00"], "als HH:MM-HH:MM"),
        (["Test: jederzeit", "test: Mo"], "Zeile 2: Umgebung „test“ steht doppelt"),
        (["Produktion: ;"], "keine Regel"),
    ],
)
def test_invalid_windows_name_the_place(lines: list[str], message: str) -> None:
    with pytest.raises(WindowError, match=message):
        parse_windows(lines)
