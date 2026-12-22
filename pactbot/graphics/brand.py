"""League and team colors, artwork and fonts. No player photography."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
FONTS = ASSETS / "fonts"
LOGOS = ASSETS / "logos"

WHITE = (255, 255, 255)
GREEN = (74, 222, 128)
RED = (248, 113, 113)

SIZE = (1080, 1350)  # 4:5, the tallest shape phone feeds show without cropping


@dataclass(frozen=True)
class Theme:
    base: tuple[int, int, int]    # near-black background
    main: tuple[int, int, int]    # the team's strong color
    accent: tuple[int, int, int]  # highlights; readable on base
    logo: str | None = None
    fade: bool = False            # artwork fills its square, so its edges are faded into the background


LEAGUE = Theme((4, 16, 38), (22, 74, 138), (224, 176, 96), "pact-elite-logo.png")
_AHMAD = Theme((20, 10, 34), (84, 38, 128), (224, 184, 74), "beasley-elite-logo.png")
TEAMS = {
    "algorithm": Theme((18, 8, 31), (104, 42, 168), (240, 172, 62), "algorithm-logo.png"),
    "ahmad": _AHMAD,
    "beasley elite": _AHMAD,
    "cut": Theme((28, 8, 21), (184, 38, 118), (255, 164, 220), "cut-logo.png"),
    "vee": Theme((9, 10, 13), (72, 78, 90), (255, 197, 61), "vee-astronaut-logo.png", True),
    "ej": Theme((5, 11, 19), (22, 88, 150), (150, 212, 255), "ej-wrist-syndicate-logo.webp", True),
    "tone": Theme((17, 11, 8), (190, 68, 12), (255, 155, 74), "tone-crashout-logo.webp", True),
}


def short_team(name: str) -> str:
    n = (name or "").strip()
    return n[5:] if n.lower().startswith("team ") else n or "League"


def theme(team: str | None) -> Theme:
    """A team's colors and logo. Teams without artwork yet get league colors and no logo."""
    if not team:
        return LEAGUE
    return TEAMS.get(short_team(team).lower()) or Theme(LEAGUE.base, LEAGUE.main, LEAGUE.accent)


def logo_path(team: str | None) -> Path | None:
    name = theme(team).logo
    return LOGOS / name if name and (LOGOS / name).is_file() else None
