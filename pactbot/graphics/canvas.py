"""Pillow helpers for the social posts."""

from __future__ import annotations

from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from . import brand
from .brand import Theme

FACES = {
    "display": "BarlowCondensed-BlackItalic.ttf",
    "bold": "BarlowCondensed-Bold.ttf",
    "text": "BarlowCondensed-SemiBold.ttf",
    "fallback": "DejaVuSans-Bold.ttf",
}


@lru_cache(maxsize=256)
def load_font(size: int, face: str = "bold") -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(brand.FONTS / FACES[face]), size)


def _drawable(s: str) -> bool:
    """The display font covers Latin. Anything else (emoji-style gamertags) uses the wide fallback."""
    return all(ord(c) < 0x180 or c in "–—…’‘“”•" for c in s)


def mix(a, b, t: float):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


@lru_cache(maxsize=32)
def load_logo(team: str | None, size: int) -> Image.Image | None:
    path = brand.logo_path(team)
    if not path:
        return None
    img = Image.open(path).convert("RGBA")
    img = img.crop(img.getchannel("A").getbbox() or (0, 0, *img.size))
    scale = min(size / img.height, 1.3 * size / img.width)  # wide artwork may run wider than it is tall
    img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.Resampling.LANCZOS)
    if brand.theme(team).fade and size >= 200:
        edge = Image.new("L", img.size, 0)
        pad = size // 20
        ImageDraw.Draw(edge).rounded_rectangle((pad, pad, img.width - pad, img.height - pad), size // 7, fill=255)
        img.putalpha(ImageChops.multiply(img.getchannel("A"), edge.filter(ImageFilter.GaussianBlur(pad // 2))))
    return img


def _glow(size, color, box, strength: int) -> Image.Image:
    """A soft light, blurred at quarter size."""
    w, h = size
    mask = Image.new("L", (w // 4, h // 4), 0)
    ImageDraw.Draw(mask).ellipse([v // 4 for v in box], fill=strength)
    layer = Image.new("RGBA", size, color + (0,))
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(38)).resize(size, Image.Resampling.BILINEAR))
    return layer


class Post:
    margin = 64

    def __init__(self, theme: Theme, other: Theme | None = None):
        self.w, self.h = brand.SIZE
        self.theme = theme
        self.img = Image.new("RGBA", brand.SIZE, theme.base + (255,))
        self._background(theme, other)

    @property
    def draw(self) -> ImageDraw.ImageDraw:
        return ImageDraw.Draw(self.img)

    def _background(self, a: Theme, b: Theme | None) -> None:
        w, h = self.w, self.h
        if b:  # two teams: split the post on a slant
            half = Image.new("L", (w, h), 0)
            ImageDraw.Draw(half).polygon([(w * .60, 0), (w, 0), (w, h), (w * .40, h)], fill=255)
            self.img.paste(Image.new("RGBA", (w, h), b.base + (255,)), (0, 0), half)
            left = _glow((w, h), a.main, (-260, 120, 520, 900), 235)
            right = _glow((w, h), b.main, (560, 120, 1340, 900), 235)
            right.putalpha(ImageChops.multiply(right.getchannel("A"), half))
            left.putalpha(ImageChops.multiply(left.getchannel("A"), ImageChops.invert(half)))
            self.img.alpha_composite(left)
            self.img.alpha_composite(right)
        else:
            self.img.alpha_composite(_glow((w, h), a.main, (60, -140, 1020, 860), 245))
        stripes = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(stripes)
        for i, x in enumerate(range(-500, w + 500, 150)):
            d.polygon([(x + 330, 0), (x + 380 + 22 * (i % 3), 0), (x + 50 + 22 * (i % 3), h), (x, h)], fill=(255, 255, 255, 9))
        self.img.alpha_composite(stripes)
        # Darker toward the bottom, where the text sits.
        shade = Image.linear_gradient("L").resize((w, h)).point(lambda v: max(0, int((v - 95) * 1.25)))
        dark = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        dark.paste(Image.new("RGBA", (w, h), mix(a.base, (0, 0, 0), .35) + (255,)), (0, 0), shade)
        self.img.alpha_composite(dark)

    # text -------------------------------------------------------------

    def _font(self, s: str, size: int, face: str):
        return load_font(size, face) if _drawable(s) else load_font(max(12, int(size * .72)), "fallback")

    def width(self, s: str, size: int, face: str = "bold") -> float:
        return self._font(s, size, face).getlength(s)

    def fit_size(self, s: str, max_w: float, size: int, face: str = "bold", floor: int = 20) -> int:
        while size > floor and self.width(s, size, face) > max_w:
            size -= 2
        return size

    def text(self, s: str, x: float, y: float, size: int, *, face="bold", fill=brand.WHITE, max_w=None, anchor="ls") -> int:
        """Draw one line on baseline y, shrunk (then cut) to max_w. Returns the size used."""
        s = str(s)
        if max_w:
            size = self.fit_size(s, max_w, size, face)
            if self.width(s, size, face) > max_w:
                while s and self.width(s + "…", size, face) > max_w:
                    s = s[:-1]
                s += "…"
        self.draw.text((x, y), s, font=self._font(s, size, face), fill=fill, anchor=anchor)
        return size

    def wrap(self, s: str, max_w: float, size: int, face: str = "text", lines: int = 2) -> list[str]:
        out: list[str] = []
        for word in str(s).split():
            if out and self.width(f"{out[-1]} {word}", size, face) <= max_w:
                out[-1] += f" {word}"
            else:
                out.append(word)
        if len(out) > lines:
            last = out[lines - 1]
            while last and self.width(last + "…", size, face) > max_w:
                last = last[:-1]
            out = out[:lines - 1] + [last.rstrip(" ,;") + "…"]
        return out

    # shapes and art ---------------------------------------------------

    def panel(self, box, fill, alpha: int = 255, slant: int = 0, outline=None) -> None:
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        x0, y0, x1, y1 = box
        ImageDraw.Draw(layer).polygon([(x0 + slant, y0), (x1 + slant, y0), (x1, y1), (x0, y1)], fill=tuple(fill) + (alpha,), outline=outline)
        self.img.alpha_composite(layer)

    def logo(self, team: str | None, cx: float, cy: float, size: int, alpha: float = 1.0) -> None:
        """The team's artwork, or its name set large when it has none yet."""
        art = load_logo(team, size)
        if art is None:
            name = brand.short_team(team or "").upper()
            fs = self.fit_size(name, size * .92, int(size * .7), "display")
            self.text(name, cx, cy, fs, face="display", fill=mix(self.theme.base, brand.theme(team).accent, alpha), anchor="mm")
            return
        if alpha < 1:
            art = art.copy()
            art.putalpha(art.getchannel("A").point(lambda v: int(v * alpha)))
        self.img.alpha_composite(self._clip(art, cx, cy), (max(0, round(cx - art.width / 2)), max(0, round(cy - art.height / 2))))

    def _clip(self, art: Image.Image, cx: float, cy: float) -> Image.Image:
        x, y = round(cx - art.width / 2), round(cy - art.height / 2)
        return art.crop((max(0, -x), max(0, -y), min(art.width, self.w - x), min(art.height, self.h - y)))

    def masthead(self, left: str) -> None:
        self.text(left.upper(), self.margin, 82, 34, fill=self.theme.accent, max_w=640)
        self.text("PACT NETWORK", self.w - self.margin, 82, 34, face="display", anchor="rs")

    def png_bytes(self) -> bytes:
        buf = BytesIO()
        self.img.convert("RGB").save(buf, format="PNG", compress_level=5)
        return buf.getvalue()
