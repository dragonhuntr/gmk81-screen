"""240x135 graphic & animation renderers for the GMK81 TFT display.

Includes:
- Authentic 6-frame pixel-art animated Nyan Cat GIF (native 240x135, zero blur)
- Crisp status / agent-done notification cards & animated pulse GIFs using macOS system fonts
"""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .protocol import DISPLAY_HEIGHT, DISPLAY_WIDTH

FONT_SANS_CANDIDATES = (
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Avenir Next.ttc",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)

FONT_MONO_CANDIDATES = (
    "/System/Library/Fonts/SFNSMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Monaco.ttf",
    "/System/Library/Fonts/Courier.ttc",
)


def _load_font(candidates: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


# ---------------------------------------------------------------------------
# Authentic 6-frame Pixel-Art Animated Nyan Cat (native 240x135)
# ---------------------------------------------------------------------------

_SPACE_BG = (0, 51, 102)       # Classic Nyan Cat deep space blue #003366
_OUTLINE = (16, 16, 24)        # Crisp dark outline
_TART_CRUST = (255, 204, 153)  # Pop-Tart toasted biscuit #FFCC99
_TART_FROST = (255, 153, 255)  # Pink frosting #FF99FF
_TART_SPRINKLE = (255, 51, 153)# Hot pink sprinkles #FF3399
_CAT_GRAY = (153, 153, 153)    # Classic Nyan gray #999999
_CAT_CHEEK = (255, 153, 153)   # Rosy cheeks #FF9999
_WHITE = (255, 255, 255)

_RAINBOW = (
    (255, 0, 0),      # Red
    (255, 153, 0),    # Orange
    (255, 255, 0),    # Yellow
    (51, 255, 0),     # Green
    (0, 153, 255),    # Blue
    (102, 51, 255),   # Violet
)

# Virtual grid: 60x34 scaled 4x -> 240x136 cropped to 240x135
_GRID_W = 60
_GRID_H = 34
_SCALE = 4


def _draw_twinkle_star(px: list[list[tuple[int, int, int]]], cx: int, cy: int, phase: int) -> None:
    """Draw a classic 6-phase Nyan Cat twinkling pixel star on the 60x34 grid."""
    def put(x: int, y: int) -> None:
        if 0 <= x < _GRID_W and 0 <= y < _GRID_H:
            px[y][x] = _WHITE

    p = phase % 6
    if p == 0:
        put(cx, cy)
    elif p == 1:
        put(cx, cy - 1)
        put(cx, cy + 1)
        put(cx - 1, cy)
        put(cx + 1, cy)
    elif p == 2:
        for d in (1, 2):
            put(cx, cy - d)
            put(cx, cy + d)
            put(cx - d, cy)
            put(cx + d, cy)
    elif p == 3:
        put(cx, cy)
        put(cx, cy - 2)
        put(cx, cy + 2)
        put(cx - 2, cy)
        put(cx + 2, cy)
    elif p == 4:
        put(cx - 2, cy)
        put(cx + 2, cy)
        put(cx, cy - 2)
        put(cx, cy + 2)
        put(cx - 1, cy - 1)
        put(cx + 1, cy - 1)
        put(cx - 1, cy + 1)
        put(cx + 1, cy + 1)
    else:
        put(cx - 1, cy - 1)
        put(cx + 1, cy + 1)
        put(cx - 1, cy + 1)
        put(cx + 1, cy - 1)


def _render_nyan_frame(frame_idx: int) -> Image.Image:
    """Render one frame (0..5) of pixel-art Nyan Cat at 240x135."""
    px = [[_SPACE_BG for _ in range(_GRID_W)] for _ in range(_GRID_H)]

    def put(x: int, y: int, color: tuple[int, int, int]) -> None:
        if 0 <= x < _GRID_W and 0 <= y < _GRID_H:
            px[y][x] = color

    def rect(x0: int, y0: int, w: int, h: int, color: tuple[int, int, int]) -> None:
        for yy in range(y0, y0 + h):
            for xx in range(x0, x0 + w):
                put(xx, yy, color)

    # 1. Scrolling twinkling stars across deep space
    star_seeds = [
        (8, 5, 0),
        (26, 4, 2),
        (48, 5, 4),
        (16, 29, 3),
        (38, 30, 1),
        (54, 27, 5),
        (5, 21, 2),
        (55, 13, 0),
    ]
    for sx, sy, s_off in star_seeds:
        scrolled_x = (sx - frame_idx * 4) % _GRID_W
        _draw_twinkle_star(px, scrolled_x, sy, frame_idx + s_off)

    # Vertical bounce for body/head
    body_dy = 0 if frame_idx in (0, 1, 5) else 1
    head_dy = 0 if frame_idx in (0, 1, 2) else 1
    head_dx = 1 if frame_idx in (1, 2, 3) else 0

    # 2. Wavy 6-stripe rainbow trail behind Nyan Cat (x = 0..27)
    stripe_h = 2
    base_ry = 11
    for seg in range(5):
        x0 = seg * 6
        # Alternating up/down square-wave segments
        wave = 1 if ((seg + (frame_idx // 2)) % 2 == 0) else 0
        for s_idx, col in enumerate(_RAINBOW):
            rect(x0, base_ry + wave + s_idx * stripe_h, 6, stripe_h, col)

    # Cat body origin
    bx = 23
    by = 10 + body_dy

    # 3. Tail (animated wagging left of Pop-Tart)
    tail_shapes = [
        [(bx - 1, by + 8), (bx - 2, by + 7), (bx - 3, by + 6), (bx - 4, by + 6)],
        [(bx - 1, by + 8), (bx - 2, by + 8), (bx - 3, by + 7), (bx - 4, by + 7)],
        [(bx - 1, by + 9), (bx - 2, by + 9), (bx - 3, by + 9), (bx - 4, by + 8)],
        [(bx - 1, by + 9), (bx - 2, by + 10), (bx - 3, by + 10), (bx - 4, by + 10)],
        [(bx - 1, by + 9), (bx - 2, by + 9), (bx - 3, by + 9), (bx - 4, by + 9)],
        [(bx - 1, by + 8), (bx - 2, by + 8), (bx - 3, by + 7), (bx - 4, by + 6)],
    ]
    for tx, ty in tail_shapes[frame_idx % 6]:
        rect(tx - 1, ty - 1, 3, 3, _OUTLINE)
    for tx, ty in tail_shapes[frame_idx % 6]:
        put(tx, ty, _CAT_GRAY)
        put(tx, ty + 1, _CAT_GRAY)

    # 4. Four little trotting paws under the Pop-Tart
    paw_shift = [0, 1, 2, 1, 0, -1][frame_idx % 6]
    paw_xs = [bx + 1 + paw_shift, bx + 5 + paw_shift, bx + 12 + paw_shift, bx + 16 + paw_shift]
    for px_pos in paw_xs:
        rect(px_pos, by + 14, 3, 3, _OUTLINE)
        rect(px_pos + 1, by + 14, 1, 2, _CAT_GRAY)

    # 5. Pop-Tart body (19x15 virtual pixels with rounded corners)
    bw, bh = 19, 15
    # Outline
    rect(bx + 1, by, bw - 2, bh, _OUTLINE)
    rect(bx, by + 1, bw, bh - 2, _OUTLINE)
    # Crust
    rect(bx + 1, by + 1, bw - 2, bh - 2, _TART_CRUST)
    # Pink frosting
    rect(bx + 3, by + 2, bw - 6, bh - 4, _TART_FROST)
    rect(bx + 2, by + 3, bw - 4, bh - 6, _TART_FROST)
    # Sprinkles
    for spx, spy in (
        (bx + 4, by + 4),
        (bx + 8, by + 3),
        (bx + 12, by + 5),
        (bx + 6, by + 7),
        (bx + 10, by + 8),
        (bx + 4, by + 10),
        (bx + 8, by + 11),
        (bx + 13, by + 10),
    ):
        put(spx, spy, _TART_SPRINKLE)

    # 6. Cat head (overlapping right side of Pop-Tart cleanly)
    hx = bx + 13 + head_dx
    hy = by + 4 + head_dy

    # Ears (classic Nyan triangular ears)
    # Left ear
    rect(hx + 1, hy - 3, 2, 4, _OUTLINE)
    rect(hx + 2, hy - 2, 2, 3, _OUTLINE)
    rect(hx + 3, hy - 1, 2, 2, _OUTLINE)
    put(hx + 2, hy - 2, _CAT_GRAY)
    rect(hx + 2, hy - 1, 2, 2, _CAT_GRAY)
    # Right ear
    rect(hx + 10, hy - 3, 2, 4, _OUTLINE)
    rect(hx + 9, hy - 2, 2, 3, _OUTLINE)
    rect(hx + 8, hy - 1, 2, 2, _OUTLINE)
    put(hx + 10, hy - 2, _CAT_GRAY)
    rect(hx + 9, hy - 1, 2, 2, _CAT_GRAY)

    # Head shape (13x10 rounded)
    rect(hx + 1, hy, 11, 10, _OUTLINE)
    rect(hx, hy + 1, 13, 8, _OUTLINE)
    rect(hx + 1, hy + 1, 11, 8, _CAT_GRAY)
    # Connect ears smoothly
    rect(hx + 2, hy, 2, 1, _CAT_GRAY)
    rect(hx + 9, hy, 2, 1, _CAT_GRAY)

    # Eyes (2x2 black with 1x1 white glint top-left)
    for ex in (hx + 3, hx + 8):
        rect(ex, hy + 3, 2, 2, _OUTLINE)
        put(ex, hy + 3, _WHITE)

    # Nose
    put(hx + 6, hy + 5, _OUTLINE)

    # Rosy cheeks
    rect(hx + 1, hy + 5, 2, 2, _CAT_CHEEK)
    rect(hx + 10, hy + 5, 2, 2, _CAT_CHEEK)

    # Classic "w" mouth
    for mx, my in (
        (hx + 4, hy + 7),
        (hx + 5, hy + 7),
        (hx + 6, hy + 6),
        (hx + 7, hy + 7),
        (hx + 8, hy + 7),
    ):
        put(mx, my, _OUTLINE)

    # Build small image and nearest-neighbor upscale 4x -> crop to 240x135
    small = Image.new("RGB", (_GRID_W, _GRID_H))
    flat = [c for row in px for c in row]
    small.putdata(flat)
    big = small.resize((_GRID_W * _SCALE, _GRID_H * _SCALE), Image.Resampling.NEAREST)
    return big.crop((0, 0, DISPLAY_WIDTH, DISPLAY_HEIGHT))


def build_nyan_cat_gif(out_path: Path | str, frame_ms: int = 90) -> Path:
    """Generate a crisp 6-frame animated Nyan Cat GIF at 240x135."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    frames = [_render_nyan_frame(i) for i in range(6)]
    frames[0].save(
        out,
        save_all=True,
        append_images=frames[1:],
        duration=frame_ms,
        loop=0,
        optimize=False,
    )
    return out


# ---------------------------------------------------------------------------
# Crisp 240x135 Status Card & Animated Agent-Done Alert Renderer
# ---------------------------------------------------------------------------

ACCENTS = {
    "done": (16, 230, 140),      # Neon emerald
    "info": (64, 180, 255),      # Electric cyan
    "warn": (255, 190, 40),      # Amber
    "error": (255, 72, 96),      # Signal coral/red
    "purple": (180, 110, 255),   # Ultraviolet
}


def render_status_card(
    title: str,
    subtitle: str = "",
    badge: str = "AGENT DONE",
    status: str = "done",
    timestamp: str | None = None,
    pulse: float = 1.0,
) -> Image.Image:
    """Render a high-contrast 240x135 status card optimized for a 1.14" TFT."""
    accent = ACCENTS.get(status, ACCENTS["done"])
    dim_accent = tuple(max(12, int(c * (0.22 + 0.18 * pulse))) for c in accent)
    bright_accent = tuple(min(255, int(c * (0.65 + 0.35 * pulse))) for c in accent)

    bg = (10, 12, 18)
    card_bg = (18, 22, 32)
    img = Image.new("RGB", (DISPLAY_WIDTH, DISPLAY_HEIGHT), bg)
    draw = ImageDraw.Draw(img)

    # Outer glowing frame + left status rail
    draw.rounded_rectangle((4, 4, DISPLAY_WIDTH - 5, DISPLAY_HEIGHT - 5), radius=10, fill=card_bg, outline=bright_accent, width=2)
    draw.rounded_rectangle((10, 14, 16, DISPLAY_HEIGHT - 15), radius=3, fill=bright_accent)

    # Top badge pill
    font_badge = _load_font(FONT_MONO_CANDIDATES, 12)
    font_time = _load_font(FONT_MONO_CANDIDATES, 12)
    font_title = _load_font(FONT_SANS_CANDIDATES, 24)
    font_sub = _load_font(FONT_MONO_CANDIDATES, 14)

    badge_text = badge.upper()[:18]
    bx0, by0 = 26, 15
    bbox = draw.textbbox((0, 0), badge_text, font=font_badge)
    bw = (bbox[2] - bbox[0]) + 24
    draw.rounded_rectangle((bx0, by0, bx0 + bw, by0 + 22), radius=6, fill=dim_accent, outline=bright_accent, width=1)
    # Pulsing indicator dot inside pill
    dot_r = 4 if pulse > 0.5 else 3
    draw.ellipse((bx0 + 8 - dot_r, by0 + 11 - dot_r, bx0 + 8 + dot_r, by0 + 11 + dot_r), fill=bright_accent)
    draw.text((bx0 + 17, by0 + 4), badge_text, fill=(245, 250, 255), font=font_badge)

    # Top-right timestamp
    ts = timestamp if timestamp is not None else dt.datetime.now().strftime("%H:%M")
    if ts:
        tb = draw.textbbox((0, 0), ts, font=font_time)
        tw = tb[2] - tb[0]
        draw.text((DISPLAY_WIDTH - 16 - tw, by0 + 4), ts, fill=(135, 148, 170), font=font_time)

    # Main title (auto-shrink if long)
    title_clean = title.strip() or "READY"
    for sz in (26, 22, 19, 16):
        f = _load_font(FONT_SANS_CANDIDATES, sz)
        tb = draw.textbbox((0, 0), title_clean, font=f)
        if (tb[2] - tb[0]) <= (DISPLAY_WIDTH - 40):
            font_title = f
            break
    draw.text((26, 48), title_clean[:24], fill=(255, 255, 255), font=font_title)

    # Subtle divider line
    draw.line((26, 84, DISPLAY_WIDTH - 16, 84), fill=(36, 44, 62), width=1)

    # Subtitle (up to 2 compact lines)
    if subtitle:
        lines = _wrap_text(draw, subtitle, font_sub, max_w=DISPLAY_WIDTH - 42, max_lines=2)
        y = 92
        for line in lines:
            draw.text((26, y), line, fill=(176, 192, 214), font=font_sub)
            y += 18
    else:
        draw.text((26, 98), "Check terminal for output", fill=(140, 156, 180), font=font_sub)

    return img


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_w: int,
    max_lines: int = 2,
) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for i, w in enumerate(words):
        trial = f"{cur} {w}".strip()
        if draw.textbbox((0, 0), trial, font=font)[2] <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
                if len(lines) == max_lines - 1:
                    cur = " ".join(words[i:])
                    break
            cur = w
    if cur and len(lines) < max_lines:
        while len(cur) > 3 and draw.textbbox((0, 0), cur, font=font)[2] > max_w:
            cur = cur[:-2].rstrip() + "…"
        lines.append(cur)
    return lines


def build_agent_done_gif(
    out_path: Path | str,
    title: str = "Task Complete",
    subtitle: str = "Agent finished — ready for review",
    badge: str = "AGENT DONE",
    status: str = "done",
    num_frames: int = 6,
    frame_ms: int = 120,
) -> Path:
    """Generate a pulsing animated alert GIF for Slot 2 instant pings."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    frames: list[Image.Image] = []
    for i in range(num_frames):
        # Asymmetric cosine wave so every frame has a distinct brightness level
        angle = (i + 0.3) / num_frames * 2 * math.pi
        pulse = 0.5 + 0.5 * math.cos(angle)
        frames.append(
            render_status_card(
                title=title,
                subtitle=subtitle,
                badge=badge,
                status=status,
                timestamp="",
                pulse=pulse,
            )
        )
    frames[0].save(
        out,
        save_all=True,
        append_images=frames[1:],
        duration=frame_ms,
        loop=0,
        optimize=False,
    )
    return out
