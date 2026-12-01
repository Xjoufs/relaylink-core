#!/usr/bin/env python3
"""产测判定台：让 ESP32 测一块板子，这边验签并记账。

用法：
    python Tools/prodtest.py COM3
    python Tools/prodtest.py COM3 --expect 449F18C8036B707205D314B0055DFDE4
    python Tools/prodtest.py COM3 --count 8          # 连测 8 块，每块按回车

它做的事：
  1. 串口发 't'
  2. 收 CERT_HEX / SIG_HEX，解析出叶证书与签名
  3. 用证书里的公钥验签（预哈希 SHA-256，P-256）
  4. 打 PASS / FAIL，并追加一行到 out/prodtest.csv
     （时间、证书序列号、证书指纹、结果）

判定标准只有一条：芯片能用自己证书里的公钥验通自己算的签名。
验不过 = 板子有问题（芯片错、总线虚焊、证书没烧）。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("缺 pyserial：python -m pip install pyserial -i https://pypi.tuna.tsinghua.edu.cn/simple")

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    from cryptography.hazmat.primitives.serialization import pkcs7
except ImportError:
    sys.exit("缺 cryptography：python -m pip install cryptography -i https://pypi.tuna.tsinghua.edu.cn/simple")


CHALLENGE_LEN = 32


def leaf_certificate(der: bytes) -> x509.Certificate:
    """芯片给的是 PKCS#7 链，取叶证书（第一个）。"""
    try:
        chain = pkcs7.load_der_pkcs7_certificates(der)
    except Exception:
        # 少数情况直接给裸 DER 证书
        return x509.load_der_x509_certificate(der)
    if not chain:
        raise ValueError("证书链为空")
    return chain[0]


def verify(der_cert: bytes, signature: bytes, challenge: bytes) -> None:
    cert = leaf_certificate(der_cert)
    pub = cert.public_key()
    if not isinstance(pub, ec.EllipticCurvePublicKey):
        raise ValueError("叶证书不是 EC 公钥")
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    pub.verify(
        utils.encode_dss_signature(r, s),
        challenge,
        ec.ECDSA(utils.Prehashed(hashes.SHA256())),
    )


def serial_number(cert: x509.Certificate) -> str:
    """从 CN 里抠出 IPA_ 后的那串，作为板子的出厂序列号。"""
    for attr in cert.subject.get_attributes_for_oid(x509.oid.NameOID.COMMON_NAME):
        match = re.search(r"IPA_([0-9A-Fa-f]+)", str(attr.value))
        if match:
            return match.group(1).upper()
    return "UNKNOWN"


def collect(port, timeout: float = 25.0) -> dict:
    """发 't'，把一行行输出收齐，直到 RESULT。"""
    got: dict[str, str] = {}
    deadline = time.time() + timeout

    port.reset_input_buffer()
    time.sleep(0.2)
    port.write(b"t\n")
    port.flush()

    while time.time() < deadline:
        raw = port.readline()
        if not raw:
            continue
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        print("  " + line[:120] + ("…" if len(line) > 120 else ""))
        for tag in ("SELFTEST", "CHALLENGE_LEN", "STATUS", "RESP_LEN", "CERT_LEN"):
            if line.startswith(tag + " "):
                got[tag] = line.split(" ", 1)[1]
        if line.startswith("CERT_HEX "):
            got["CERT_HEX"] = line.split(" ", 1)[1]
        if line.startswith("SIG_HEX "):
            got["SIG_HEX"] = line.split(" ", 1)[1]
        if line.startswith("RESULT"):
            got["RESULT"] = line.split(" ", 1)[1] if " " in line else ""
            break
    return got


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("port", help="串口号，例如 COM3")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--count", type=int, default=1, help="连测几块")
    parser.add_argument("--expect", help="期望的证书序列号（IPA_ 后面那串），给了就比对")
    parser.add_argument("--csv", default=os.path.join("out", "prodtest.csv"))
    args = parser.parse_args()

    challenge = CHALLENGE
    os.makedirs(os.path.dirname(args.csv) or ".", exist_ok=True)
    fresh = not os.path.exists(args.csv)

    with serial.Serial(args.port, args.baud, timeout=1) as port, \
         open(args.csv, "a", newline="", encoding="utf-8") as sink:
        writer = csv.writer(sink)
        if fresh:
            writer.writerow(["time", "serial", "fingerprint", "result"])

        passed = 0
        for index in range(args.count):
            if index:
                input(f"\n换下一块，插好按回车…")
            print(f"\n== 第 {index + 1} 块 ==")

            got = collect(port)
            verdict = "FAIL"
            serial_no = "-"
            fingerprint = "-"

            if got.get("RESULT") != "MEASURED":
                print(f"  → 芯片没走完流程：{got.get('RESULT', '无响应')}")
            else:
                der = bytes.fromhex(got["CERT_HEX"])
                sig = bytes.fromhex(got["SIG_HEX"])
                fingerprint = hashlib.sha256(der).hexdigest()[:16]
                try:
                    cert = leaf_certificate(der)
                    serial_no = serial_number(cert)
                    verify(der, sig, challenge)
                    verdict = "PASS"
                except Exception as error:
                    print(f"  → 验签失败：{error}")

                if verdict == "PASS" and args.expect and serial_no != args.expect.upper():
                    print(f"  → 序列号不符：期望 {args.expect}，实际 {serial_no}")
                    verdict = "FAIL"

            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            writer.writerow([stamp, serial_no, fingerprint, verdict])
            sink.flush()

            print(f"  → {verdict}  序列号={serial_no}  证书指纹={fingerprint}")
            passed += verdict == "PASS"

    print(f"\n{passed}/{args.count} PASS，记录已写入 {args.csv}")
    return 0 if passed == args.count else 1


# 与固件里 CHALLENGE[] 逐字节相同："WLOC-PRODTEST-CHALLENGE-00000001"，正好 32 字节
CHALLENGE = b"WLOC-PRODTEST-CHALLENGE-00000001"
assert len(CHALLENGE) == CHALLENGE_LEN, len(CHALLENGE)

if __name__ == "__main__":
    raise SystemExit(main())
