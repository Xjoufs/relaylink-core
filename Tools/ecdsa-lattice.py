#!/usr/bin/env python3
"""ECDSA 格攻击：假设芯片的 nonce k 有偏置（比 256 位短），从一堆签名里把私钥逼出来。

原理
----
签名满足  s·k = h + d·r (mod n)，等价于  k·s − d·r − h ≡ 0 (mod n)。
把 k 看成"小量"（假设 k < n / 2^l），就能构造一个格：

    L = { (x_0 … x_{m−1}, y, z) :  x_i ≡ t_i·y + u_i·z (mod n) }

其中 t_i = r_i/s_i, u_i = h_i/s_i。取 y = −d, z = −1，则 x_i = −k_i，全都"小"。
把这个向量四周的坐标缩放到同一个量级（前 m 列乘 2^l），LLL 约减之后它就会
从基里掉出来 —— 最后一维的比值就是私钥。

成败条件：m·l ≳ 256。样本越多、偏置越大越好约减。

判断结果：算出来的 d 立刻用 d·G 跟证书公钥比对。对不上就是没成，不存在误报。

用法
----
    python Tools/ecdsa-lattice.py --selftest                 # 合成数据自证
    python Tools/ecdsa-lattice.py --csv out/sigs.csv --bits 8
    python Tools/ecdsa-lattice.py --csv out/sigs.csv --sweep # 扫多个偏置假设
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import sys
import time

from sympy import Matrix
from sympy.core.numbers import Integer

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5

CERT_PUBLIC_KEY = bytes.fromhex(
    "04164267a09ccf3f1fa16d628985215b9a4f5bb56bfc7e987e8333451cd503ded2"
    "2e63b23098bdc1f40b72181eaea10f731f7fb25dc5dbf4ccf477cb67e94a2a63"
)


# ------------------------------------------------------------------ 曲线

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


def point_mul(scalar: int, point=(GX, GY)):
    result = None
    addend = point
    while scalar:
        if scalar & 1:
            result = point_add(result, addend)
        addend = point_add(addend, addend)
        scalar >>= 1
    return result


def matches_certificate(private_scalar: int) -> bool:
    point = point_mul(private_scalar)
    if point is None:
        return False
    x, y = point
    return (
        x == int.from_bytes(CERT_PUBLIC_KEY[1:33], "big")
        and y == int.from_bytes(CERT_PUBLIC_KEY[33:65], "big")
    )


# ------------------------------------------------------------------ 构造

def digest_for(index: int) -> bytes:
    """与固件 digestFor() 一致。"""
    x = (index * 2654435761 + 0x9E3779B9) & 0xFFFFFFFF
    out = bytearray(32)
    for j in range(32):
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= x >> 17
        x ^= (x << 5) & 0xFFFFFFFF
        x &= 0xFFFFFFFF
        out[j] = (x >> 24) & 0xFF
    return bytes(out)


def build_lattice(samples, bits: int) -> Matrix:
    m = len(samples)
    scale = 1 << bits
    rows = []
    for i in range(m):
        row = [0] * (m + 2)
        row[i] = scale * N
        rows.append(row)

    t_row = [0] * (m + 2)
    u_row = [0] * (m + 2)
    for i, (index, r, s) in enumerate(samples):
        h = int.from_bytes(digest_for(index), "big") % N
        inverse = pow(s, -1, N)
        t_row[i] = (r * inverse % N) * scale
        u_row[i] = (h * inverse % N) * scale
    t_row[m] = 1
    u_row[m + 1] = 1
    rows.append(t_row)
    rows.append(u_row)
    return Matrix(rows)


def candidates_from(reduced: Matrix):
    m = reduced.shape[0]
    for row in range(m):
        z = int(reduced[row, m - 1])
        y = int(reduced[row, m - 2])
        if z == 0:
            continue
        z_mod = z % N
        if z_mod == 0 or math.gcd(z_mod, N) != 1:
            continue
        candidate = (y % N) * pow(z_mod, -1, N) % N
        yield candidate
        yield (N - candidate) % N


def attack(samples, bits: int, verbose: bool = True, verifier=None):
    verify = verifier if verifier is not None else matches_certificate
    m = len(samples)
    if verbose:
        print(f"  构造格 {m + 2}×{m + 2}，偏置假设 {bits} 位", flush=True)
    lattice = build_lattice(samples, bits)
    started = time.time()
    reduced = lattice.lll()
    if verbose:
        print(f"  LLL 完成，{time.time() - started:.1f} s", flush=True)
    for candidate in candidates_from(reduced):
        if verify(candidate):
            return candidate
    return None


# ------------------------------------------------------------------ 数据

def load(path: str):
    out = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            out.append((int(row["index"]), int(row["r"], 16), int(row["s"], 16)))
    return out


def synthesize(count: int, bits: int, private_scalar: int):
    """造一批带偏置的签名用于自证：k 只有 256−bits 位。"""
    out = []
    for index in range(count):
        h = int.from_bytes(digest_for(index), "big") % N
        k = random.getrandbits(256 - bits) or 1
        point = point_mul(k)
        r = point[0] % N
        s = pow(k, -1, N) * (h + private_scalar * r) % N
        out.append((index, r, s))
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv")
    parser.add_argument("--bits", type=int, default=8)
    parser.add_argument("--samples", type=int, default=0, help="只用前 N 条")
    parser.add_argument("--sweep", action="store_true", help="扫 6..16 位偏置")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        random.seed(20261129)
        known = random.getrandbits(256) % N
        for bits in (8, 12):
            need = max(24, (256 + 96) // bits)
            samples = synthesize(need + 8, bits, known)
            print(f"自证：假设偏置 {bits} 位，用 {len(samples)} 条合成签名")
            found = attack(samples, bits, verifier=lambda value: value == known)
            ok = found is not None and found == known
            print(f"  结果 {'成功，私钥一致' if ok else '失败'}\n")
            if not ok:
                return 1
        return 0

    if not args.csv:
        parser.error("要么 --selftest，要么给 --csv")

    samples = load(args.csv)
    if args.samples:
        samples = samples[: args.samples]
    print(f"载入 {len(samples)} 条真实签名")

    if args.sweep:
        for bits in (6, 8, 10, 12, 16):
            need = max(24, (256 + 96) // bits)
            if need > len(samples):
                print(f"偏置 {bits} 位需要 {need} 条，样本不够，跳过")
                continue
            print(f"\n偏置假设 {bits} 位，取前 {need} 条")
            found = attack(samples[:need], bits)
            if found is not None:
                print(f"  *** 私钥已恢复 d={found:064x} ***")
                return 0
            print("  未命中")
        print("\n所有偏置假设都没命中。")
        return 1

    found = attack(samples, args.bits)
    if found is None:
        print("未命中")
        return 1
    print(f"*** 私钥已恢复 d={found:064x} ***")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
