#!/usr/bin/env python3
"""Render real `quotamorrow demo` output as dark terminal PNG screenshots.

Usage: python scripts/render_screenshots.py <demo-output.txt>
The input must be the verbatim output of:
    quotamorrow --now 2026-12-26T03:00:00+08:00 demo
Requires Pillow (only for regenerating docs images; not a runtime dependency).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "assets"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"

SCALE = 2  # render at 2x for sharp text
SIZE = 15
BG = (13, 17, 23)
BAR = (22, 27, 34)
FG = (201, 209, 217)
DIM = (125, 133, 144)
PROMPT = (126, 231, 135)
HEAD = (121, 192, 255)
CRIT = (255, 123, 114)
WARN = (227, 179, 65)
INFO = (121, 192, 255)
OK = (86, 211, 100)
TITLE = (139, 148, 158)


def color_for(line: str):
    s = line.strip()
    if line.startswith("$ "):
        return PROMPT, True
    if s.startswith("[critical]") or " overdue " in f" {s} " and not s.startswith("|"):
        return CRIT, False
    if s.startswith("[warning]") or s.endswith(" warn"):
        return WARN, False
    if s.startswith("[info]"):
        return INFO, False
    if s.startswith("(exit code"):
        return DIM, False
    if s.startswith("ID  ") or s.startswith("WHEN  "):
        return HEAD, True
    if s.startswith("--  ") or s.startswith("---"):
        return DIM, False
    if s.startswith("Budgets") or s.startswith("QuotaMorrow"):
        return HEAD, True
    if s.startswith("import #") or s.startswith("usage records"):
        return FG, False
    return FG, False


def render(lines: list[str], title: str, path: Path) -> None:
    font = ImageFont.truetype(FONT, SIZE * SCALE)
    bold = ImageFont.truetype(FONT_BOLD, SIZE * SCALE)
    cw = font.getlength("M")
    lh = int(SIZE * SCALE * 1.45)
    pad = 22 * SCALE
    bar_h = 36 * SCALE
    cols = max(len(l) for l in lines)
    width = int(cols * cw) + pad * 2
    height = bar_h + pad * 2 + lh * len(lines)
    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, bar_h], fill=BAR)
    r = 6 * SCALE
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        cx = pad + i * 20 * SCALE + r
        cy = bar_h // 2
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c)
    tf = ImageFont.truetype(FONT, 13 * SCALE)
    tw = tf.getlength(title)
    d.text(((width - tw) / 2, bar_h / 2), title, font=tf, fill=TITLE, anchor="lm")
    y = bar_h + pad
    for line in lines:
        color, is_bold = color_for(line)
        f = bold if is_bold else font
        if line.startswith("$ "):
            d.text((pad, y), "$", font=bold, fill=PROMPT)
            d.text((pad + cw * 2, y), line[2:], font=bold, fill=(230, 237, 243))
        else:
            d.text((pad, y), line, font=f, fill=color)
        y += lh
    img.save(path, optimize=True)
    print(path, img.size)


def main() -> int:
    text = Path(sys.argv[1]).read_text(encoding="utf-8")
    lines = [l.rstrip() for l in text.splitlines()]
    start_upcoming = lines.index("$ quotamorrow upcoming --days 30")
    start_check = lines.index("$ quotamorrow check --days 7")
    start_import = next(i for i, l in enumerate(lines) if l.startswith("$ quotamorrow usage import"))
    status = lines[:start_upcoming]
    while status and status[-1] == "":
        status.pop()
    checks = lines[start_check:lines.index("$ quotamorrow export --format markdown")]
    while checks and checks[-1] == "":
        checks.pop()
    imports = lines[start_import:]
    while imports and imports[-1] == "":
        imports.pop()
    OUT.mkdir(parents=True, exist_ok=True)
    render(status, "quotamorrow demo - status (dummy data)", OUT / "demo-status.png")
    render(checks + [""] + imports, "quotamorrow demo - check and import (dummy data)", OUT / "demo-check.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
