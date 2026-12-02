#!/usr/bin/env python3
"""生成 App 图标（1024×1024 PNG）。TestFlight 上传强制要求有营销图标。

    python Tools/make-icon.py            # 写到 Sources/RelayLinkApp/Assets.xcassets/AppIcon.appiconset/
"""
from __future__ import annotations

import math
import pathlib
import sys

from PIL import Image, ImageDraw

SIZE = 1024
OUT = pathlib.Path(__file__).resolve().parent.parent / "Sources/RelayLinkApp/Assets.xcassets/AppIcon.appiconset"

BG_TOP = (13, 20, 34)
BG_BOTTOM = (24, 38, 62)
PIN = (245, 248, 252)
HALO = (86, 214, 255)
CHIP = (120, 138, 168)


def gradient(size: int) -> Image.Image:
    image = Image.new("RGB", (size, size))
    draw = ImageDraw.Draw(image)
    for y in range(size):
        t = y / (size - 1)
        color = tuple(int(BG_TOP[i] + (BG_BOTTOM[i] - BG_TOP[i]) * t) for i in range(3))
        draw.line([(0, y), (size, y)], fill=color)
    return image


def draw_pin(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float) -> None:
    """水滴形定位针：上半圆 + 两条切线收到底尖。"""
    tip_y = cy + r * 2.05
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=PIN)
    draw.polygon([(cx - r * 0.78, cy + r * 0.62), (cx + r * 0.78, cy + r * 0.62), (cx, tip_y)], fill=PIN)
    hole = r * 0.42
    draw.ellipse([cx - hole, cy - hole, cx + hole, cy + hole], fill=BG_BOTTOM)


def draw_arcs(draw: ImageDraw.ImageDraw, cx: float, cy: float, r0: float, width: int) -> None:
    """从定位针向外画的信号弧，三段，越外越淡。"""
    for index, radius in enumerate((r0, r0 * 1.45, r0 * 1.9)):
        alpha = 255 - index * 62
        color = tuple(int(HALO[i] * alpha / 255 + BG_BOTTOM[i] * (1 - alpha / 255)) for i in range(3))
        box = [cx - radius, cy - radius, cx + radius, cy + radius]
        draw.arc(box, start=-58, end=58, fill=color, width=width)
        draw.arc(box, start=122, end=238, fill=color, width=width)


def draw_chip(draw: ImageDraw.ImageDraw, cx: float, cy: float, half: float) -> None:
    """右下角一颗芯片轮廓：方块 + 两侧引脚。"""
    draw.rounded_rectangle([cx - half, cy - half, cx + half, cy + half], radius=half * 0.22,
                           outline=CHIP, width=int(half * 0.16))
    lead = half * 0.34
    for i in (-1, 1):
        y = cy + i * half * 0.45
        draw.line([(cx - half - lead, y), (cx - half, y)], fill=CHIP, width=int(half * 0.14))
        draw.line([(cx + half, y), (cx + half + lead, y)], fill=CHIP, width=int(half * 0.14))


def main() -> None:
    image = gradient(SIZE)
    # 左上角一点柔光，避免整块死黑
    glow = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(glow).ellipse([-SIZE * 0.25, -SIZE * 0.35, SIZE * 0.75, SIZE * 0.45], fill=48)
    image = Image.composite(Image.new("RGB", (SIZE, SIZE), (40, 70, 110)), image, glow.point(lambda v: v))

    draw = ImageDraw.Draw(image)
    draw_arcs(draw, SIZE * 0.5, SIZE * 0.46, SIZE * 0.30, int(SIZE * 0.028))
    draw_pin(draw, SIZE * 0.5, SIZE * 0.42, SIZE * 0.135)
    draw_chip(draw, SIZE * 0.74, SIZE * 0.73, SIZE * 0.075)

    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "icon-1024.png"
    image.save(path, "PNG")
    print(f"写出 {path} ({path.stat().st_size} 字节)")


if __name__ == "__main__":
    sys.exit(main())
