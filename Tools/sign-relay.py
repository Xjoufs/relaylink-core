#!/usr/bin/env python3
"""签名中继：把手机发来的挑战，转给你那块带认证芯片的板子。

拓扑（形态 B，用户直接连你的服务器）：

    手机 App ──TLS:9443──▶ 中继（VPS） ◀──板子主动拨出:8766── ESP32-S3 + 认证芯片

板子在自己家里、在 NAT 后面，所以是**板子拨出**连服务器，不是服务器去连板子。
服务器只做三件事：守住那条长连接、把手机的请求串行化后转过去、把 64 字节答案原样送回。

为什么必须串行化：一颗芯片单次签名约 430 ms，而且 I²C 是一次一笔的总线，
两笔叠上去芯片会直接吐 0xC0 或者干脆不应答。所以这里用一把锁 + 一个有界队列，
超出的请求立刻回"忙"，让 App 自己退避重试——排队排到 30 秒对用户毫无意义。

只依赖标准库，VPS 上不需要装任何东西。

    # 服务器上（板子拨进来）
    python3 sign-relay.py --board-port 8766 --app-port 9443 --tls-cert fullchain.pem --tls-key privkey.pem

    # 本机台架（中继主动去连板子，不经过公网）
    python3 sign-relay.py --board-host 192.168.4.1 --board-port 8765 --app-port 8765

    # 没有板子时用假板子跑通管道
    python3 sign-relay.py --mock-board
"""

from __future__ import annotations

import argparse
import asyncio
import ssl
import sys
import time

MAGIC = b"RL"
REQUEST_HEADER = 5
RESPONSE_HEADER = 3
MAX_PAYLOAD = 4096
OP_CERT = 0x01
OP_SIGN = 0x02
OP_HEALTH = 0x03

STATUS_OK = 0x00
STATUS_BUSY = 0xFE
STATUS_UPSTREAM = 0xFF


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


async def read_exactly(reader: asyncio.StreamReader, count: int) -> bytes:
    return await reader.readexactly(count)


async def read_request(reader: asyncio.StreamReader) -> bytes | None:
    """读一条完整请求（原样返回，含头）。对端关连接时返回 None。"""
    try:
        header = await read_exactly(reader, REQUEST_HEADER)
    except (asyncio.IncompleteReadError, ConnectionResetError):
        return None
    if header[:2] != MAGIC:
        return None
    length = (header[3] << 8) | header[4]
    if length > MAX_PAYLOAD:
        return None
    body = b""
    if length:
        try:
            body = await read_exactly(reader, length)
        except (asyncio.IncompleteReadError, ConnectionResetError):
            return None
    return header + body


def encode_response(status: int, payload: bytes = b"") -> bytes:
    return bytes([status, (len(payload) >> 8) & 0xFF, len(payload) & 0xFF]) + payload


class BoardLink:
    """一条到板子的连接，加一把锁保证同一时刻只有一笔在飞。"""

    def __init__(self, timeout: float = 6.0) -> None:
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self._timeout = timeout
        self._waiting = 0
        self.served = 0
        self.failed = 0

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def attach(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer
        peer = writer.get_extra_info("peername")
        log(f"板子已接入 {peer}")

    async def detach(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
        self._reader = self._writer = None

    async def drain(self) -> None:
        """板子断开时把等待中的请求全部放掉，别让手机那头干挂着。"""
        if self._writer is not None:
            await self._writer.drain()

    async def call(self, request: bytes) -> bytes:
        if not self.connected:
            return encode_response(STATUS_UPSTREAM, b"board offline")
        self._waiting += 1
        try:
            async with self._lock:
                assert self._reader is not None and self._writer is not None
                started = time.monotonic()
                self._writer.write(request)
                await self._writer.drain()
                try:
                    header = await asyncio.wait_for(read_exactly(self._reader, RESPONSE_HEADER), self._timeout)
                except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionResetError) as exc:
                    self.failed += 1
                    await self.detach()
                    log(f"板子应答失败：{type(exc).__name__}")
                    return encode_response(STATUS_UPSTREAM, b"board timeout")
                length = (header[1] << 8) | header[2]
                body = b""
                if length:
                    try:
                        body = await asyncio.wait_for(read_exactly(self._reader, length), self._timeout)
                    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionResetError):
                        self.failed += 1
                        await self.detach()
                        return encode_response(STATUS_UPSTREAM, b"board timeout")
                self.served += 1
                log(f"转发出入 {time.monotonic() - started:.2f}s op={request[2]:#04x} 排队={self._waiting - 1}")
                return header + body
        finally:
            self._waiting -= 1


class Relay:
    def __init__(self, board: BoardLink, queue_size: int, board_timeout: float) -> None:
        self.board = board
        self.slots = asyncio.Semaphore(queue_size)
        self.board_timeout = board_timeout
        self.rejected = 0

    async def handle_app(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        try:
            request = await asyncio.wait_for(read_request(reader), 10)
            if request is None:
                return
            if self.slots.locked():
                # 队满：立刻回忙，让 App 退避。硬排下去只会让用户以为卡死。
                self.rejected += 1
                writer.write(encode_response(STATUS_BUSY, b"busy"))
                await writer.drain()
                log(f"拒绝 {peer}：队列已满")
                return
            async with self.slots:
                response = await self.board.call(request)
            writer.write(response)
            await writer.drain()
        except (asyncio.TimeoutError, ConnectionResetError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def handle_board(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await self.board.attach(reader, writer)
        # 板子这条连接上不会有请求进来（它是被问的一方），守住就行。
        while True:
            try:
                chunk = await reader.read(256)
            except ConnectionResetError:
                chunk = b""
            if not chunk:
                break
        await self.board.detach()
        log("板子连接断开")


async def serve_board_listen(relay: Relay, host: str, port: int) -> None:
    server = await asyncio.start_server(relay.handle_board, host, port)
    log(f"等待板子拨入 {host}:{port}")
    async with server:
        await server.serve_forever()


async def serve_board_dial(relay: Relay, host: str, port: int) -> None:
    """台架模式：中继反过来连板子，断了自己重连。"""
    while True:
        try:
            reader, writer = await asyncio.open_connection(host, port)
            await relay.board.attach(reader, writer)
            while relay.board.connected:
                await asyncio.sleep(1)
        except (ConnectionRefusedError, OSError) as exc:
            log(f"连不上板子 {host}:{port}（{exc.__class__.__name__}），3 秒后重试")
        await asyncio.sleep(3)


async def serve_app(relay: Relay, host: str, port: int, tls: ssl.SSLContext | None) -> None:
    server = await asyncio.start_server(relay.handle_app, host, port, ssl=tls)
    log(f"对外服务 {host}:{port}{'（TLS）' if tls else '（明文，仅台架）'}")
    async with server:
        await server.serve_forever()


def _mock_identity():
    """假板子自己造一套密钥和证书，这样整条管道连验签都能一起验。

    真板子的证书是苹果签的、私钥在芯片里；这里只是为了让台架能跑通
    「取证书 → 签名 → 用证书公钥验签」的闭环，与真芯片无关。
    """
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import pkcs7
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "WLOC Mock Signer")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    blob = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(b"wl")
        .add_signer(certificate, key, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary])
    )
    return key, blob


async def mock_board(port: int) -> None:
    """假板子：不碰芯片，用自己的一套密钥回真签名，用来验证中继管道。"""

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    try:
        key, certificate_blob = _mock_identity()
    except Exception as error:                     # cryptography 没装时就退回假字节
        log(f"假板子：造不出密钥（{error}），证书与签名都不真")
        key, certificate_blob = None, bytes.fromhex("3082025C" + "00" * 604)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            request = await read_request(reader)
            if request is None:
                break
            op = request[2]
            await asyncio.sleep(0.43)          # 模拟一次签名的耗时
            if op == OP_HEALTH:
                # 真板子的 0x03 回一个字节：自检寄存器的值（0xC0 = 证书与私钥都在）
                writer.write(encode_response(STATUS_OK, b"\xC0"))
            elif op == OP_CERT:
                writer.write(encode_response(STATUS_OK, certificate_blob))
            elif op == OP_SIGN:
                digest = request[REQUEST_HEADER:]
                if key is None or len(digest) != 32:
                    writer.write(encode_response(0x01, b"bad digest"))
                else:
                    der = key.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
                    r, s = utils.decode_dss_signature(der)
                    writer.write(encode_response(STATUS_OK, r.to_bytes(32, "big") + s.to_bytes(32, "big")))
            else:
                writer.write(encode_response(0x01, b"unknown op"))
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", port)
    log(f"假板子监听 127.0.0.1:{port}")
    async with server:
        await server.serve_forever()


async def main_async(args: argparse.Namespace) -> None:
    if args.mock_board:
        await mock_board(args.board_port)
        return

    tls = None
    if args.tls_cert and args.tls_key:
        tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        tls.load_cert_chain(args.tls_cert, args.tls_key)
    elif args.tls_cert or args.tls_key:
        log("证书和私钥要成对给，只给了一个，按明文起")
        sys.exit(2)

    board = BoardLink(timeout=args.board_timeout)
    relay = Relay(board, queue_size=args.queue, board_timeout=args.board_timeout)

    tasks = [asyncio.create_task(serve_app(relay, args.app_host, args.app_port, tls))]
    if args.board_host:
        tasks.append(asyncio.create_task(serve_board_dial(relay, args.board_host, args.board_port)))
    else:
        tasks.append(asyncio.create_task(serve_board_listen(relay, args.board_host_listen, args.board_port)))

    async def stats() -> None:
        while True:
            await asyncio.sleep(60)
            log(f"统计 成功={board.served} 失败={board.failed} 拒绝={relay.rejected} 在线={board.connected}")

    tasks.append(asyncio.create_task(stats()))
    await asyncio.gather(*tasks)


def main() -> None:
    parser = argparse.ArgumentParser(description="签名中继")
    parser.add_argument("--board-port", type=int, default=8766, help="板子端口（拨入时是监听，台架时是目标）")
    parser.add_argument("--board-host", default=None, help="给了就反过来主动连板子（台架用）")
    parser.add_argument("--board-host-listen", default="0.0.0.0", help="板子拨入时绑定的地址")
    parser.add_argument("--app-port", type=int, default=9443, help="手机连的端口")
    parser.add_argument("--app-host", default="0.0.0.0")
    parser.add_argument("--queue", type=int, default=8, help="同时在排队的请求上限")
    parser.add_argument("--board-timeout", type=float, default=6.0, help="单笔转发的超时秒数")
    parser.add_argument("--tls-cert", default=None)
    parser.add_argument("--tls-key", default=None)
    parser.add_argument("--mock-board", action="store_true", help="只起一个假板子，验证管道")
    args = parser.parse_args()

    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        log("收到中断，退出")


if __name__ == "__main__":
    main()
