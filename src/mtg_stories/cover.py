"""Generate crisp covers for MTG Stories EPUBs (2:3 portrait) and M4B audiobooks (1:1 square)."""

from __future__ import annotations

import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

AUDIOBOOK_COVER_SIZE = (1400, 1400)
EPUB_COVER_SIZE = (1600, 2400)

_SERIF_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSerif-Bold.ttf",
]

_SANS_REGULAR_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
]


def _load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    for name in ("DejaVuSerif-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _center_crop_resize(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Center-crop img to match target_w:target_h aspect ratio and resize cleanly."""
    src_w, src_h = img.size
    target_ratio = target_w / target_h
    src_ratio = src_w / src_h

    if src_ratio > target_ratio:
        new_w = max(1, int(round(src_h * target_ratio)))
        left = (src_w - new_w) // 2
        cropped = img.crop((left, 0, left + new_w, src_h))
    else:
        new_h = max(1, int(round(src_w / target_ratio)))
        top = (src_h - new_h) // 2
        cropped = img.crop((0, top, src_w, top + new_h))

    return cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)


def _fallback_background(width: int, height: int) -> Image.Image:
    """Deep midnight-indigo gradient canvas for books without story artwork."""
    img = Image.new("RGB", (width, height), (18, 22, 34))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(24 + 14 * (1 - abs(t - 0.45) * 2))
        g = int(28 + 18 * (1 - abs(t - 0.45) * 2))
        b = int(46 + 26 * (1 - abs(t - 0.45) * 2))
        draw.line([(0, y), (width, y)], fill=(max(10, r), max(12, g), max(22, b)))
    return img


def _apply_gradient_scrims(canvas: Image.Image) -> Image.Image:
    """Add smooth dark top & bottom gradient scrims so typography stays readable."""
    w, h = canvas.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    top_h = int(h * 0.24)
    for y in range(top_h):
        alpha = int(190 * (1.0 - y / top_h) ** 1.5)
        draw.line([(0, y), (w, y)], fill=(10, 12, 18, alpha))

    bot_start = int(h * 0.54)
    bot_h = h - bot_start
    for i in range(bot_h):
        y = bot_start + i
        alpha = int(238 * (i / bot_h) ** 1.35)
        draw.line([(0, y), (w, y)], fill=(10, 12, 18, alpha))

    return Image.alpha_composite(canvas.convert("RGBA"), overlay)


def _render_cover(
    *,
    source_image: Path | None,
    width: int,
    height: int,
    title: str,
    authors: list[str],
    series_name: str,
    series_index: int | None,
) -> Image.Image:
    if source_image is not None and source_image.exists():
        with Image.open(source_image) as raw:
            canvas = _center_crop_resize(raw.convert("RGB"), width, height)
    else:
        canvas = _fallback_background(width, height)

    canvas = _apply_gradient_scrims(canvas)
    draw = ImageDraw.Draw(canvas)

    header_font = _load_font(_SANS_REGULAR_CANDIDATES, size=int(width * 0.028))
    author_font = _load_font(_SANS_REGULAR_CANDIDATES, size=int(width * 0.030))

    header_text = series_name.upper()
    if series_index is not None:
        header_text = f"{header_text}  •  BOOK {series_index}"
    hb = draw.textbbox((0, 0), header_text, font=header_font)
    hw = hb[2] - hb[0]
    draw.text(
        ((width - hw) / 2, int(height * 0.045)),
        header_text,
        font=header_font,
        fill=(225, 220, 205, 235),
    )

    title_size = int(width * 0.072) if len(title) <= 22 else int(width * 0.058)
    title_font = _load_font(_SERIF_BOLD_CANDIDATES, size=title_size)
    wrap_chars = 18 if len(title) <= 22 else 24
    title_lines = textwrap.wrap(title, width=wrap_chars) or [title]

    if len(authors) > 3:
        author_text = f"{', '.join(authors[:3])} & more"
    else:
        author_text = ", ".join(authors)
    author_lines = textwrap.wrap(author_text, width=42) or [author_text]

    title_line_h = int(title_size * 1.18)
    author_line_h = int(width * 0.042)
    gap = int(width * 0.028)
    total_h = len(title_lines) * title_line_h + gap + len(author_lines) * author_line_h
    y = height - int(height * 0.065) - total_h

    for line in title_lines:
        tb = draw.textbbox((0, 0), line, font=title_font)
        tw = tb[2] - tb[0]
        draw.text(((width - tw) / 2 + 3, y + 3), line, font=title_font, fill=(0, 0, 0, 190))
        draw.text(((width - tw) / 2, y), line, font=title_font, fill=(250, 248, 242, 255))
        y += title_line_h

    y += gap
    for line in author_lines:
        ab = draw.textbbox((0, 0), line, font=author_font)
        aw = ab[2] - ab[0]
        draw.text(((width - aw) / 2 + 2, y + 2), line, font=author_font, fill=(0, 0, 0, 170))
        draw.text(((width - aw) / 2, y), line, font=author_font, fill=(215, 210, 198, 240))
        y += author_line_h

    pad = int(width * 0.024)
    draw.rectangle(
        [pad, pad, width - pad, height - pad],
        outline=(212, 180, 115, 115),
        width=2,
    )
    return canvas.convert("RGB")


def generate_audiobook_cover(
    *,
    source_image: Path | None,
    output_path: Path,
    title: str,
    authors: list[str],
    series_name: str = "Magic: The Gathering Story",
    series_index: int | None = None,
    size: tuple[int, int] = AUDIOBOOK_COVER_SIZE,
) -> Path:
    """Render a 1400x1400 square JPEG audiobook cover."""
    img = _render_cover(
        source_image=source_image,
        width=size[0],
        height=size[1],
        title=title,
        authors=authors,
        series_name=series_name,
        series_index=series_index,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="JPEG", quality=92, optimize=True)
    return output_path


def generate_epub_cover_bytes(
    *,
    source_image: Path | None,
    title: str,
    authors: list[str],
    series_name: str = "Magic: The Gathering Story",
    series_index: int | None = None,
    size: tuple[int, int] = EPUB_COVER_SIZE,
) -> bytes:
    """Render a 1600x2400 (2:3 portrait) JPEG ebook cover and return its raw bytes."""
    import io

    img = _render_cover(
        source_image=source_image,
        width=size[0],
        height=size[1],
        title=title,
        authors=authors,
        series_name=series_name,
        series_index=series_index,
    )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, optimize=True)
    return buf.getvalue()
