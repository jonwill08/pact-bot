"""Pillow canvas helpers: contrast, wrapping, logos, court watermark."""

from __future__ import annotations

from io import BytesIO
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

from . import brand


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = brand.font_path(bold)
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default()


def luminance(rgb: tuple[int, int, int]) -> float:
    r, g, b = [c / 255 for c in rgb]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ink_on(bg: tuple[int, int, int]) -> tuple[int, int, int]:
    return brand.NAVY if luminance(bg) > 0.62 else brand.WHITE


def _open(path: Path) -> Image.Image:
    img = Image.open(path)
    return img.convert("RGBA")


@lru_cache(maxsize=2)
def league_wolf(path: Path) -> Image.Image:
    # The supplied pink artwork has a white canvas. Retain its pink ink,
    # not the surrounding white rectangle, for dark broadcast backgrounds.
    img = _open(path)
    r,g,b,a = img.split()
    mask = ImageChops.subtract(r,g).point(lambda v: min(255, v*4))
    mask = ImageChops.multiply(mask,a)
    result = Image.new("RGBA",img.size,brand.PINK+(0,))
    result.putalpha(mask)
    bounds = mask.getbbox()
    return result.crop(bounds) if bounds else result

def fit_image(img: Image.Image, box: tuple[int, int]) -> Image.Image:
    w, h = box
    scaled = img.copy()
    scaled.thumbnail((w, h), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(scaled, ((w - scaled.width) // 2, (h - scaled.height) // 2), scaled)
    return out


@lru_cache(maxsize=64)
def load_mark(team: str | None, box: tuple[int, int]) -> Image.Image:
    path = brand.logo_path(team)
    if path and path.is_file():
        try:
            return fit_image(league_wolf(path) if not team else _open(path), box)
        except Exception:
            pass
    pal = brand.team_palette(team or "")
    img = Image.new("RGBA", box, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = max(2, min(box) // 16)
    d.ellipse((pad, pad, box[0] - pad, box[1] - pad), fill=pal["primary"] + (255,))
    initials = "".join(ch for ch in brand.short_team(team or "P") if ch.isalnum())[:2].upper() or "P"
    font = load_font(max(14, min(box) // 3), bold=True)
    bbox = d.textbbox((0, 0), initials, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(((box[0] - tw) / 2 - bbox[0], (box[1] - th) / 2 - bbox[1]), initials, font=font, fill=pal["ink"])
    return img


class Frame:
    def __init__(self, kind: str = "poster"):
        if kind not in brand.SIZES:
            raise ValueError(f"unknown size {kind}")
        self.kind = kind
        self.w, self.h = brand.SIZES[kind]
        self.compact = kind == "preview"
        self.img = Image.new("RGB", (self.w, self.h), brand.NAVY)
        self.draw = ImageDraw.Draw(self.img)
        self.margin = 36 if self.compact else 48

    def refresh(self) -> None:
        self.draw = ImageDraw.Draw(self.img)

    def paste_mark(self, mark: Image.Image, xy: tuple[int, int]) -> None:
        base = self.img.convert("RGBA")
        base.alpha_composite(mark, xy)
        self.img = base.convert("RGB")
        self.refresh()

    def gradient(self) -> None:
        overlay = Image.new("RGB", (self.w, self.h), brand.NAVY)
        pix = overlay.load()
        for y in range(self.h):
            t = y / max(1, self.h - 1)
            r = int(brand.NAVY[0] * (1 - t) + brand.NAVY_2[0] * t)
            g = int(brand.NAVY[1] * (1 - t) + brand.NAVY_2[1] * t)
            b = int(brand.NAVY[2] * (1 - t) + 28 * t)
            ImageDraw.Draw(overlay).line((0,y,self.w-1,y),fill=(r,g,b))
        self.img.paste(overlay)
        self.draw = ImageDraw.Draw(self.img)
        # Pink rail
        self.draw.rectangle((0, 0, 14, self.h), fill=brand.PINK)
        self.draw.rectangle((0, 0, self.w, 8), fill=brand.PINK)

    def court(self) -> None:
        layer = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        cx, cy = self.w // 2, int(self.h * 0.58)
        color = brand.PINK + (28,)
        d.ellipse((cx - 220, cy - 220, cx + 220, cy + 220), outline=color, width=6)
        d.rectangle((cx - 80, cy - 140, cx + 80, cy + 140), outline=color, width=5)
        d.arc((cx - 160, cy - 80, cx + 160, cy + 240), 200, 340, fill=color, width=5)
        self.img = Image.alpha_composite(self.img.convert("RGBA"), layer).convert("RGB")
        self.draw = ImageDraw.Draw(self.img)

    def wolf(self, alpha: int = 40) -> None:
        path = brand.wolf_path()
        if not path:
            return
        try:
            wolf = league_wolf(path)
        except Exception:
            return
        size = int(self.w * (0.28 if self.compact else 0.42))
        wolf = fit_image(wolf, (size, size))
        faded = wolf.copy()
        faded.putalpha(wolf.getchannel("A").point(lambda a: a * alpha // 255))
        x = self.w - size - 20
        y = 20 if self.compact else 80
        base = self.img.convert("RGBA")
        base.alpha_composite(faded, (x, y))
        self.img = base.convert("RGB")
        self.draw = ImageDraw.Draw(self.img)

    def header(self, kicker: str, title: str, sub: str = "") -> int:
        mark = load_mark(None, (72, 72) if self.compact else (96, 96))
        self.paste_mark(mark, (self.margin + 8, 22))
        x = self.margin + (92 if self.compact else 120)
        y = 26
        self.text(kicker.upper(), x, y, 18 if self.compact else 22, bold=True, fill=brand.PINK)
        y += 26 if self.compact else 32
        self.fit(title, x, y, self.w - x - self.margin, 36 if self.compact else 48, bold=True)
        y += 42 if self.compact else 56
        if sub:
            self.fit(sub, x, y, self.w - x - self.margin, 18 if self.compact else 22, fill=brand.MUTED)
            y += 26 if self.compact else 32
        return y + 8

    def footer(self, line: str) -> None:
        y = self.h - (44 if self.compact else 56)
        self.draw.rectangle((0, y - 12, self.w, self.h), fill=(6, 4, 12))
        self.draw.rectangle((0, y - 12, self.w, y - 6), fill=brand.PINK)
        self.fit(line, self.margin, y, self.w - 2 * self.margin, 18 if self.compact else 20, fill=brand.MUTED)

    def rounded(self, box: tuple[int, int, int, int], fill, radius: int = 18) -> None:
        self.draw.rounded_rectangle(box, radius=radius, fill=fill)

    def text(self, s: str, x: int, y: int, size: int, *, bold: bool = False, fill=brand.WHITE) -> None:
        font = load_font(size, bold)
        self.draw.text((x + 1, y + 1), s, font=font, fill=(0, 0, 0, 160))
        self.draw.text((x, y), s, font=font, fill=fill)

    def measure(self, s: str, size: int, bold: bool = False) -> tuple[int, int]:
        font = load_font(size, bold)
        b = self.draw.textbbox((0, 0), s, font=font)
        return b[2] - b[0], b[3] - b[1]

    def fit(self, s: str, x: int, y: int, max_w: int, size: int, *, bold: bool = True, fill=brand.WHITE, min_size: int = 16) -> int:
        text = s or ""
        used = size
        while used > min_size:
            w, _ = self.measure(text, used, bold)
            if w <= max_w:
                break
            used -= 1
        if self.measure(text, used, bold)[0] > max_w:
            while text and self.measure(text + "…", used, bold)[0] > max_w:
                text = text[:-1]
            text = (text[:-1] + "…") if text else "…"
        self.text(text, x, y, used, bold=bold, fill=fill)
        return used

    def wrap(self, s: str, max_w: int, size: int, *, bold: bool = False, max_lines: int = 4) -> list[str]:
        words = (s or "").split()
        if not words:
            return []
        lines: list[str] = []
        cur = words[0]
        for w in words[1:]:
            trial = f"{cur} {w}"
            if self.measure(trial, size, bold)[0] <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) > max_lines:
            kept = lines[:max_lines]
            last = kept[-1]
            while last and self.measure(last + "…", size, bold)[0] > max_w:
                last = last[:-1]
            kept[-1] = (last + "…") if last else "…"
            return kept
        return lines

    def png_bytes(self) -> bytes:
        buf = BytesIO()
        self.img.save(buf, format="PNG", compress_level=5)
        return buf.getvalue()
