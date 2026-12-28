"""Erzeugt die drei mitgelieferten Hintergrundbilder des Portals (seit 3.53.0).

Aufruf aus dem Wurzelordner des Repositorys::

    .venv/Scripts/python.exe deploy/skripte/hintergruende.py

Schreibt ``src/infraportal/static/backgrounds/{light,grey,dark}.svg``. Die Bilder sind eigene
Arbeit, prozedural aus Sinuswellen gerechnet (fester Startwert, gleiches Ergebnis bei jedem Lauf),
und brauchen nur die Standardbibliothek. Sie bleiben bewusst blass: Text, der direkt auf dem
Seitenhintergrund steht, muss lesbar bleiben (Grundfarbe = ``--bg`` des Designs).
"""

from __future__ import annotations

import math
import random
import sys
from dataclasses import dataclass
from pathlib import Path

WIDTH = 1920
HEIGHT = 1080
TARGET = Path("src/infraportal/static/backgrounds")


@dataclass(frozen=True)
class Palette:
    name: str
    base: str
    """Grundfarbe, gleich ``--bg`` des Designs in base.css."""
    glow: tuple[str, str]
    """Zwei weiche Lichtflecken (oben links, unten rechts)."""
    glow_opacity: float
    waves: tuple[str, ...]
    """Farben der Wellenflächen, von hinten nach vorn."""
    wave_opacity: float
    line: str
    line_opacity: float
    seed: int


PALETTES = (
    Palette(
        name="light",
        base="#f5f6f8",
        glow=("#c9d8f7", "#c6ece9"),
        glow_opacity=0.55,
        waves=("#2357c6", "#0e7490", "#2357c6", "#6d28d9"),
        wave_opacity=0.045,
        line="#2357c6",
        line_opacity=0.07,
        seed=11,
    ),
    Palette(
        name="grey",
        base="#3a3f46",
        glow=("#4a5566", "#3f5559"),
        glow_opacity=0.6,
        waves=("#9dbdff", "#67e8f9", "#9dbdff", "#c4b5fd"),
        wave_opacity=0.05,
        line="#c3cad3",
        line_opacity=0.06,
        seed=23,
    ),
    Palette(
        name="dark",
        base="#12161c",
        glow=("#1c2a45", "#123238"),
        glow_opacity=0.7,
        waves=("#6e9bff", "#22d3ee", "#6e9bff", "#a78bfa"),
        wave_opacity=0.06,
        line="#8fb4ff",
        line_opacity=0.07,
        seed=37,
    ),
)


@dataclass(frozen=True)
class Wave:
    base: float
    parts: tuple[tuple[float, float, float], ...]
    """(Amplitude, Frequenz, Phase) je Sinusanteil."""

    def y(self, x: float, shift: float = 0.0) -> float:
        t = x / WIDTH
        return (
            self.base + shift + sum(a * math.sin(2 * math.pi * f * t + p) for a, f, p in self.parts)
        )


def _wave(rng: random.Random, base: float, height: float) -> Wave:
    parts = tuple(
        (
            height * rng.uniform(0.35, 1.0) / (k + 1),
            rng.uniform(0.4, 1.3) * (k + 1),
            rng.uniform(0, 6.3),
        )
        for k in range(3)
    )
    return Wave(base, parts)


def _smooth(points: list[tuple[float, float]]) -> str:
    """Catmull-Rom durch alle Punkte, als kubische Bézierkurven."""
    out = [f"M{points[0][0]:.1f},{points[0][1]:.1f}"]
    for i in range(len(points) - 1):
        p0 = points[max(i - 1, 0)]
        p1, p2 = points[i], points[i + 1]
        p3 = points[min(i + 2, len(points) - 1)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        out.append(f"C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} {p2[0]:.1f},{p2[1]:.1f}")
    return " ".join(out)


def _samples(wave: Wave, shift: float = 0.0) -> list[tuple[float, float]]:
    steps = 24
    return [(WIDTH * i / steps, wave.y(WIDTH * i / steps, shift)) for i in range(steps + 1)]


def render(palette: Palette) -> str:
    rng = random.Random(palette.seed)  # noqa: S311 - Bildmuster, kein Geheimnis
    defs = [
        f'<radialGradient id="g1" cx="0.12" cy="0.08" r="0.75">'
        f'<stop offset="0" stop-color="{palette.glow[0]}" stop-opacity="{palette.glow_opacity}"/>'
        f'<stop offset="1" stop-color="{palette.glow[0]}" stop-opacity="0"/></radialGradient>',
        f'<radialGradient id="g2" cx="0.92" cy="0.95" r="0.7">'
        f'<stop offset="0" stop-color="{palette.glow[1]}" stop-opacity="{palette.glow_opacity}"/>'
        f'<stop offset="1" stop-color="{palette.glow[1]}" stop-opacity="0"/></radialGradient>',
    ]
    body = [
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{palette.base}"/>',
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="url(#g1)"/>',
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="url(#g2)"/>',
    ]
    # Wellenflächen in der unteren Hälfte, nach vorn dichter.
    for i, color in enumerate(palette.waves):
        wave = _wave(rng, HEIGHT * (0.52 + 0.1 * i), 70 - 8 * i)
        path = _smooth(_samples(wave)) + f" L{WIDTH},{HEIGHT} L0,{HEIGHT} Z"
        gid = f"w{i}"
        opacity = palette.wave_opacity * (1 + 0.35 * i)
        defs.append(
            f'<linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="{color}" stop-opacity="{opacity:.3f}"/>'
            f'<stop offset="1" stop-color="{color}" stop-opacity="{opacity * 0.25:.3f}"/>'
            "</linearGradient>"
        )
        body.append(f'<path d="{path}" fill="url(#{gid})"/>')
    # Feine Fluglinien oben: eine Welle, mehrfach versetzt.
    flow = _wave(rng, HEIGHT * 0.22, 90)
    lines = []
    for k in range(14):
        lines.append(f'<path d="{_smooth(_samples(flow, shift=k * 13.0))}"/>')
    body.append(
        f'<g fill="none" stroke="{palette.line}" stroke-opacity="{palette.line_opacity}"'
        f' stroke-width="1.2">{"".join(lines)}</g>'
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg"'
        f' viewBox="0 0 {WIDTH} {HEIGHT}" preserveAspectRatio="xMidYMid slice">'
        f"<defs>{''.join(defs)}</defs>{''.join(body)}</svg>\n"
    )


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    target = root / TARGET
    target.mkdir(parents=True, exist_ok=True)
    for palette in PALETTES:
        path = target / f"{palette.name}.svg"
        path.write_text(render(palette), encoding="utf-8", newline="\n")
        print(f"{path.relative_to(root)}: {path.stat().st_size} Bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
