"""League colors, team palettes, and bundled marks. No player photography."""

from __future__ import annotations

from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
FONTS = ASSETS / "fonts"
LOGOS = ASSETS / "logos"

NAVY = (0, 32, 72)
NAVY_2 = (15, 51, 92)
INK = NAVY
MUTED = (68, 94, 122)
BLUE = (112, 176, 224)
GOLD = (224, 176, 96)
WHITE = (255, 255, 255)
ICE = (238, 245, 251)
LINE = (207, 222, 237)
GREEN = (21, 112, 76)
RED = (167, 49, 63)
GREEN_BG = (230, 245, 237)
RED_BG = (253, 237, 239)

# Broadcast sizes. Poster is Discord; preview is website / Open Graph.
SIZES = {
    "poster": (1080, 1350),
    "preview": (1200, 630),
}

TEAM_COLORS: dict[str, dict[str, tuple[int, int, int]]] = {
    "team cut": {"primary": (166, 27, 105), "accent": (255, 164, 220), "ink": WHITE},
    "team algorithm": {"primary": (91, 45, 145), "accent": (212, 160, 23), "ink": WHITE},
    "team ahmad": {"primary": (91, 45, 145), "accent": (212, 160, 23), "ink": WHITE},
    "beasley elite": {"primary": (91, 45, 145), "accent": (212, 160, 23), "ink": WHITE},
    "team vee": {"primary": (23, 25, 29), "accent": (255, 197, 61), "ink": WHITE},
}

TEAM_LOGOS = {
    "team algorithm": "algorithm-logo.png",
    "team cut": "cut-logo.png",
    "team ahmad": "beasley-elite-logo.png",
    "beasley elite": "beasley-elite-logo.png",
    "team vee": "vee-astronaut-logo.png",
}

WOLF = "pact-wolf.webp"
LEAGUE_MARK = "pact-elite-logo.png"
FONT_REG = "DejaVuSans.ttf"
FONT_BOLD = "DejaVuSans-Bold.ttf"


def short_team(name: str) -> str:
    n = (name or "").strip()
    return n[5:] if n.lower().startswith("team ") else n or "League"


def team_key(name: str) -> str:
    return (name or "").strip().lower()


def team_palette(name: str) -> dict[str, tuple[int, int, int]]:
    return TEAM_COLORS.get(team_key(name), {"primary": NAVY_2, "accent": BLUE, "ink": WHITE})


def logo_path(name: str | None) -> Path | None:
    if not name:
        path = LOGOS / LEAGUE_MARK
        return path if path.is_file() else None
    file = TEAM_LOGOS.get(team_key(name))
    if file:
        path = LOGOS / file
        return path if path.is_file() else None
    return None


def wolf_path() -> Path | None:
    path = LOGOS / WOLF
    return path if path.is_file() else None


def font_path(bold: bool = False) -> Path:
    path = FONTS / (FONT_BOLD if bold else FONT_REG)
    if path.is_file():
        return path
    fallback = Path("/usr/share/fonts/truetype/dejavu") / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
    return fallback
