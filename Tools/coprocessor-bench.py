#!/usr/bin/env python3
"""台架工具：从 PC 直接和中继板后面的 MFi 协处理器对话。

为什么先做这个再做 iOS：证书和签名这两步的正确性，跟手机一点关系都没有。
先在台架上把它们验穿，能省掉"真机上失败到底是芯片、中继、还是 App"这种三方混账。

线协议（与 Sources/RelayLink/SigningBackend.swift 一一对应）：

    请求  "RL" | op(1) | len(2, 大端) | payload
    应答  status(1) | len(2, 大端) | payload
    op = 0x01 取证书 / 0x02 对 32 字节摘要签名

用法：

    # 1) 中继板起来之后，先确认线通
    python Tools/coprocessor-bench.py --host 192.168.1.50 --port 5000 --cert --out cert.p7b

    # 2) 让芯片签一段固定摘要，然后用证书里的公钥本地验（不信任芯片的"成功"）
    python Tools/coprocessor-bench.py --host 192.168.1.50 --port 5000 --sign-file cert.p7b

    # 3) 手搓一个摘要
    python Tools/coprocessor-bench.py --host 192.168.1.50 --port 5000 \
        --sign 5a5a...（64 个 hex 字符） --verify cert.p7b

    # 4) 板子还没焊好，先验线格式
    python Tools/coprocessor-bench.py --mock --cert --sign $(python -c "print('5a'*32)") --verify mock-cert.der

`--verify` 用的是**纯 Python 的 P-256 验签**，不依赖 cryptography / openssl。
理由：验签这一步要是也用了同一个可疑的库，就等于自己给自己盖章。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import socket
import struct
import sys
import threading

MAGIC = b"RL"
OP_CERT = 0x01
OP_SIGN = 0x02
MAX_PAYLOAD = 4096

# ---------------------------------------------------------------- 线协议


def encode_request(op: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload {len(payload)} 超过上限")
    return MAGIC + bytes([op]) + struct.pack(">H", len(payload)) + payload


def read_exact(sock: socket.socket, count: int) -> bytes:
    chunks = []
    remaining = count
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError(f"对端关闭，还差 {remaining} 字节")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_response(sock: socket.socket) -> tuple[int, bytes]:
    header = read_exact(sock, 3)
    status = header[0]
    length = struct.unpack(">H", header[1:3])[0]
    if length > MAX_PAYLOAD:
        raise ValueError(f"应答声明 {length} 字节，超过上限")
    return status, read_exact(sock, length) if length else b""


def exchange(host: str, port: int, request: bytes, timeout: float = 5.0) -> tuple[int, bytes]:
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall(request)
        return read_response(sock)


# ---------------------------------------------------------------- 极简 DER


def der_children(data: bytes) -> list[bytes]:
    """把一段 DER 内容拆成若干完整 TLV。遇到不认识的形状就停，不猜。"""
    out = []
    index = 0
    while index < len(data):
        if index + 2 > len(data):
            break
        tag = data[index]
        length = data[index + 1]
        cursor = index + 2
        if length & 0x80:
            count = length & 0x7F
            if count == 0 or cursor + count > len(data):
                break
            length = int.from_bytes(data[cursor:cursor + count], "big")
            cursor += count
        if cursor + length > len(data):
            break
        out.append(data[index:cursor + length])
        index = cursor + length
    return out


def tlv_value(node: bytes) -> bytes:
    length = node[1]
    cursor = 2
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(node[cursor:cursor + count], "big")
        cursor += count
    return node[cursor:cursor + length]


def find_public_point(blob: bytes) -> bytes | None:
    """在一棵 DER 里捞 EC 公钥点（0x04‖X‖Y，65 字节）。

    不区分它是裸证书还是 PKCS#7 容器——两种都能捞到，形状对了就用。
    """
    def walk(node: bytes) -> bytes | None:
        if len(node) < 2:
            return None
        if node[0] == 0x03:                       # BIT STRING
            value = tlv_value(node)
            if len(value) == 66 and value[0] == 0x00 and value[1] == 0x04:
                return value[1:]
            return None
        if node[0] & 0x20:                        # 构造类型才往里走
            for child in der_children(tlv_value(node)):
                found = walk(child)
                if found:
                    return found
        return None
    return walk(blob)


# ---------------------------------------------------------------- P-256 验签

P = 2**256 - 2**224 + 2**192 + 2**96 - 1
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5


def _inverse(value: int, modulus: int) -> int:
    return pow(value, -1, modulus)


def _add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % P == 0:
        return None
    if p1 == p2:
        slope = (3 * x1 * x1 + A) * _inverse(2 * y1, P) % P
    else:
        slope = (y2 - y1) * _inverse((x2 - x1) % P, P) % P
    x3 = (slope * slope - x1 - x2) % P
    return x3, (slope * (x1 - x3) - y1) % P


def _multiply(scalar: int, point):
    result = None
    addend = point
    while scalar:
        if scalar & 1:
            result = _add(result, addend)
        addend = _add(addend, addend)
        scalar >>= 1
    return result


def ecdsa_verify(public_point: bytes, digest: bytes, signature: bytes) -> bool:
    if len(public_point) != 65 or public_point[0] != 0x04:
        raise ValueError("公钥点格式不是 0x04‖X‖Y")
    if len(signature) != 64:
        raise ValueError(f"签名 {len(signature)} 字节，协议要的是 64 字节 raw R‖S")
    qx = int.from_bytes(public_point[1:33], "big")
    qy = int.from_bytes(public_point[33:65], "big")
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    if not (1 <= r < N and 1 <= s < N):
        return False
    e = int.from_bytes(digest, "big")
    w = _inverse(s, N)
    point = _add(_multiply(e * w % N, (GX, GY)), _multiply(r * w % N, (qx, qy)))
    if point is None:
        return False
    return point[0] % N == r


# ---------------------------------------------------------------- 假板子（验线格式用）


def run_mock(host: str, port: int, certificate: bytes) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, port))
    server.listen(4)
    print(f"mock 中继板监听 {host}:{port}")
    while True:
        connection, _ = server.accept()
        with connection:
            try:
                header = read_exact(connection, 5)
                if header[:2] != MAGIC:
                    connection.sendall(bytes([0x7F]) + struct.pack(">H", 4) + b"bad!")
                    continue
                op = header[2]
                length = struct.unpack(">H", header[3:5])[0]
                payload = read_exact(connection, length) if length else b""
                if op == OP_CERT:
                    body = certificate
                elif op == OP_SIGN:
                    if len(payload) != 32:
                        connection.sendall(bytes([0x03]) + struct.pack(">H", 9) + b"bad digest"[:9])
                        continue
                    body = bytes(64)          # 假签名，只验线不通不验真
                else:
                    connection.sendall(bytes([0x02]) + struct.pack(">H", 7) + b"bad op ")
                    continue
                connection.sendall(bytes([0x00]) + struct.pack(">H", len(body)) + body)
            except Exception as error:      # 一个连接出错不该带走整块板子
                print(f"  连接异常：{error}", file=sys.stderr)


# ---------------------------------------------------------------- 主流程


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--cert", action="store_true", help="取证书")
    parser.add_argument("--sign", help="对 32 字节摘要签名，hex")
    parser.add_argument("--sign-file", help="对给定证书文件的 SHA-256 签名（冒烟用）")
    parser.add_argument("--verify", help="用该证书里的公钥本地验刚才的签名")
    parser.add_argument("--out", default="certificate.p7b")
    parser.add_argument("--mock", action="store_true", help="本地起一个假板子")
    parser.add_argument("--mock-cert", default="mock-cert.der")
    args = parser.parse_args()

    if args.mock:
        certificate = b"\x30\x0a" + secrets.token_bytes(10)   # 形状无关，只验线
        threading.Thread(target=run_mock, args=(args.host, args.port, certificate),
                         daemon=True).start()
        import time
        time.sleep(0.3)

    exit_code = 0

    if args.cert:
        status, payload = exchange(args.host, args.port, encode_request(OP_CERT))
        if status != 0:
            print(f"取证书失败 status=0x{status:02x} {payload!r}")
            return 1
        with open(args.out, "wb") as handle:
            handle.write(payload)
        print(f"证书 {len(payload)} 字节 -> {args.out}")
        point = find_public_point(payload)
        if point:
            print(f"  公钥点 X={point[1:33].hex()[:16]}… Y={point[33:].hex()[:16]}…")
        else:
            print("  警告：没从这段字节里认出 EC 公钥点，可能不是证书/容器")

    digest = None
    signature = None

    if args.sign:
        try:
            digest = bytes.fromhex(args.sign)
        except ValueError:
            print("--sign 需要 hex", file=sys.stderr)
            return 2
    elif args.sign_file:
        with open(args.sign_file, "rb") as handle:
            digest = hashlib.sha256(handle.read()).digest()
        print(f"摘要来自 {args.sign_file} 的 SHA-256：{digest.hex()}")

    if digest is not None:
        if len(digest) != 32:
            print(f"摘要必须 32 字节，收到 {len(digest)}", file=sys.stderr)
            return 2
        status, payload = exchange(args.host, args.port, encode_request(OP_SIGN, digest))
        if status != 0:
            print(f"签名失败 status=0x{status:02x} {payload.decode('utf-8', 'replace')}")
            return 1
        signature = payload
        print(f"签名 {len(signature)} 字节：{signature.hex()}")

    if args.verify and signature:
        with open(args.verify, "rb") as handle:
            blob = handle.read()
        point = find_public_point(blob)
        if not point:
            print("证书里没找到公钥点，无法本地验签")
            return 1
        ok = ecdsa_verify(point, digest, signature)
        print("本地验签：" + ("通过" if ok else "失败"))
        exit_code = 0 if ok else 1

    if args.mock:
        print(json.dumps({"mock": True, "note": "mock 板子的签名是 64 个零，验签必然失败——这只验线格式"}))

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
