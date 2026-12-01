#!/usr/bin/env python3
"""给 ESP32 上的 I²C 调试台发命令，收输出。

用法：
    python Tools/i2c-cmd.py "p; r 30 8; w 30 00; r 30 8"

分号分隔多条，逐条发，每条之间等 0.8 秒；全部输出原样打印。
端口默认 COM3 / 115200，可用 --port --baud 覆盖。

为什么不用 shell 直接 echo：Windows 下串口要被独占打开，而且板子上电会复位，
太早发的字符会被吞掉。这里统一在开端口后等 2.2 秒再发第一条。
"""

from __future__ import annotations

import argparse
import sys
import time

import serial


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("commands", help='分号分隔的命令，例如 "p; r 10 8"')
    parser.add_argument("--port", default="COM3")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--settle", type=float, default=0.8, help="每条命令后的等待秒数")
    parser.add_argument("--raw", action="store_true", help="不解析，直接打印所有字节")
    args = parser.parse_args()

    try:
        port = serial.Serial(args.port, args.baud, timeout=0.2)
    except serial.SerialException as error:
        print(f"打不开 {args.port}: {error}", file=sys.stderr)
        return 2

    with port:
        time.sleep(2.2)               # 等板子启动完成，别把命令喂给 bootloader
        port.reset_input_buffer()
        collected: list[str] = []

        def drain(seconds: float) -> None:
            deadline = time.time() + seconds
            while time.time() < deadline:
                waiting = port.in_waiting
                if waiting:
                    chunk = port.read(waiting).decode("utf-8", "replace")
                    collected.append(chunk)
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
                else:
                    time.sleep(0.02)

        for command in [c.strip() for c in args.commands.split(";") if c.strip()]:
            print(f"\n>>> {command}")
            port.write((command + "\n").encode("ascii"))
            drain(args.settle)
        drain(0.4)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
