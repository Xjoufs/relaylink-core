#!/usr/bin/env python3
"""MFi 芯片签名采样与 nonce 分析。

第一步（筛 nonce 复用）：让芯片对一批不同摘要连续签名，看有没有两条签名共用
同一个 r。r = (k·G).x mod n，同一个 r 就意味着同一个 k —— 那私钥当场就能解出来，
连格攻击都不用。

用法：
    python Tools/ecdsa-probe.py --count 20                 # 小批量试水
    python Tools/ecdsa-probe.py --count 2000 --save out/sigs.csv
    python Tools/ecdsa-probe.py --analyze out/sigs.csv     # 只分析已有数据

判定逻辑：
    收集到 (index, r, s) 后自动检查 r 重复；
    一旦发现重复，立刻用
        k = (h1 - h2) / (s1 - s2) mod n
        d = (s1·k - h1) / r mod n
    算出私钥，并用 d·G 的 x 坐标与证书公钥比对，验证是不是真的解出来了。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import sys
import time

# ------------------------------------------------------------------ P-256

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5

# 证书里的叶公钥（out/cert.p7b），用于反算验证
CERT_PUBLIC_KEY = bytes.fromhex(
    "04164267a09ccf3f1fa16d628985215b9a4f5bb56bfc7e987e8333451cd503ded2"
    "2e63b23098bdc1f40b72181eaea10f731f7fb25dc5dbf4ccf477cb67e94a2a63"
)


def inv(value: int) -> int:
    return pow(value, -1, N)


def point_add(left, right):
    if left is None:
        return right
    if right is None:
        return left
    x1, y1 = left
    x2, y2 = right
    if x1 == x2 and (y1 + y2) % P == 0:
        return None
    if left == right:
        lam = (3 * x1 * x1 + A) % P * pow(2 * y1 % P, -1, P) % P
    else:
        lam = (y2 - y1) * pow((x2 - x1) % P, -1, P) % P
    x3 = (lam * lam - x1 - x2) % P
    return x3, (lam * (x1 - x3) - y1) % P


def point_mul(scalar: int, point):
    result = None
    addend = point
    while scalar:
        if scalar & 1:
            result = point_add(result, addend)
        addend = point_add(addend, addend)
        scalar >>= 1
    return result


def public_point(private_scalar: int):
    return point_mul(private_scalar, (GX, GY))


def verify(private_scalar: int) -> bool:
    point = public_point(private_scalar)
    if point is None:
        return False
    x, y = point
    return x == int.from_bytes(CERT_PUBLIC_KEY[1:33], "big") and y == int.from_bytes(
        CERT_PUBLIC_KEY[33:65], "big"
    )


# ------------------------------------------------------------------ 摘要

def digest_for(index: int) -> bytes:
    """与固件 digestFor() 逐位一致：xorshift64 变体作用在 32 位种子上的 32 轮。"""
    x = (index * 2654435761 + 0x9E3779B9) & 0xFFFFFFFF
    out = bytearray(32)
    for j in range(32):
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= x >> 17
        x ^= (x << 5) & 0xFFFFFFFF
        x &= 0xFFFFFFFF
        out[j] = (x >> 24) & 0xFF
    return bytes(out)


# ------------------------------------------------------------------ 采集

def collect(port: str, baud: int, count: int, quiet_every: int = 200) -> list[tuple[int, bytes, bytes]]:
    try:
        import serial
    except ImportError:
        sys.exit("缺 pyserial：python -m pip install pyserial -i https://pypi.tuna.tsinghua.edu.cn/simple")

    samples: list[tuple[int, bytes, bytes]] = []
    with serial.Serial(port, baud, timeout=0.5) as link:
        time.sleep(2.2)                      # 板子上电会复位，等它起来
        link.reset_input_buffer()
        link.write(f"g {count}\n".encode())
        link.flush()

        started = time.time()
        deadline = started + 60 + count * 0.35
        while time.time() < deadline:
            raw = link.readline()
            if not raw:
                continue
            text = raw.decode("ascii", "replace").strip()
            if not text:
                continue
            if text.startswith("GATHER") or text.startswith("===") or text.startswith("命令"):
                print(text)
                continue
            if text.startswith("DONE"):
                print(text)
                break
            if text.startswith("F "):
                print(f"  失败 {text}")
                continue
            if text.startswith("S "):
                parts = text.split()
                if len(parts) != 3:
                    continue
                payload = parts[2]
                if len(payload) != 128 or any(c not in "0123456789ABCDEFabcdef" for c in payload):
                    print(f"  坏行丢弃：{text[:40]}…")
                    continue
                index = int(parts[1])
                signature = bytes.fromhex(payload)
                samples.append((index, signature[:32], signature[32:]))
                if quiet_every and len(samples) % quiet_every == 0:
                    rate = len(samples) / max(time.time() - started, 1e-9)
                    print(f"  已采 {len(samples)} 条  {rate:.1f} 条/秒")
            else:
                print(text)
    return samples


# ------------------------------------------------------------------ 分析

def analyze(samples: list[tuple[int, bytes, bytes]]) -> int:
    print(f"\n样本 {len(samples)} 条")
    if not samples:
        return 2

    seen: dict[bytes, tuple[int, bytes]] = {}
    duplicates = []
    for index, r, s in samples:
        if r in seen:
            duplicates.append((seen[r], (index, s)))
        else:
            seen[r] = (index, s)

    print(f"不同 r 的数量 {len(seen)}")
    if not duplicates:
        print("没有发现 r 重复 —— nonce 复用这条路走不通。")
        print("下一步可以查 k 的位长偏置（格攻击），需要更大样本量。")
        return 0

    print(f"发现 {len(duplicates)} 组 r 重复，开始解私钥")
    for (index1, s1), (index2, s2) in duplicates:
        h1 = int.from_bytes(digest_for(index1), "big") % N
        h2 = int.from_bytes(digest_for(index2), "big") % N
        s1i = int.from_bytes(s1, "big")
        s2i = int.from_bytes(s2, "big")
        r1 = int.from_bytes(seen[[k for k, v in seen.items() if v[0] == index1][0]], "big")

        if (s1i - s2i) % N == 0:
            print(f"  #{index1}/#{index2}: s 相同，跳过")
            continue
        k = (h1 - h2) * inv((s1i - s2i) % N) % N
        d = (s1i * k - h1) * inv(r1) % N
        ok = verify(d)
        print(f"  #{index1}/#{index2}: k={k:064x} d={d:064x} 验证={'通过' if ok else '未通过'}")
        if ok:
            print("  *** 私钥已恢复 ***")
            return 0

    return 1


def save(samples: list[tuple[int, bytes, bytes]], path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["index", "digest", "r", "s"])
        for index, r, s in samples:
            writer.writerow([index, digest_for(index).hex(), r.hex(), s.hex()])
    print(f"已写入 {path}")


def load(path: str) -> list[tuple[int, bytes, bytes]]:
    out = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            out.append((int(row["index"]), bytes.fromhex(row["r"]), bytes.fromhex(row["s"])))
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default="COM3")
    parser.add_argument("--baud", type=int, default=460800)
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--save")
    parser.add_argument("--analyze", help="直接分析已有 CSV")
    args = parser.parse_args()

    if args.analyze:
        return analyze(load(args.analyze))

    samples = collect(args.port, args.baud, args.count)
    if args.save:
        save(samples, args.save)
    return analyze(samples)


if __name__ == "__main__":
    raise SystemExit(main())
