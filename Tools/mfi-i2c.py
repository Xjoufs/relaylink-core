#!/usr/bin/env python3
"""跟 MFi 认证芯片讲话：取证书、签挑战，并当场用数学证明命令字猜对了。

不需要逻辑分析仪。四条后端，按你手上有什么选：

    --bus mock      不接硬件，自检用（假芯片，真签名）
    --bus ch341     CH341A 编程器（十几块，Windows 装 CH341DLL.DLL）—— 最便宜的硬件 I²C
    --bus ftdi      FT232H / FT2232H（pyftdi）
    --bus smbus     树莓派 / Linux 板子（smbus2）
    --bus serial    USB-TTL（CH340/CP2102）用 RTS/DTR 敲时序，慢但零成本

关键设计：不靠文档猜。四条候选时序逐个试，**用证书里的公钥验证自家签出的
签名**，验得通的就是对的那条。猜错时的典型表现是读回全 0xFF 或长度离谱，
两个都能被这段逻辑筛掉。

    python Tools/mfi-i2c.py --bus mock --selftest
    python Tools/mfi-i2c.py --bus ch341 --probe --addr 0x10 --out creds/
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("bench", os.path.join(_HERE, "coprocessor-bench.py"))
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)

GET_CERTIFICATE = 0x01
SIGN_DIGEST = 0x02
MAX_CERTIFICATE = 4096
CHUNK = 128


# ------------------------------------------------------------------ 后端


class Bus:
    """最小接口：write(addr, bytes) / read(addr, n) / write_read(addr, out, n)。"""

    name = "abstract"

    def write(self, addr: int, data: bytes) -> None:
        raise NotImplementedError

    def read(self, addr: int, count: int) -> bytes:
        raise NotImplementedError

    def write_read(self, addr: int, data: bytes, count: int) -> bytes:
        self.write(addr, data)
        return self.read(addr, count)

    def close(self) -> None:
        pass


class MockBus(Bus):
    """假芯片：实现"写命令→读长度→分段读"这套时序，私钥是真的。"""

    name = "mock"

    def __init__(self, certificate: bytes, scalar: bytes):
        self.certificate = certificate
        self.scalar = scalar
        self.pending: bytes = b""
        self.offset = 0
        self.last_command = None

    def write(self, addr: int, data: bytes) -> None:
        if not data:
            return
        command = data[0]
        self.last_command = command
        if command == GET_CERTIFICATE:
            self.pending = self.certificate
            self.offset = 0
        elif command == SIGN_DIGEST:
            digest = data[1:33]
            if len(digest) != 32:
                raise IOError("摘要长度不对")
            self.pending = bytes([SIGN_DIGEST]) + sign_with_scalar(self.scalar, digest)
            self.offset = 0

    def read(self, addr: int, count: int) -> bytes:
        if self.last_command == GET_CERTIFICATE and self.offset == 0 and count == 2:
            self.offset = 2
            return len(self.pending).to_bytes(2, "big")
        start, end = self.offset, self.offset + count
        if start == 2 and self.offset == 2:
            start, end = 0, count
            self.offset = 0
        chunk = self.pending[start:end]
        self.offset = end
        return chunk


class SmbusBus(Bus):
    name = "smbus"

    def __init__(self, speed: int = 100000):
        from smbus2 import SMBus, i2c_msg  # noqa: F401
        self._SMBus, _ = __import__("smbus2", fromlist=["SMBus", "i2c_msg"]), None
        self._i2c_msg = __import__("smbus2", fromlist=["i2c_msg"]).i2c_msg
        self.bus = self._SMBus(1)

    def write(self, addr: int, data: bytes) -> None:
        self.bus.i2c_rdwr(self._i2c_msg.write(addr, list(data)))

    def read(self, addr: int, count: int) -> bytes:
        message = self._i2c_msg.read(addr, count)
        self.bus.i2c_rdwr(message)
        return bytes(message)

    def close(self) -> None:
        self.bus.close()


class FtdiBus(Bus):
    name = "ftdi"

    def __init__(self, url: str = "ftdi://ftdi:232h/1", speed: int = 100000):
        from pyftdi.i2c import I2cController
        self.controller = I2cController()
        self.controller.configure(url, frequency=speed)
        self.speed = speed

    def write(self, addr: int, data: bytes) -> None:
        self.controller.get_port(addr).write(data)

    def read(self, addr: int, count: int) -> bytes:
        return bytes(self.controller.get_port(addr).read(count))

    def write_read(self, addr: int, data: bytes, count: int) -> bytes:
        port = self.controller.get_port(addr)
        return bytes(port.exchange(data, count))

    def close(self) -> None:
        self.controller.terminate()


class Ch341Bus(Bus):
    """CH341A：Windows 下 CH341DLL.DLL 提供 CH341StreamI2C，天然带重复起始。"""

    name = "ch341"

    def __init__(self, dll: str = "CH341DLL.DLL", mode: int = 0):
        import ctypes
        self.ctypes = ctypes
        self.dll = ctypes.WinDLL(dll)
        self.index = 0
        if not self.dll.CH341OpenDevice(self.index):
            raise IOError("CH341OpenDevice 失败：驱动没装或设备没插")
        self.dll.CH341SetStream(self.index, mode)  # 0 = 低速 ~20kHz，0x02 = 100kHz
        self.mode = mode

    def write_read(self, addr: int, data: bytes, count: int) -> bytes:
        c = self.ctypes
        write_buffer = (c.c_ubyte * len(data))(*data)
        read_buffer = (c.c_ubyte * max(count, 1))()
        ok = self.dll.CH341StreamI2C(self.index, len(data), write_buffer, count, read_buffer)
        if not ok:
            raise IOError("CH341StreamI2C 失败")
        return bytes(read_buffer[:count])

    def write(self, addr: int, data: bytes) -> None:
        self.write_read(addr, data, 0)

    def read(self, addr: int, count: int) -> bytes:
        return self.write_read(addr, b"", count)

    def close(self) -> None:
        self.dll.CH341CloseDevice(self.index)


class SerialBitBangBus(Bus):
    """USB-TTL 的 RTS/DTR 敲 I²C。慢（~5–20 kHz）、无重复起始、依赖上拉。

    线序：RTS = SCL，DTR = SDA。板上已有上拉时可用；没有上拉就得自己加。
    这是"手上只有一根 CH340 转串口线"时的兜底，不是首选。
    """

    name = "serial"

    def __init__(self, port: str, delay: float = 1e-4):
        import serial
        self.serial = serial.Serial(port, 115200, timeout=0)
        self.delay = delay
        self.serial.rts = True
        self.serial.dtr = True
        time.sleep(0.05)

    def _scl(self, high: bool) -> None:
        self.serial.rts = high
        time.sleep(self.delay)

    def _sda(self, high: bool) -> None:
        self.serial.dtr = high
        time.sleep(self.delay)

    def _start(self) -> None:
        self._sda(True)
        self._scl(True)
        self._sda(False)
        self._scl(False)

    def _stop(self) -> None:
        self._sda(False)
        self._scl(True)
        self._sda(True)

    def _write_bit(self, bit: bool) -> None:
        self._sda(bit)
        self._scl(True)
        self._scl(False)

    def _read_bit(self) -> bool:
        self.serial.dtr = True
        self._scl(True)
        value = self.serial.cts  # 借用 CTS 作输入；接线要另想办法，见 README
        self._scl(False)
        return value

    def _byte_out(self, value: int) -> bool:
        for index in range(8):
            self._write_bit(bool(value & (0x80 >> index)))
        self._write_bit(True)
        return not self._read_bit()

    def _byte_in(self, ack: bool) -> int:
        value = 0
        for _ in range(8):
            value = (value << 1) | (1 if self._read_bit() else 0)
        self._write_bit(not ack)
        return value

    def write(self, addr: int, data: bytes) -> None:
        self._start()
        self._byte_out(addr << 1)
        for byte in data:
            self._byte_out(byte)
        self._stop()

    def write_read(self, addr: int, data: bytes, count: int) -> bytes:
        self._start()
        self._byte_out(addr << 1)
        for byte in data[:-1]:
            self._byte_out(byte)
        if data:
            self._byte_out(data[-1])
        self._start()  # 重复起始
        self._byte_out((addr << 1) | 1)
        out = bytearray()
        for index in range(count):
            out.append(self._byte_in(ack=index != count - 1))
        self._stop()
        return bytes(out)

    def read(self, addr: int, count: int) -> bytes:
        return self.write_read(addr, b"", count)

    def close(self) -> None:
        self.serial.close()


# ------------------------------------------------------------------ 协议


def read_certificate(bus: Bus, addr: int, strategy: str) -> bytes | None:
    """按候选时序读证书。返回能解析出 EC 公钥点的字节，否则 None。"""
    try:
        if strategy == "length-first":
            bus.write(addr, bytes([GET_CERTIFICATE]))
            length = int.from_bytes(bus.read(addr, 2), "big")
            if not (16 <= length <= MAX_CERTIFICATE):
                return None
            body = bytearray()
            while len(body) < length:
                want = min(CHUNK, length - len(body))
                chunk = bus.read(addr, want)
                if not chunk:
                    break
                body += chunk
            return bytes(body)

        if strategy == "command-each-chunk":
            bus.write(addr, bytes([GET_CERTIFICATE]))
            length = int.from_bytes(bus.read(addr, 2), "big")
            if not (16 <= length <= MAX_CERTIFICATE):
                return None
            body = bytearray()
            while len(body) < length:
                bus.write(addr, bytes([GET_CERTIFICATE]))
                body += bus.read(addr, min(CHUNK, length - len(body)))
            return bytes(body)

        if strategy == "command-per-byte":
            body = bytearray()
            for _ in range(MAX_CERTIFICATE):
                bus.write(addr, bytes([GET_CERTIFICATE]))
                byte = bus.read(addr, 1)
                if not byte:
                    break
                body += byte
                if len(body) > 8 and body[0] == 0x30 and len(body) >= 2 + body[1]:
                    break
            return bytes(body)

        if strategy == "raw-read":
            blob = bus.write_read(addr, bytes([GET_CERTIFICATE]), MAX_CERTIFICATE)
            end = len(blob)
            while end > 0 and blob[end - 1] in (0x00, 0xFF):
                end -= 1
            return blob[:end]
    except Exception as error:  # 时序猜错时后端会抛，不算致命
        print(f"  [{strategy}] 异常：{error}")
        return None
    return None


STRATEGIES = ["length-first", "command-each-chunk", "command-per-byte", "raw-read"]


def probe_certificate(bus: Bus, addr: int) -> tuple[str, bytes, bytes] | None:
    """返回 (winning strategy, 证书, 公钥点)。"""
    for strategy in STRATEGIES:
        blob = read_certificate(bus, addr, strategy)
        if not blob:
            print(f"  {strategy:22s} 无数据")
            continue
        point = bench.find_public_point(blob)
        print(f"  {strategy:22s} {len(blob):5d} 字节  " + ("公钥点 ✓" if point else "公钥点 ✗"))
        if point:
            return strategy, blob, point
    return None


def sign_digest(bus: Bus, addr: int, digest: bytes) -> bytes | None:
    """32 字节摘要换 64 字节签名。取回后由调用方验签。"""
    bus.write(addr, bytes([SIGN_DIGEST]) + digest)
    body = bytearray()
    while len(body) < 66 and len(body) < MAX_CERTIFICATE:
        chunk = bus.read(addr, min(CHUNK, 66 - len(body)))
        if not chunk:
            break
        body += chunk
    if len(body) >= 65 and body[0] == SIGN_DIGEST:
        return bytes(body[1:65])
    if len(body) >= 64:
        return bytes(body[:64])
    return None


def sign_with_scalar(scalar: bytes, digest: bytes) -> bytes:
    import secrets
    d = int.from_bytes(scalar, "big")
    while True:
        k = secrets.randbelow(bench.N - 1) + 1
        point = bench._multiply(k, (bench.GX, bench.GY))
        r = point[0] % bench.N
        if r == 0:
            continue
        e = int.from_bytes(digest, "big")
        s = (pow(k, -1, bench.N) * (e + r * d)) % bench.N
        if s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")


# ------------------------------------------------------------------ 主流程


def run(args) -> int:
    if args.bus == "mock":
        return selftest()

    if args.bus == "smbus":
        bus = SmbusBus()
    elif args.bus == "ftdi":
        bus = FtdiBus(args.ftdi_url, args.speed)
    elif args.bus == "ch341":
        bus = Ch341Bus(args.ch341_dll, args.ch341_mode)
    elif args.bus == "serial":
        bus = SerialBitBangBus(args.serial_port)
    else:
        print(f"未知后端 {args.bus}", file=sys.stderr)
        return 2

    print(f"后端 {bus.name}，地址 0x{args.addr:02x}")
    try:
        result = probe_certificate(bus, args.addr)
        if not result:
            print("\n四条时序都没能读出一张能解析的证书。检查：接线（SCL/SDA 是否反）、"
                  "上拉、地址、以及芯片是否已上电复位。")
            return 1
        strategy, certificate, point = result
        print(f"\n命中时序：{strategy}，证书 {len(certificate)} 字节")
        print(f"公钥 X = {point[1:33].hex()}")
        print(f"公钥 Y = {point[33:65].hex()}")

        if args.out:
            os.makedirs(args.out, exist_ok=True)
            with open(os.path.join(args.out, "certificate.p7b"), "wb") as handle:
                handle.write(certificate)
            print(f"证书已存到 {args.out}/certificate.p7b")
        if args.cert_only:
            return 0

        import hashlib
        digest = hashlib.sha256(args.challenge.encode()).digest()
        print(f"\n挑战摘要 = sha256({args.challenge!r})")
        signature = sign_digest(bus, args.addr, digest)
        if not signature:
            print("签名没读回来。")
            return 1
        verified = bench.ecdsa_verify(point, digest, signature)
        print(f"签名 = {signature.hex()}")
        print(f"用证书公钥验签：{'通过 —— 这颗芯片的证书和私钥是一对' if verified else '不通过'}")

        report = {
            "bus": bus.name,
            "address": args.addr,
            "strategy": strategy,
            "certificate_bytes": len(certificate),
            "public_point": point.hex(),
            "challenge": args.challenge,
            "digest": digest.hex(),
            "signature": signature.hex(),
            "verified": verified,
        }
        if args.out:
            with open(os.path.join(args.out, "report.json"), "w", encoding="utf-8") as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2)
        return 0 if verified else 1
    finally:
        bus.close()


def selftest() -> int:
    """假芯片 + 真数学：证明这套时序与验签逻辑本身是对的。"""
    print("=== mock 自检 ===")
    scalar = (b"\x11" * 31 + b"\x01")
    point = bench._multiply(int.from_bytes(scalar, "big"), (bench.GX, bench.GY))
    point_bytes = b"\x04" + point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")

    certificate = (bytes([0x30, 0x59, 0x30, 0x13, 0x06, 0x07]) + bytes.fromhex("2A8648CE3D0201")
                   + bytes([0x06, 0x08]) + bytes.fromhex("2A8648CE3D030107")
                   + bytes([0x03, 0x42, 0x00]) + point_bytes)
    bus = MockBus(certificate, scalar)

    result = probe_certificate(bus, 0x10)
    if not result:
        print("自检失败：没探到证书")
        return 1
    strategy, blob, found_point = result
    assert blob == certificate, "读回的证书与写入的不一致"
    assert found_point == point_bytes, "公钥点不一致"

    import hashlib
    digest = hashlib.sha256(b"selftest").digest()
    signature = sign_digest(bus, 0x10, digest)
    assert signature and len(signature) == 64, "签名长度不对"
    assert bench.ecdsa_verify(found_point, digest, signature), "验签失败"
    print(f"\n命中时序：{strategy}")
    print("自检通过：取证书 → 签名 → 验签 全链路一致")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bus", default="mock",
                        choices=["mock", "smbus", "ftdi", "ch341", "serial"])
    parser.add_argument("--addr", type=lambda v: int(v, 0), default=0x10)
    parser.add_argument("--out")
    parser.add_argument("--cert-only", action="store_true")
    parser.add_argument("--challenge", default="relaylink")
    parser.add_argument("--speed", type=int, default=100000)
    parser.add_argument("--ftdi-url", default="ftdi://ftdi:232h/1")
    parser.add_argument("--ch341-dll", default="CH341DLL.DLL")
    parser.add_argument("--ch341-mode", type=lambda v: int(v, 0), default=0)
    parser.add_argument("--serial-port", default="COM3")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        args.bus = "mock"
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
