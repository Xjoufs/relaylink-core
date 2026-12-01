#!/usr/bin/env python3
"""手机之前先在电脑上把 ESP32-S3 签名器验一遍。

它说的是跟 App 完全一样的线协议（"RL" | op | len | payload），所以这个脚本
能跑通，App 的 RelaySigningBackend 就一定能跑通——两边共用同一个编解码定义。

    python Tools/signer-client.py 192.168.1.23
    python Tools/signer-client.py 192.168.1.23 --out creds/
    python Tools/signer-client.py --selftest        # 不接硬件，验协议解析

做三件事：
  1. op=0x01 取证书，落盘 certificate.p7b
  2. 自己造一个 32 字节挑战，op=0x02 取回 64 字节签名
  3. 用证书里的公钥当场验签 —— 通过就说明"证书 + 私钥 + 线协议"三者全对
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import socket
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("bench", os.path.join(_HERE, "coprocessor-bench.py"))
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)

MAGIC = b"RL"
OP_CERTIFICATE = 0x01
OP_SIGN = 0x02
MAX_PAYLOAD = 4096


def recv_exactly(sock: socket.socket, count: int) -> bytes:
    buffer = bytearray()
    while len(buffer) < count:
        chunk = sock.recv(count - len(buffer))
        if not chunk:
            raise ConnectionError("对端提前关闭")
        buffer += chunk
    return bytes(buffer)


def exchange(sock: socket.socket, op: int, payload: bytes = b"") -> bytes:
    request = MAGIC + bytes([op]) + len(payload).to_bytes(2, "big") + payload
    sock.sendall(request)
    header = recv_exactly(sock, 3)
    status = header[0]
    length = int.from_bytes(header[1:], "big")
    body = recv_exactly(sock, length) if length else b""
    if status != 0:
        raise RuntimeError(f"设备返回 status={status}: {body.decode('utf-8', 'replace')}")
    return body


def run(host: str, port: int, out: str | None, challenge: str) -> int:
    with socket.create_connection((host, port), timeout=5) as sock:
        print(f"连上 {host}:{port}")
        certificate = exchange(sock, OP_CERTIFICATE)
        print(f"证书 {len(certificate)} 字节，首字节 0x{certificate[0]:02X}")

        point = bench.find_public_point(certificate)
        if not point:
            print("证书里没找到 EC 公钥点 —— 可能字段顺序不对，或者读回来的不是证书")
            return 1
        print(f"公钥 X = {point[1:33].hex()}")
        print(f"公钥 Y = {point[33:65].hex()}")

        digest = hashlib.sha256(challenge.encode()).digest()
        print(f"挑战 = {challenge!r}  →  sha256 = {digest.hex()}")
        signature = exchange(sock, OP_SIGN, digest)
        print(f"签名 = {signature.hex()}  ({len(signature)} 字节)")

        verified = bench.ecdsa_verify(point, digest, signature)
        print("验签：", "通过 —— 证书与私钥是一对，链路全通" if verified else "不通过")

        if out:
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, "certificate.p7b"), "wb") as handle:
                handle.write(certificate)
            report = {
                "host": host,
                "port": port,
                "certificate_bytes": len(certificate),
                "public_point": point.hex(),
                "challenge": challenge,
                "digest": digest.hex(),
                "signature": signature.hex(),
                "verified": verified,
            }
            with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2)
            print(f"已写入 {out}/certificate.p7b 与 {out}/report.json")

        return 0 if verified else 1


def selftest() -> int:
    """没有硬件时先验证编解码：起一个假服务器，跑同一套请求/应答。"""
    import threading

    def serve(listener: socket.socket) -> None:
        conn, _ = listener.accept()
        with conn:
            while True:
                try:
                    header = recv_exactly(conn, 5)
                except ConnectionError:
                    return
                assert header[:2] == MAGIC, "magic 不对"
                op = header[2]
                length = int.from_bytes(header[3:5], "big")
                payload = recv_exactly(conn, length) if length else b""
                if op == OP_CERTIFICATE:
                    body = bytes([0x30, 0x03, 0x02, 0x01, 0x00])
                else:
                    assert length == 32, "签名请求的载荷必须是 32 字节摘要"
                    body = payload
                conn.sendall(bytes([0]) + len(body).to_bytes(2, "big") + body)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    thread = threading.Thread(target=serve, args=(listener,), daemon=True)
    thread.start()

    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        assert exchange(sock, OP_CERTIFICATE) == b"\x30\x03\x02\x01\x00"
        digest = hashlib.sha256(b"x").digest()
        assert exchange(sock, OP_SIGN, digest) == digest
    listener.close()
    print("selftest 通过：请求编码 / 应答解析 / 载荷校验 都对")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("host", nargs="?")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--out")
    parser.add_argument("--challenge", default="relaylink")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    if not args.host:
        parser.print_help()
        return 2
    return run(args.host, args.port, args.out, args.challenge)


if __name__ == "__main__":
    raise SystemExit(main())
