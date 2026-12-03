#!/usr/bin/env python3
"""签名中继（板子池版）：把手机发来的挑战，转给某一颗带认证芯片的板子。

拓扑（形态 B，用户直接连你的服务器）：

    手机 App ──TLS:9443──▶ 中继（VPS） ◀──板子主动拨出:8766── ESP32-S3 + 认证芯片

三条硬规矩，全部来自硬件事实：

1. **板子拨出**。板子在家里、在 NAT 后面，所以是它连服务器，不是服务器连它。
2. **单板串行**。一颗芯片一次签名约 430 ms，I²C 是一条总线，两笔叠上去芯片直接吐 0xC0。
   所以每块板一条锁，同一时刻只允许一笔在飞；所有板都忙就立刻回"忙"，让 App 退避。
3. **同池同证书**。手机会拿「取回来的那张证书」去验「签回来的那个签名」，
   所以池子里所有板子的芯片必须挂着同一张证书。发现指纹不一致的板子直接踢掉，
   除非显式加 --allow-mixed-certs（那需要 App 侧做设备亲和，本脚本不提供）。

只依赖标准库，VPS 上不用装任何东西。

    # 线上
    python3 sign-relay.py --board-port 8766 --app-port 9443 --tls-cert fullchain.pem --tls-key privkey.pem

    # 台架（中继主动去连板子，不经过公网）
    python3 sign-relay.py --board-host 192.168.4.1 --board-port 8765 --app-port 8765

    # 没有板子时：起 2 个假板子 + 中继，自测池化与故障切换
    python3 sign-relay.py --mock-boards 2
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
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


def encode_request(op: int, payload: bytes = b"") -> bytes:
    return MAGIC + bytes([op, (len(payload) >> 8) & 0xFF, len(payload) & 0xFF]) + payload


def encode_response(status: int, payload: bytes = b"") -> bytes:
    return bytes([status, (len(payload) >> 8) & 0xFF, len(payload) & 0xFF]) + payload


async def read_request(reader: asyncio.StreamReader) -> bytes | None:
    """读一条完整请求（原样返回，含头）。对端关连接时返回 None。"""
    try:
        header = await reader.readexactly(REQUEST_HEADER)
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
            body = await reader.readexactly(length)
        except (asyncio.IncompleteReadError, ConnectionResetError):
            return None
    return header + body


class BoardSession:
    """一块板子的连接。一把锁保证同一时刻只有一笔在飞。"""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 timeout: float, label: str) -> None:
        self.reader = reader
        self.writer = writer
        self.timeout = timeout
        self.label = label
        self.lock = asyncio.Lock()
        self.fingerprint: str | None = None
        self.served = 0
        self.failed = 0
        self.pending = 0          # 排队等锁的笔数
        self.alive = True

    @property
    def busy(self) -> bool:
        return self.lock.locked() or self.pending > 0

    @property
    def connected(self) -> bool:
        return self.alive and self.writer is not None and not self.writer.is_closing()

    async def close(self) -> None:
        self.alive = False
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception:
                pass
        self.reader = self.writer = None

    async def call(self, request: bytes) -> bytes | None:
        """发一笔，收一笔。失败返回 None（连接已经坏掉）。"""
        if not self.connected:
            return None
        self.pending += 1
        try:
            async with self.lock:
                assert self.reader is not None and self.writer is not None
                started = time.monotonic()
                self.writer.write(request)
                await self.writer.drain()
                try:
                    header = await asyncio.wait_for(self.reader.readexactly(RESPONSE_HEADER), self.timeout)
                    length = (header[1] << 8) | header[2]
                    body = b""
                    if length:
                        body = await asyncio.wait_for(self.reader.readexactly(length), self.timeout)
                except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionResetError) as exc:
                    self.failed += 1
                    log(f"[{self.label}] 应答失败：{type(exc).__name__}，本板下线")
                    await self.close()
                    return None
                self.served += 1
                log(f"[{self.label}] op={request[2]:#04x} 用时 {time.monotonic() - started:.2f}s")
                return header + body
        finally:
            self.pending -= 1


class BoardPool:
    def __init__(self, timeout: float, allow_mixed_certs: bool) -> None:
        self.boards: list[BoardSession] = []
        self.timeout = timeout
        self.allow_mixed = allow_mixed_certs
        self.fingerprint: str | None = None      # 池子的一致性基准
        self.served = 0
        self.failed_over = 0
        self.rejected = 0

    def healthy(self) -> list[BoardSession]:
        return [b for b in self.boards if b.connected]

    def pick(self) -> BoardSession | None:
        """挑一块空闲的板；都忙就返回 None（立刻回 busy，不排队）。"""
        free = [b for b in self.healthy() if not b.busy]
        if not free:
            return None
        # 优先选服务过最多笔的（负载尽量摊平），其次按接入顺序
        return min(free, key=lambda b: b.served)

    async def adopt(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                    label: str) -> BoardSession | None:
        """新板接入：先拉一次证书算指纹，确认它属于这个池。"""
        session = BoardSession(reader, writer, self.timeout, label)
        answer = await session.call(encode_request(OP_CERT))
        if answer is None:
            log(f"[{label}] 拉证书失败，拒收")
            return None
        if answer[0] != STATUS_OK:
            log(f"[{label}] 拉证书返回状态 {answer[0]:#04x}，拒收")
            await session.close()
            return None
        fingerprint = hashlib.sha256(answer[RESPONSE_HEADER:]).hexdigest()[:16]
        if self.fingerprint is None:
            self.fingerprint = fingerprint
            log(f"[{label}] 池基准证书指纹 {fingerprint}")
        elif fingerprint != self.fingerprint and not self.allow_mixed:
            log(f"[{label}] 证书指纹 {fingerprint} 与池基准 {self.fingerprint} 不一致，拒收"
                f"（手机用 A 的证书验不了 B 的签名；确需混装请加 --allow-mixed-certs）")
            await session.close()
            return None
        session.fingerprint = fingerprint
        self.boards.append(session)
        log(f"[{label}] 入池，当前 {len(self.healthy())} 块")
        return session

    def retire(self, session: BoardSession) -> None:
        if session in self.boards:
            self.boards.remove(session)
        log(f"[{session.label}] 出池，剩 {len(self.healthy())} 块")

    async def route(self, request: bytes) -> bytes:
        """挑板转发；一块失败就换下一块重来（签名与取证书都可重放）。"""
        tried: set[str] = set()
        for _ in range(max(1, len(self.healthy()))):
            board = self.pick()
            if board is None:
                break
            if board.label in tried and len(tried) >= len(self.healthy()):
                break
            tried.add(board.label)
            answer = await board.call(request)
            if answer is not None:
                self.served += 1
                return answer
            self.failed_over += 1
            self.retire(board)
        if not self.healthy():
            return encode_response(STATUS_UPSTREAM, b"no board")
        return encode_response(STATUS_BUSY, b"busy")


class Relay:
    def __init__(self, pool: BoardPool, queue_size: int) -> None:
        self.pool = pool
        self.slots = asyncio.Semaphore(queue_size)

    async def handle_app(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log(f"手机连入 {peer}")
        try:
            # 非 "RL" 开头的连接当浏览器探针处理：给一眼能看懂的应答。
            try:
                first = await asyncio.wait_for(reader.readexactly(2), 5)
            except (asyncio.IncompleteReadError, ConnectionResetError):
                first = b""
            except asyncio.TimeoutError:
                first = b""
            if first != MAGIC:
                body = b"relay ok\n"
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
                )
                await writer.drain()
                log(f"{peer} 收到非协议数据（{first!r}），已当作浏览器探针应答")
                return
            request = MAGIC + await asyncio.wait_for(reader.readexactly(3), 10)
            request += b""
            length = (request[3] << 8) | request[4]
            if length > MAX_PAYLOAD:
                log(f"{peer} 请求长度 {length} 超限")
                return
            request += await asyncio.wait_for(reader.readexactly(length), 10) if length else b""
            if self.slots.locked():
                self.pool.rejected += 1
                writer.write(encode_response(STATUS_BUSY, b"busy"))
                await writer.drain()
                log(f"拒绝 {peer}：队列已满")
                return
            async with self.slots:
                response = await self.pool.route(request)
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
        peer = writer.get_extra_info("peername")
        label = f"{peer[0]}:{peer[1]}" if peer else "board"
        session = await self.pool.adopt(reader, writer, label)
        if session is None:
            return
        # 板子这条连接上不会有请求进来（它是被问的一方）。
        # 这里只能用 at_eof() 轮询，不能 reader.read()——那会和 call() 里的 readexactly
        # 抢同一个 StreamReader，asyncio 直接抛 "another coroutine is already waiting"。
        while session.connected:
            await asyncio.sleep(1.0)
            if reader.at_eof():
                log(f"[{label}] 板子断开（对端关连接）")
                break
        await session.close()
        self.pool.retire(session)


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
            session = await relay.pool.adopt(reader, writer, f"台架 {host}:{port}")
            if session is not None:
                while session.connected:
                    await asyncio.sleep(1)
                relay.pool.retire(session)
        except (ConnectionRefusedError, OSError) as exc:
            log(f"连不上板子 {host}:{port}（{exc.__class__.__name__}），3 秒后重试")
        await asyncio.sleep(3)


async def serve_app(relay: Relay, host: str, port: int, tls: ssl.SSLContext | None) -> None:
    server = await asyncio.start_server(relay.handle_app, host, port, ssl=tls)
    log(f"对外服务 {host}:{port}{'（TLS）' if tls else '（明文，仅台架）'}")
    async with server:
        await server.serve_forever()


def _mock_identity(tag: str):
    """假板子自己造一套密钥和证书，这样整条管道连验签都能一起验。"""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import pkcs7
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"WLOC Mock Signer {tag}")])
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


async def mock_board(port: int, index: int, shared_identity=None) -> None:
    """假板子：不碰芯片，用自己的一套密钥回真签名，用来验证中继管道。"""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    if shared_identity is not None:
        key, certificate_blob = shared_identity
    else:
        try:
            key, certificate_blob = _mock_identity(f"#{index}")
        except Exception as error:
            log(f"假板子 #{index}：造不出密钥（{error}），证书与签名都不真")
            key, certificate_blob = None, bytes.fromhex("3082025C" + "00" * 604)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            request = await read_request(reader)
            if request is None:
                break
            op = request[2]
            await asyncio.sleep(0.43)          # 模拟一次签名的耗时
            if op == OP_HEALTH:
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
    log(f"假板子 #{index} 监听 127.0.0.1:{port}")
    async with server:
        await server.serve_forever()


async def main_async(args: argparse.Namespace) -> None:
    if args.mock_boards:
        # 所有假板子共用一份证书，模拟"同一张证书的多颗芯片"
        identity = None
        try:
            identity = _mock_identity("#shared")
        except Exception:
            pass
        tasks = [asyncio.create_task(mock_board(args.board_port + i, i, identity))
                 for i in range(args.mock_boards)]
        await asyncio.gather(*tasks)
        return

    tls = None
    if args.tls_cert and args.tls_key:
        tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        tls.load_cert_chain(args.tls_cert, args.tls_key)
    elif args.tls_cert or args.tls_key:
        log("证书和私钥要成对给，只给了一个，按明文起")
        sys.exit(2)

    pool = BoardPool(timeout=args.board_timeout, allow_mixed_certs=args.allow_mixed_certs)
    relay = Relay(pool, queue_size=args.queue)

    tasks = [asyncio.create_task(serve_app(relay, args.app_host, args.app_port, tls))]
    if args.board_host:
        # 台架时可以一次给多块：--board-host 127.0.0.1:9001,127.0.0.1:9002
        for target in args.board_host.split(","):
            target = target.strip()
            if not target:
                continue
            if ":" in target:
                host, _, port = target.rpartition(":")
                tasks.append(asyncio.create_task(serve_board_dial(relay, host, int(port))))
            else:
                tasks.append(asyncio.create_task(serve_board_dial(relay, target, args.board_port)))
    else:
        tasks.append(asyncio.create_task(serve_board_listen(relay, args.board_host_listen, args.board_port)))

    async def stats() -> None:
        while True:
            await asyncio.sleep(60)
            detail = " ".join(f"{b.label}(成功{b.served}/失败{b.failed}{'忙' if b.busy else ''})"
                              for b in pool.healthy()) or "无"
            log(f"统计 在线={len(pool.healthy())} 成功={pool.served} 切换={pool.failed_over} "
                f"拒绝={pool.rejected} 板子={detail}")

    async def keepalive() -> None:
        """隔一段时间问一次空闲板子的自检寄存器：顺带把死掉的板子从池里摘掉。

        拨出模式走的是家宽 NAT，映射表静默超时后写下去才会报错；主动问一句能提前发现。
        """
        if args.keepalive <= 0:
            return
        while True:
            await asyncio.sleep(args.keepalive)
            for board in list(pool.healthy()):
                if board.busy:
                    continue
                answer = await board.call(encode_request(OP_HEALTH))
                if answer is None:
                    log(f"[{board.label}] 心跳没应答，出池")
                    pool.retire(board)

    tasks.append(asyncio.create_task(keepalive()))
    tasks.append(asyncio.create_task(stats()))
    await asyncio.gather(*tasks)


def main() -> None:
    parser = argparse.ArgumentParser(description="签名中继（板子池）")
    parser.add_argument("--board-port", type=int, default=8766, help="板子端口（拨入时是监听端口，台架时是目标端口）")
    parser.add_argument("--board-host", default=None, help="给了就反过来主动连板子（台架用）")
    parser.add_argument("--board-host-listen", default="0.0.0.0", help="板子拨入时绑定的地址")
    parser.add_argument("--app-port", type=int, default=9443, help="手机连的端口")
    parser.add_argument("--app-host", default="0.0.0.0")
    parser.add_argument("--queue", type=int, default=8, help="同时在排队的请求上限")
    parser.add_argument("--board-timeout", type=float, default=6.0, help="单笔转发的超时秒数")
    parser.add_argument("--keepalive", type=float, default=45.0,
                        help="空闲板子多久探一次活（秒），0 关闭")
    parser.add_argument("--tls-cert", default=None)
    parser.add_argument("--tls-key", default=None)
    parser.add_argument("--allow-mixed-certs", action="store_true",
                        help="允许池内板子证书不一致（需要 App 侧做设备亲和，一般别开）")
    parser.add_argument("--mock-boards", type=int, default=0, help="起 N 个假板子，验证池化与切换")
    args = parser.parse_args()

    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        log("收到中断，退出")


if __name__ == "__main__":
    main()
