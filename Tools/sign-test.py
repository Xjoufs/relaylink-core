#!/usr/bin/env python3
"""签名服务器客户端与验收脚本。

对 firmware/esp32s3-signserver 说话，线协议与 Sources/RelayLink/SigningBackend.swift 一致：
    请求 "RL" | op(1) | len(2 大端) | payload
    应答 status(1) | len(2 大端) | payload

用法：
    python Tools/sign-test.py --host 192.168.1.50 --port 8765
    python Tools/sign-test.py --host 192.168.1.50 --loop 50      # 测吞吐

判据是验签通过，不是"看起来像签名"：ECDSA 每次数值都不同，只有公钥能判断真假。
"""

import argparse
import os
import random
import socket
import struct
import sys
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.serialization import pkcs7

OP_CERTIFICATE = 0x01
OP_SIGN = 0x02
OP_HEALTH = 0x03

STATUS_OK = 0


def exchange(host, port, op, payload=b"", timeout=10.0):
    """发一笔请求，返回 (status, body)。"""
    request = b"RL" + bytes([op]) + struct.pack(">H", len(payload)) + payload
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall(request)
        header = recv_exactly(sock, 3)
        status = header[0]
        length = (header[1] << 8) | header[2]
        body = recv_exactly(sock, length) if length else b""
    return status, body


def recv_exactly(sock, count):
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise IOError("连接被对端关闭，还差 %d 字节" % remaining)
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def certificate_from(body):
    """从 PKCS#7 容器里取出叶证书。"""
    certificates = pkcs7.load_der_pkcs7_certificates(body)
    if not certificates:
        raise ValueError("容器里没有证书")
    return certificates[0]


def public_key_of(body):
    leaf = certificate_from(body)
    return leaf.public_key(), leaf


def verify(public_key, digest, signature):
    """签名是 64 字节 R||S，输入是 32 字节摘要，不再做哈希。"""
    if len(signature) != 64:
        return False
    der = utils.encode_dss_signature(
        int.from_bytes(signature[:32], "big"),
        int.from_bytes(signature[32:], "big"),
    )
    try:
        public_key.verify(der, digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        return True
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True, help="签名服务器的 IP")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--loop", type=int, default=0, help="连续签这么多次并统计吞吐")
    parser.add_argument("--save", default="", help="把证书存成 p7b")
    args = parser.parse_args()

    print("→ 健康检查")
    status, body = exchange(args.host, args.port, OP_HEALTH)
    if status != STATUS_OK or len(body) != 1:
        print("  失败：status=%d len=%d" % (status, len(body)))
        return 1
    self_test = body[0]
    print("  自检寄存器 0x40 = 0x%02X %s" % (self_test, "（证书+私钥都在）" if self_test & 0xC0 == 0xC0 else "（缺东西）"))

    print("→ 取证书")
    status, body = exchange(args.host, args.port, OP_CERTIFICATE)
    if status != STATUS_OK:
        print("  失败：status=%d" % status)
        return 1
    leaf = certificate_from(body)
    print("  收到 %d 字节" % len(body))
    print("  主体 %s" % leaf.subject.rfc4514_string())
    print("  签发 %s" % leaf.issuer.rfc4514_string())
    print("  有效期 %s → %s" % (leaf.not_valid_before_utc.date(), leaf.not_valid_after_utc.date()))
    public_key = leaf.public_key()

    if args.save:
        with open(args.save, "wb") as handle:
            handle.write(body)
        print("  已存 %s" % args.save)

    print("→ 签名并验签")
    digest = bytes(random.getrandbits(8) for _ in range(32))
    status, signature = exchange(args.host, args.port, OP_SIGN, digest)
    if status != STATUS_OK:
        print("  失败：status=%d" % status)
        return 1
    good = verify(public_key, digest, signature)
    print("  签名 %s" % signature.hex().upper())
    print("  验签 %s" % ("通过" if good else "不通过"))
    if not good:
        return 1

    if args.loop:
        print("→ 连续 %d 次" % args.loop)
        started = time.time()
        passed = 0
        for index in range(args.loop):
            digest = bytes(random.getrandbits(8) for _ in range(32))
            try:
                status, signature = exchange(args.host, args.port, OP_SIGN, digest)
            except Exception as error:
                print("  第 %d 次异常：%s" % (index + 1, error))
                continue
            if status == STATUS_OK and verify(public_key, digest, signature):
                passed += 1
        elapsed = time.time() - started
        print("  通过 %d/%d，用时 %.1f 秒，%.2f 次/秒" % (passed, args.loop, elapsed, passed / elapsed))

    print("完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
