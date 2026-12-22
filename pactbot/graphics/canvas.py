"""Pillow canvas helpers for the league broadcast design."""

from __future__ import annotations

from io import BytesIO
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

from . import brand


@lru_cache(maxsize=128)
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


def fit_image(img: Image.Image, box: tuple[int, int]) -> Image.Image:
    w, h = box
    scaled = img.copy()
    scaled.thumbnail((w, h), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(scaled, ((w - scaled.width) // 2, (h - scaled.height) // 2))
    return out


@lru_cache(maxsize=64)
def load_mark(team: str | None, box: tuple[int, int]) -> Image.Image:
    path = brand.logo_path(team)
    if path and path.is_file():
        try:
            return fit_image(_open(path), box)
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
        self.img = Image.new("RGB", (self.w, self.h), brand.ICE)
        self.draw = ImageDraw.Draw(self.img)
        self.margin = 36 if self.compact else 48

    def refresh(self) -> None:
        self.draw = ImageDraw.Draw(self.img)

    def paste_mark(self, mark: Image.Image, xy: tuple[int, int]) -> None:
        base = self.img.convert("RGBA")
        base.alpha_composite(mark, xy)
        self.img = base.convert("RGB")
        self.refresh()

    @property
    def content_end(self) -> int:
        return self.h - (58 if self.compact else 82)

    def header(self, kicker: str, title: str, sub: str = "") -> int:
        bar = 128 if self.compact else 195
        self.draw.rectangle((0, 0, self.w, bar), fill=brand.NAVY)
        self.draw.rectangle((0, bar, self.w, bar + 5), fill=brand.GOLD)
        m = self.margin
        tile = 94 if self.compact else 136
        tx = self.w - m - tile
        ty = (bar - tile) // 2
        self.rounded((tx, ty, tx + tile, ty + tile), brand.WHITE, 12)
        self.paste_mark(load_mark(None, (tile - 12, tile - 12)), (tx + 6, ty + 6))
        width = tx - m - 22
        self.fit(kicker.upper(), m, 15 if self.compact else 25, width,
                 16 if self.compact else 23, fill=brand.GOLD)
        self.fit(title, m, 37 if self.compact else 62, width,
                 42 if self.compact else 60, fill=brand.WHITE)
        self.fit(sub, m, 94 if self.compact else 142, width,
                 17 if self.compact else 24, bold=False, fill=brand.BLUE)
        return bar + (18 if self.compact else 28)

    def footer(self, line: str) -> None:
        y = self.content_end + 10
        self.draw.rectangle((0, y, self.w, self.h), fill=brand.WHITE)
        self.draw.line((0, y, self.w, y), fill=brand.LINE, width=2)
        self.fit(line, self.margin, y + (13 if self.compact else 22),
                 self.w - 2 * self.margin, 15 if self.compact else 20,
                 bold=False, fill=brand.MUTED)

    def trim(self, gap: int = 34) -> None:
        """Close the empty space between the content and the footer. Posters only; previews need a fixed size."""
        if self.compact:
            return
        end = self.content_end
        body = self.img.crop((0, 0, self.w, end))
        used = ImageChops.difference(body, Image.new("RGB", body.size, brand.ICE)).getbbox()
        bottom = (used[3] if used else 0) + gap
        if bottom >= end:
            return
        footer = self.img.crop((0, end, self.w, self.h))
        out = Image.new("RGB", (self.w, bottom + footer.height), brand.ICE)
        out.paste(self.img.crop((0, 0, self.w, bottom)), (0, 0))
        out.paste(footer, (0, bottom))
        self.img, self.h = out, out.height
        self.refresh()

    def rounded(self, box: tuple[int, int, int, int], fill, radius: int = 18) -> None:
        self.draw.rounded_rectangle(box, radius=radius, fill=fill)

    def text(self, s: str, x: int, y: int, size: int, *, bold: bool = False, fill=brand.INK) -> None:
        font = load_font(size, bold)
        self.draw.text((x, y), s, font=font, fill=fill)

    def measure(self, s: str, size: int, bold: bool = False) -> tuple[int, int]:
        font = load_font(size, bold)
        b = self.draw.textbbox((0, 0), s, font=font)
        return b[2] - b[0], b[3] - b[1]

    def fit(self, s: str, x: int, y: int, max_w: int, size: int, *, bold: bool = True, fill=brand.INK, min_size: int = 16) -> int:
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
            text = (text + "…") if text else "…"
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
