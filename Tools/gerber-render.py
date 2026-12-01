#!/usr/bin/env python3
"""把嘉立创导出的 Gerber 渲染成 PNG，用来"看一眼板子"。

只实现看懂一块板需要的那部分：圆/矩形/椭圆/多边形光圈、直线、闪光、
G36/G37 填充区、圆弧（采样成折线）。够用就行，不是通用 Gerber 实现。

    python Tools/gerber-render.py hw/PCB1 --out out/pcb1 --scale 12
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys

from PIL import Image, ImageDraw


LAYER_COLORS = {
    "GTL": (200, 60, 60),      # 顶层铜：红
    "GBL": (60, 90, 200),      # 底层铜：蓝
    "GTO": (245, 245, 245),    # 顶层丝印：白
    "GBO": (150, 150, 150),    # 底层丝印：灰
    "GTS": (120, 200, 120),    # 顶层阻焊
    "GBS": (120, 160, 120),
    "GKO": (255, 210, 0),      # 板框：黄
    "GDD": (90, 90, 90),       # 钻孔图
}


class Aperture:
    def __init__(self, shape: str, params: list[float]):
        self.shape = shape
        self.params = params

    @property
    def size(self) -> tuple[float, float]:
        if not self.params:
            return 0.0, 0.0
        if self.shape == "C":
            d = self.params[0]
            return d, d
        if self.shape in ("R", "O"):
            return self.params[0], self.params[1]
        if self.shape == "P":
            d = self.params[0]
            return d, d
        return 0.0, 0.0


def parse(path: str):
    """返回 (primitives, bbox)。primitive = ('line', x1,y1,x2,y2,w) / ('flash', x,y,ap) / ('poly', pts)。"""
    text = open(path, encoding="utf-8", errors="ignore").read()
    scale = re.search(r"%FSLAX(\d)(\d)Y\d\d\*%", text)
    decimals = int(scale.group(2)) if scale else 5
    unit_mm = "%MOMM*%" in text
    factor = (1.0 if unit_mm else 25.4) / (10 ** decimals)

    apertures: dict[int, Aperture] = {}
    primitives = []
    current: Aperture | None = None
    x = y = 0.0
    polygon: list[tuple[float, float]] = []
    in_region = False
    last_op = None
    pending_arc: dict | None = None

    tokens = re.split(r"\s*\*\s*", text)
    for token in tokens:
        token = token.strip()
        if token.startswith("%\n"):      # 嘉立创的 %...% 块之间夹了换行，剥掉
            token = token[2:]
        if not token:
            continue
        if token.startswith("%ADD"):
            match = re.match(r"%ADD(\d+)([A-Z]),?([\d.X]*)", token)
            if match:
                params = [float(v) for v in match.group(3).split("X") if v]
                apertures[int(match.group(1))] = Aperture(match.group(2), params)
            continue
        if token.startswith("%") or token.startswith("G04"):
            continue

        selector = re.fullmatch(r"(?:G54)?D(\d+)", token)
        if selector and int(selector.group(1)) >= 10:
            current = apertures.get(int(selector.group(1)))
            continue

        if "G36" in token:
            in_region, polygon = True, []
            continue
        if "G37" in token:
            in_region = False
            if len(polygon) >= 3:
                primitives.append(("poly", polygon))
            polygon = []
            continue

        match = re.match(r"(?:G0?([123]))?.*?X(-?\d+)?Y(-?\d+)?(?:I(-?\d+)?J(-?\d+)?)?D0?([123])$", token)
        if not match:
            continue
        code, xs, ys, ii, jj, op = match.groups()
        nx = int(xs) * factor if xs else x
        ny = int(ys) * factor if ys else y
        if in_region:
            if op in ("1", "2"):
                polygon.append((nx, ny))
            x, y = nx, ny
            continue
        if op == "2":
            x, y = nx, ny
        elif op == "1":
            if code in ("2", "3") and (ii or jj):
                cx, cy = x + int(ii or 0) * factor, y + int(jj or 0) * factor
                radius = math.hypot(x - cx, y - cy)
                a0 = math.atan2(y - cy, x - cx)
                a1 = math.atan2(ny - cy, nx - cx)
                if code == "3" and a1 < a0:
                    a1 += 2 * math.pi
                if code == "2" and a1 > a0:
                    a1 -= 2 * math.pi
                steps = max(4, int(abs(a1 - a0) / 0.15))
                previous = (x, y)
                for index in range(1, steps + 1):
                    angle = a0 + (a1 - a0) * index / steps
                    point = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))
                    primitives.append(("line", previous[0], previous[1], point[0], point[1],
                                       current.size[0] if current else 0.1))
                    previous = point
            else:
                width = current.size[0] if current else 0.1
                primitives.append(("line", x, y, nx, ny, width))
            x, y = nx, ny
        elif op == "3":
            primitives.append(("flash", nx, ny, current))
            x, y = nx, ny
        last_op = op

    xs_all, ys_all = [], []
    for primitive in primitives:
        if primitive[0] == "line":
            xs_all += [primitive[1], primitive[3]]
            ys_all += [primitive[2], primitive[4]]
        elif primitive[0] == "flash":
            xs_all.append(primitive[1])
            ys_all.append(primitive[2])
        else:
            xs_all += [p[0] for p in primitive[1]]
            ys_all += [p[1] for p in primitive[1]]
    bbox = (min(xs_all), min(ys_all), max(xs_all), max(ys_all)) if xs_all else (0, 0, 1, 1)
    return primitives, bbox


def draw_layer(draw: ImageDraw.ImageDraw, primitives, bbox, scale: float, color, dx: float, dy: float):
    def px(px_x: float, px_y: float):
        return ((px_x - bbox[0]) * scale + dx, (bbox[3] - px_y) * scale + dy)

    for primitive in primitives:
        if primitive[0] == "line":
            _, x1, y1, x2, y2, width = primitive
            draw.line([px(x1, y1), px(x2, y2)], fill=color, width=max(1, int(width * scale)))
        elif primitive[0] == "flash":
            _, fx, fy, aperture = primitive
            if not aperture:
                continue
            width, height = aperture.size
            cx, cy = px(fx, fy)
            half_w, half_h = width * scale / 2, height * scale / 2
            if aperture.shape in ("R",):
                draw.rectangle([cx - half_w, cy - half_h, cx + half_w, cy + half_h], fill=color)
            elif aperture.shape == "O":
                draw.ellipse([cx - half_w, cy - half_h, cx + half_w, cy + half_h], fill=color)
            else:
                draw.ellipse([cx - half_w, cy - half_h, cx + half_w, cy + half_h], fill=color)
        elif primitive[0] == "poly":
            draw.polygon([px(px_x, px_y) for px_x, px_y in primitive[1]], fill=color)


def render(board_dir: str, out_prefix: str, scale: float, layers: list[str],
           crop: tuple[float, float, float, float] | None = None) -> None:
    loaded = {}
    bbox = None
    for layer in layers:
        path = os.path.join(board_dir, f"Gerber_{name_of(layer)}.{layer}")
        if not os.path.exists(path):
            continue
        primitives, layer_bbox = parse(path)
        loaded[layer] = primitives
        bbox = layer_bbox if bbox is None else (
            min(bbox[0], layer_bbox[0]), min(bbox[1], layer_bbox[1]),
            max(bbox[2], layer_bbox[2]), max(bbox[3], layer_bbox[3]),
        )
    if not loaded:
        print(f"{board_dir}：没找到可渲染的层", file=sys.stderr)
        return

    if crop:
        bbox = crop
    margin = 1.0
    width = int((bbox[2] - bbox[0] + 2 * margin) * scale)
    height = int((bbox[3] - bbox[1] + 2 * margin) * scale)
    image = Image.new("RGB", (width, height), (16, 18, 22))
    draw = ImageDraw.Draw(image)
    for layer, primitives in loaded.items():
        draw_layer(draw, primitives, bbox, scale, LAYER_COLORS.get(layer, (200, 200, 200)),
                   margin * scale, margin * scale)
    os.makedirs(os.path.dirname(out_prefix) or ".", exist_ok=True)
    image.save(out_prefix + ".png")
    print(f"{out_prefix}.png  {width}x{height}  层: {', '.join(loaded)}")


def name_of(layer: str) -> str:
    return {
        "GTL": "TopLayer", "GBL": "BottomLayer", "GTO": "TopSilkscreenLayer",
        "GBO": "BottomSilkscreenLayer", "GTS": "TopSolderMaskLayer",
        "GBS": "BottomSolderMaskLayer", "GKO": "BoardOutlineLayer",
        "GDD": "DrillDrawingLayer",
    }[layer]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("board")
    parser.add_argument("--out", default="out/board")
    parser.add_argument("--scale", type=float, default=10.0)
    parser.add_argument("--layers", default="GKO,GTL,GTO")
    parser.add_argument("--crop", help="只渲染这一块：x0,y0,x1,y1（mm）")
    args = parser.parse_args()
    crop = None
    if args.crop:
        crop = tuple(float(v) for v in args.crop.split(","))
    render(args.board, args.out, args.scale, args.layers.split(","), crop)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
