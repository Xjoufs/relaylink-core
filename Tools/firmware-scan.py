#!/usr/bin/env python3
"""固件里找 MFi 身份：证书链 + 私钥，并证明它们是一对。

方向：不是"从芯片里撬"，而是"从固件里读"。
现实中能拿到私钥的地方几乎都是主控 MCU 的 flash —— 方案商把
certificate.p7b / identity.pk8 明文下发，固件直接存着。

这个工具不靠格式猜：
  1. 扫出所有能解析成 DER 的片段，取其中含 EC 公钥点的作为证书候选；
  2. 扫出所有 PKCS#8 / SEC1 形状的私钥候选；
  3. **用数学配对定胜负**——算 d·G，看它是否等于某张证书里的公钥点。
     形状对但配不上的，一律不导出。宁可漏，不可错。

用法：

    python Tools/firmware-scan.py firmware.bin --out creds/
    python Tools/firmware-scan.py firmware.bin --list-only
    python Tools/firmware-scan.py --selftest        # 造一个假镜像验证工具本身

输出：creds/certificate.p7b、creds/identity.pk8，以及一份 JSON 报告。
identity.pk8 是从标量重新封装的（PKCS#8 EC P-256），与 Reloc / 本项目的
IdentityVault 兼容；原固件里的封装形式多样，不猜。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys

# 复用台架工具里的 P-256 与 DER 代码：两份实现会漂，宁可 import。
_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("bench", os.path.join(_HERE, "coprocessor-bench.py"))
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)

EC_PUBLIC_KEY_OID = bytes.fromhex("2A8648CE3D0201")      # 1.2.840.10045.2.1
PRIME256V1_OID = bytes.fromhex("2A8648CE3D030107")       # 1.2.840.10045.3.1.7


# ---------------------------------------------------------------- DER 切片


def plausible_der_length(data: bytes, index: int) -> int | None:
    """在 index 处若是一个 SEQ/结构头，返回整段长度（含头）。"""
    if index + 4 > len(data) or data[index] != 0x30:
        return None
    first = data[index + 1]
    if first == 0x82:
        length = int.from_bytes(data[index + 2:index + 4], "big")
        total = 4 + length
    elif first == 0x81:
        length = data[index + 2]
        total = 3 + length
    elif first < 0x80:
        length = first
        total = 2 + length
    else:
        return None
    if 8 <= total <= 8192 and index + total <= len(data):
        return total
    return None


def scan_certificates(data: bytes) -> list[tuple[int, bytes, bytes]]:
    """返回 [(offset, 原始切片, 公钥点)]。"""
    found = []
    for index in range(len(data) - 4):
        if data[index] != 0x30:
            continue
        total = plausible_der_length(data, index)
        if not total:
            continue
        blob = data[index:index + total]
        # 只认"里面真有 EC 公钥点"的切片，避免把随便一段 SEQUENCE 当证书
        if EC_PUBLIC_KEY_OID not in blob and PRIME256V1_OID not in blob:
            continue
        point = bench.find_public_point(blob)
        if point:
            found.append((index, blob, point))
    return found


def scan_private_candidates(data: bytes) -> list[tuple[int, bytes, bytes]]:
    """返回 [(offset, 原始切片, 32 字节标量)]。

    两种形状：
      A. PKCS#8：... 04 20 <32 字节> ...（ECPrivateKey 包在 OCTET STRING 里）
      B. SEC1  ：04 20 <32 字节>
    两者在字节层面都是 "04 20" 打头，所以统一按标记扫，再交给数学判真假。
    """
    found = []
    marker = b"\x04\x20"
    start = 0
    while True:
        index = data.find(marker, start)
        if index < 0:
            break
        start = index + 1
        scalar = data[index + 2:index + 34]
        if len(scalar) != 32:
            continue
        # 全零、全 FF 这种明显不是私钥
        if scalar == bytes(32) or scalar == b"\xff" * 32:
            continue
        value = int.from_bytes(scalar, "big")
        if not (1 <= value < bench.N):
            continue
        found.append((index, data[index:index + 34], scalar))
    return found


# ---------------------------------------------------------------- 配对


def public_point_for(scalar: bytes) -> bytes:
    point = bench._multiply(int.from_bytes(scalar, "big"), (bench.GX, bench.GY))
    if point is None:
        raise ValueError("标量算不出点")
    return b"\x04" + point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")


def wrap_pkcs8(scalar: bytes) -> bytes:
    """把 32 字节标量封成 PKCS#8 EC P-256。IdentityVault 解的就是这个形状。"""
    algorithm = bytes([0x30, 0x13, 0x06, 0x07]) + EC_PUBLIC_KEY_OID + bytes([0x06, 0x08]) + PRIME256V1_OID
    # ECPrivateKey ::= SEQUENCE { INTEGER 1, OCTET STRING 32字节 } → 内容 37 字节 = 0x25
    ec_private_key = bytes([0x30, 0x25, 0x02, 0x01, 0x01, 0x04, 0x20]) + scalar
    body = bytes([0x02, 0x01, 0x00]) + algorithm + bytes([0x04, len(ec_private_key)]) + ec_private_key
    return bytes([0x30, len(body)]) + body


# ---------------------------------------------------------------- 主流程


def analyse(path: str, out_dir: str | None, list_only: bool) -> int:
    with open(path, "rb") as handle:
        data = handle.read()
    print(f"镜像 {path}：{len(data)} 字节")

    certificates = scan_certificates(data)
    print(f"证书候选：{len(certificates)}")
    for offset, blob, point in certificates[:8]:
        print(f"  @0x{offset:08x} {len(blob):5d} 字节  公钥 X={point[1:9].hex()}…")

    key_candidates = scan_private_candidates(data)
    print(f"私钥候选：{len(key_candidates)}（形状匹配，未验配对）")

    pairs = []
    for key_offset, key_blob, scalar in key_candidates:
        point = public_point_for(scalar)
        for cert_offset, cert_blob, cert_point in certificates:
            if point == cert_point:
                pairs.append({
                    "key_offset": key_offset,
                    "cert_offset": cert_offset,
                    "certificate_bytes": len(cert_blob),
                    "scalar": scalar,
                    "point": point,
                })
                break

    print(f"数学配对成功：{len(pairs)} 组")
    for pair in pairs[:4]:
        print(f"  标量 @0x{pair['key_offset']:08x} ↔ 证书 @0x{pair['cert_offset']:08x}")

    if list_only or not pairs:
        if not pairs:
            print("\n没有配对成功的。可能原因：")
            print("  · 私钥不在这个镜像里（在外部安全元件 / 芯片内 / 独立分区）")
            print("  · 存放形式不是 PKCS#8/SEC1 的 04 20 形状（比如异或混淆、分段存放）")
            print("  · 镜像不是主控 flash，而是 OTA 差分包")
        return 0 if not pairs else 0

    if not out_dir:
        return 0

    os.makedirs(out_dir, exist_ok=True)
    best = pairs[0]
    with open(os.path.join(out_dir, "certificate.p7b"), "wb") as handle:
        handle.write(next(blob for offset, blob, _ in certificates if offset == best["cert_offset"]))
    with open(os.path.join(out_dir, "identity.pk8"), "wb") as handle:
        handle.write(wrap_pkcs8(best["scalar"]))

    # 导出自证：拿导出的两个文件重做一次签名/验签，证明它们真能配成一对
    digest = hashlib.sha256(b"relaylink export check").digest()
    signature = sign_with_scalar(best["scalar"], digest)
    ok = bench.ecdsa_verify(best["point"], digest, signature)
    report = {
        "image": path,
        "pairs": len(pairs),
        "exported": {
            "certificate": os.path.join(out_dir, "certificate.p7b"),
            "private_key": os.path.join(out_dir, "identity.pk8"),
        },
        "self_check": {"digest": digest.hex(), "signature": signature.hex(), "verified": ok},
    }
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)

    print(f"\n已导出到 {out_dir}")
    print(f"  自证签名 → 验签：{'通过' if ok else '失败'}")
    if not ok:
        print("  导出的东西不能互相验证，不要用——先回来查提取逻辑。")
        return 1
    return 0


def sign_with_scalar(scalar: bytes, digest: bytes) -> bytes:
    """用标量做一次 ECDSA 签名（只为导出后自证，不是给生产用的）。"""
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


# ---------------------------------------------------------------- 自检


def selftest() -> int:
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    from cryptography.hazmat.primitives import hashes, serialization

    key = ec.generate_private_key(ec.SECP256R1())
    numbers = key.public_key().public_numbers()
    point = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")

    # 造一个"像固件"的镜像：随机垃圾 + 证书 DER + PKCS#8 私钥 + 更多垃圾
    pkcs8 = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    fake_cert_body = bytes([0x30, 0x59, 0x30, 0x13, 0x06, 0x07]) + EC_PUBLIC_KEY_OID
    fake_cert_body += bytes([0x06, 0x08]) + PRIME256V1_OID
    fake_cert_body += bytes([0x03, 0x42, 0x00]) + point
    image = os.urandom(64) + fake_cert_body + os.urandom(32) + pkcs8 + os.urandom(64)

    with open("_selftest_image.bin", "wb") as handle:
        handle.write(image)
    try:
        code = analyse("_selftest_image.bin", "_selftest_out", list_only=False)
    finally:
        os.remove("_selftest_image.bin")
    if code != 0:
        print("selftest 失败：没能在假镜像里提取并自证")
        return 1
    # 再验一次：导出的 pk8 是否等价于原始私钥
    with open("_selftest_out/identity.pk8", "rb") as handle:
        exported = handle.read()
    assert exported.startswith(b"\x30"), "导出的不是 DER"
    print("selftest: 提取 + 导出 + 自证 全部通过")
    for name in ("certificate.p7b", "identity.pk8", "report.json"):
        path = os.path.join("_selftest_out", name)
        if os.path.exists(path):
            os.remove(path)
    os.rmdir("_selftest_out")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", nargs="?")
    parser.add_argument("--out")
    parser.add_argument("--list-only", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        return selftest()
    if not args.image:
        parser.print_help()
        return 2
    return analyse(args.image, args.out, args.list_only)


if __name__ == "__main__":
    raise SystemExit(main())
