#!/usr/bin/env python3
"""给尾插（PCB1）下发坐标 / 读状态，走 BLE。

固件里的命令串（从 app.bin 里挖出来的）：
    PING / PONG
    STAT
    STOP
    DFU
    WLOC-DFUSET,<lat>,<lon>,<unix 秒>

固件默认坐标是广州 23.251889, 113.275827（串里能直接看到）。

用法：
    python Tools/wloc-ble.py --scan
    python Tools/wloc-ble.py --stat
    python Tools/wloc-ble.py --set 39.908722,116.397499        # 天安门
    python Tools/wloc-ble.py --set 39.908722,116.397499 --write-uuid <UUID>
    python Tools/wloc-ble.py --raw "PING"

不知道写哪个特征值的时候，先跑 --scan 和 --stat：它会把这个设备的所有
服务和特征值打出来，能写的那个通常有 write / write-without-response 属性。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

try:
    from bleak import BleakClient, BleakScanner
except ImportError:
    sys.exit("缺 bleak：python -m pip install bleak -i https://pypi.tuna.tsinghua.edu.cn/simple")


NAME_HINTS = ("WLOC", "S3", "Prototype", "Location")


async def scan(seconds: float = 8.0) -> list:
    print(f"扫描 {seconds:.0f} 秒…")
    found = await BleakScanner.discover(timeout=seconds)
    for device in found:
        name = device.name or ""
        mark = "  ←" if any(hint.lower() in name.lower() for hint in NAME_HINTS) else "   "
        print(f"{mark} {device.address}  {name or '(无名称)'}")
    return found


def pick(found: list, address: str | None, name: str | None):
    if address:
        return next((d for d in found if d.address.lower() == address.lower()), None)
    if name:
        return next((d for d in found if d.name and name.lower() in d.name.lower()), None)
    for hint in NAME_HINTS:
        for device in found:
            if device.name and hint.lower() in device.name.lower():
                return device
    return None


async def dump(client: BleakClient) -> list:
    writable = []
    for service in client.services:
        print(f"服务 {service.uuid}  {service.description}")
        for char in service.characteristics:
            props = ",".join(char.properties)
            print(f"   {char.uuid}  [{props}]  {char.description}")
            if "write" in props or "write-without-response" in props:
                writable.append(char.uuid)
    return writable


def message(text: str) -> bytes:
    # 固件是按文本解析的命令行，行尾给一个 \n 更保险
    return text.encode("ascii", "replace") + b"\n"


async def run(args) -> int:
    found = await scan(args.scan_time)
    device = pick(found, args.address, args.name)
    if device is None:
        print("没找到目标设备。用 --address 指定 MAC，或者先 --scan 看看它在不在。")
        return 2
    print(f"\n连接 {device.address}  {device.name}")

    received: list[str] = []

    def on_notify(_handle, data: bytearray) -> None:
        text = data.decode("utf-8", "replace").strip("\x00")
        received.append(text)
        print(f"  ← {text}")

    async with BleakClient(device.address) as client:
        writable = await dump(client)

        for service in client.services:
            for char in service.characteristics:
                if "notify" in char.properties or "indicate" in char.properties:
                    try:
                        await client.start_notify(char.uuid, on_notify)
                        print(f"订阅 {char.uuid}")
                    except Exception as error:
                        print(f"订阅 {char.uuid} 失败：{error}")

        target = args.write_uuid or (writable[0] if writable else None)
        if target is None:
            print("这个设备没有可写特征值，看看上面列出来的属性。")
            return 3
        print(f"写入用 {target}")

        payload = args.raw
        if args.set:
            lat, lon = args.set
            payload = f"WLOC-DFUSET,{lat:.8f},{lon:.8f},{int(time.time())}"
        if args.stat:
            payload = "STAT"
        if payload is None:
            print("没给命令：用 --set / --stat / --raw 之一")
            return 4

        print(f"→ {payload}")
        await client.write_gatt_char(target, message(payload), response=args.with_response)
        await asyncio.sleep(args.wait)

    if not received:
        print("没有收到任何通知（固件可能不回或通道不同）。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan", action="store_true", help="只扫描不连接")
    parser.add_argument("--scan-time", type=float, default=8.0)
    parser.add_argument("--address", help="设备地址")
    parser.add_argument("--name", help="按名字过滤，例如 WLOC")
    parser.add_argument("--write-uuid", help="手动指定写入的特征值")
    parser.add_argument("--with-response", action="store_true", help="用带应答的写")
    parser.add_argument("--wait", type=float, default=2.0, help="写完后等多久收通知")
    parser.add_argument("--set", nargs=2, type=float, metavar=("LAT", "LON"))
    parser.add_argument("--stat", action="store_true")
    parser.add_argument("--raw", help="直接发一条原始命令")
    args = parser.parse_args()

    if args.scan:
        asyncio.run(scan(args.scan_time))
        return 0
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
