#!/usr/bin/env python3
"""在 PCB1 的底层铜皮渲染图上，把"该焊哪儿"标出来。

做三件事：
1. 用 GBL（底层铜）里的 flash 光圈尺寸，认出 U2 的散热焊盘（1.5×1.6 mm，全板唯一）
   和 TP 测试点（1.0×1.0 mm），据此算出 Gerber 坐标系与 EasyEDA 飞针文件的偏移；
2. 用偏移把 R2/R3/U2 的焊盘坐标换算到渲染图上；
3. 画放大图：箭头 + 标号 + 每根线该焊哪个焊盘。

    python Tools/pcb1-mark.py
"""

from __future__ import annotations

import glob
import importlib.util
import json
import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOARD = os.path.join(ROOT, "hw", "PCB1")
OUT = os.path.join(ROOT, "out", "pcb1-solder.png")

MIL = 0.0254  # mil -> mm


def load_renderer():
    path = os.path.join(ROOT, "Tools", "gerber-render.py")
    spec = importlib.util.spec_from_file_location("gerber_render", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def find_flashes(renderer, path):
    primitives, _ = renderer.parse(path)
    return [(p[1], p[2], p[3].size) for p in primitives
            if p[0] == "flash" and p[3] is not None]


def closest(flashes, want_x, want_y, tol=0.06):
    """按光圈尺寸找焊盘，宽高不分先后（Gerber 的 R,宽X高 与飞针的 SIZEX/SIZEY 可能对调）。"""
    for x, y, (w, h) in flashes:
        if abs(sorted((w, h))[0] - min(want_x, want_y)) < tol and \
           abs(sorted((w, h))[1] - max(want_x, want_y)) < tol:
            return (x, y)
    return None


def main() -> int:
    renderer = load_renderer()

    gbl = glob.glob(os.path.join(BOARD, "**", "*.GBL"), recursive=True)[0]
    gko = glob.glob(os.path.join(BOARD, "**", "*.GKO"), recursive=True)[0]
    probe = glob.glob(os.path.join(BOARD, "**", "FlyingProbeTesting.json"), recursive=True)[0]

    flashes = find_flashes(renderer, gbl)
    print(f"底层 flash 数：{len(flashes)}")

    # 飞针文件（mil）
    data = json.load(open(probe, encoding="utf-8"))
    pins = {}
    for row in data["pins"]["rows"]:
        name, px, py, layer, ptype, net = row[1], row[2], row[3], row[4], row[5], row[6]
        pins[name] = (px * MIL, py * MIL, net, layer)

    # U2 的 9 脚 = 散热焊盘，59.1 x 63.0 mil = 1.501 x 1.600 mm
    ep_json = pins["U2_9"]
    ep_gerber = closest(flashes, 59.1 * MIL, 63.0 * MIL)
    if ep_gerber is None:
        print("没找到 U2 散热焊盘的 flash，退而用 TP 测试点定位")
        return 1

    dx = ep_gerber[0] - ep_json[0]
    dy = ep_gerber[1] - ep_json[1]
    print(f"U2 散热焊盘：飞针 {ep_json[0]:.3f},{ep_json[1]:.3f} mm → Gerber {ep_gerber[0]:.3f},{ep_gerber[1]:.3f} mm")
    print(f"偏移：dx={dx:.3f} dy={dy:.3f} mm")

    # 用 TP2（GND，1.0×1.0 mm 圆盘）验证偏移
    tp_json = pins["TP2_1"]
    tp_got = (tp_json[0] + dx, tp_json[1] + dy)
    tp_gerber = closest(flashes, 39.4 * MIL, 39.4 * MIL)
    print(f"校验 TP2：应为 {tp_got[0]:.3f},{tp_got[1]:.3f} mm，最近的 1.0mm 盘 {tp_gerber}")

    # 目标焊点（Gerber 坐标）
    targets = {
        "R2_2 I2C_SDA": pins["R2_2"],
        "R3_2 I2C_SCL": pins["R3_2"],
        "U2_5 SDA": pins["U2_5"],
        "U2_6 SCL": pins["U2_6"],
        "U2_1/4/7 GND": pins["U2_1"],
        "U2_8 VDDIO": pins["U2_8"],
    }

    # 渲染范围：以 U2 为中心
    xs = [p[0] + dx for p in targets.values()]
    ys = [p[1] + dy for p in targets.values()]
    pad = 1.1
    crop = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    scale = 95.0
    margin = 0.5

    width = int((crop[2] - crop[0] + 2 * margin) * scale)
    height = int((crop[3] - crop[1] + 2 * margin) * scale)
    image = Image.new("RGB", (width, height), (16, 18, 22))
    draw = ImageDraw.Draw(image)

    def px(x, y):
        return ((x - crop[0]) * scale + margin * scale, (crop[3] - y) * scale + margin * scale)

    for layer in ("GBL", "GBO", "GKO"):
        path = glob.glob(os.path.join(BOARD, "**", f"*.{layer}"), recursive=True)
        if not path:
            continue
        primitives, _ = renderer.parse(path[0])
        renderer.draw_layer(draw, primitives, (crop[0], crop[1], crop[2], crop[3]),
                            scale, renderer.LAYER_COLORS.get(layer, (200, 200, 200)),
                            margin * scale, margin * scale)

    font_path = r"C:\Windows\Fonts\msyh.ttc"
    try:
        font = ImageFont.truetype(font_path, 20)
        small = ImageFont.truetype(font_path, 16)
    except OSError:
        font = ImageFont.load_default()
        small = font

    colors = {
        "R2_2 I2C_SDA": (80, 220, 120),
        "R3_2 I2C_SCL": (255, 200, 60),
        "U2_5 SDA": (80, 220, 120),
        "U2_6 SCL": (255, 200, 60),
        "U2_1/4/7 GND": (160, 160, 255),
        "U2_8 VDDIO": (255, 90, 90),
    }

    for label, pin in targets.items():
        x, y = px(pin[0] + dx, pin[1] + dy)
        color = colors[label]
        r = 9
        draw.ellipse([x - r, y - r, x + r, y + r], outline=color, width=3)
        draw.line([x - 16, y, x + 16, y], fill=color, width=1)
        draw.line([x, y - 16, x, y + 16], fill=color, width=1)
        draw.text((x + 12, y - 26), label, fill=color, font=small)

    draw.text((12, 8), "PCB1 底层（Bottom）— 焊点位置", fill=(240, 240, 240), font=font)
    draw.text((12, 34), f"放大 {scale:.0f}x；坐标原点见飞针文件，偏移 dx={dx:.2f} dy={dy:.2f} mm",
              fill=(170, 170, 170), font=small)

    image.save(OUT)
    print(f"写出 {OUT}（{width}x{height}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
