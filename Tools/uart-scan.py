#!/usr/bin/env python3
"""串口波特率扫描：逐个波特率听一段，按"可打印 ASCII 比例"打分。

用法：
    python Tools/uart-scan.py COM7 2.5
    python Tools/uart-scan.py COM7 2.5 --rates 115200,921600,9600

为什么不是"打印看到的东西"：串口配错波特率时输出全是随机字节，
它们看着像乱码但偶尔会撞出可打印字符，所以判据用比例而不是"有没有字符"。
真串口的可打印比例通常 > 0.85；配错的在 0.30~0.55 之间乱跳。
"""

from __future__ import annotations

import argparse
import sys

import serial

DEFAULT_RATES = [
    9600, 19200, 38400, 57600, 74880, 115200, 230400,
    250000, 460800, 500000, 921600, 1000000, 2000000,
]


def score(data: bytes) -> tuple[float, str]:
    if not data:
        return 0.0, ""
    printable = sum(1 for byte in data if 32 <= byte < 127 or byte in (9, 10, 13))
    text = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in data[:160])
    return printable / len(data), text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("port")
    parser.add_argument("seconds", nargs="?", type=float, default=2.5)
    parser.add_argument("--rates", help="逗号分隔，覆盖默认列表")
    args = parser.parse_args()

    rates = [int(item) for item in args.rates.split(",")] if args.rates else DEFAULT_RATES
    best = (0.0, None, "")

    for rate in rates:
        try:
            with serial.Serial(args.port, rate, timeout=0.2) as port:
                port.reset_input_buffer()
                collected = bytearray()
                import time
                deadline = time.time() + args.seconds
                while time.time() < deadline:
                    chunk = port.read(256)
                    if chunk:
                        collected.extend(chunk)
        except Exception as error:                                  # 端口被别人占着、拔了……
            print(f"{rate:>8}  打不开：{error}")
            continue

        ratio, text = score(bytes(collected))
        flag = " <==" if ratio > 0.8 and len(collected) > 8 else ""
        print(f"{rate:>8}  {len(collected):>5} 字节  可打印 {ratio:.2f}{flag}")
        if text and ratio > 0.5:
            print(f"         {text}")
        if ratio > best[0]:
            best = (ratio, rate, text)

    print()
    if best[1] is None:
        print("所有波特率都没收到数据：检查 TX/RX 有没有接反、地线有没有接")
        return 1
    print(f"最像的一个：{best[1]}  可打印比例 {best[0]:.2f}")
    if best[0] < 0.8:
        print("比例不高，说明这个口大概率没有在打日志（或者线接错了）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
