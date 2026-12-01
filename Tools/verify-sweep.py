#!/usr/bin/env python3
"""扫签名结果的裁决器：把串口抓到的候选响应逐个拿证书公钥验签。

用法：
    python Tools/verify-sweep.py out/sweep.log
    type COM3 抓到的日志 | python Tools/verify-sweep.py -

为什么用验签当判据：ECDSA 的输出格式（64 字节 R||S 或 DER）都可以现场试，
但只有真正用这把私钥签出来的东西才能被证书公钥验通。验不过的就不是签名。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.serialization import pkcs7

# 与固件里 sweepSign() 的 digest 必须完全一致
DIGEST = bytes([
    0x9F, 0x2C, 0x51, 0x7A, 0x86, 0x1B, 0xD4, 0x33,
    0xE0, 0x65, 0x0A, 0x97, 0x4C, 0xB8, 0x12, 0xFD,
    0x37, 0x8E, 0xC1, 0x5B, 0x6A, 0x03, 0x99, 0x24,
    0x7B, 0xD2, 0x48, 0x5E, 0xA6, 0x11, 0x8C, 0x70,
])

LINE = re.compile(r"^([AB]) ([0-9A-F]{2})\((\d+)\):\s*([0-9A-F]+)\s*$")


def load_public_key(certificate_path: Path) -> ec.EllipticCurvePublicKey:
    certificates = pkcs7.load_der_pkcs7_certificates(certificate_path.read_bytes())
    if not certificates:
        raise SystemExit(f"{certificate_path} 里没有证书")
    return certificates[0].public_key()


def candidates(payload: bytes):
    """同一条响应，按两种格式各试一次。"""
    if len(payload) >= 64:
        yield "raw-RS", payload[-64:]
    try:
        yield "der", utils.decode_dss_signature(payload)
    except Exception:
        return


def verify(public_key, candidate) -> bool:
    try:
        if isinstance(candidate, tuple):
            r, s = candidate
            public_key.verify(utils.encode_dss_signature(r, s), DIGEST,
                              ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        else:
            public_key.verify(utils.encode_dss_signature(
                int.from_bytes(candidate[:32], "big"),
                int.from_bytes(candidate[32:], "big"),
            ), DIGEST, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        return True
    except Exception:
        return False


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2

    source = sys.argv[1]
    text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8", errors="replace")

    public_key = load_public_key(Path("out/cert.p7b"))
    checked = 0
    hits = 0

    for line in text.splitlines():
        match = LINE.match(line.strip())
        if not match:
            continue
        framing, opcode, length, hex_payload = match.groups()
        payload = bytes.fromhex(hex_payload)
        if len(payload) < 32:
            continue
        for shape, candidate in candidates(payload):
            checked += 1
            if verify(public_key, candidate):
                hits += 1
                print(f"命中：装帧 {framing} 命令 0x{opcode} 长度 {length} 格式 {shape}")
                print(f"  响应 {hex_payload}")

    print(f"\n共检查 {checked} 条候选，命中 {hits} 条")
    if hits == 0:
        print("没有一条能被证书公钥验通——这一轮扫描里没有签名。")
    return 0 if hits else 1


if __name__ == "__main__":
    raise SystemExit(main())
