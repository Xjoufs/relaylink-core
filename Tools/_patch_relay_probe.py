import io

p = r"Tools\sign-relay.py"
s = io.open(p, encoding="utf-8").read()

# 手机浏览器探针：连上来的第一条数据不是 "RL" 魔数时，回一个极简 HTTP 响应，
# 这样"手机能不能到这台机器的这个端口"就有了一眼可读的判据，不用看日志。
old = '''    async def handle_app(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log(f"手机连入 {peer}")
        try:'''
new = '''    async def handle_app(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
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
                body = b"relay ok\\n"
                writer.write(
                    b"HTTP/1.1 200 OK\\r\\nContent-Type: text/plain\\r\\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\\r\\nConnection: close\\r\\n\\r\\n" + body
                )
                await writer.drain()
                log(f"{peer} 收到非协议数据（{first!r}），已当作浏览器探针应答")
                return
            request = MAGIC + await asyncio.wait_for(reader.readexactly(3), 10)
            request += b""'''
assert s.count(old) == 1, "handle_app 头部没匹配"
s = s.replace(old, new)

# 首发两字节已被读走，补读剩余三字节头 + 后续正文
old = '''            request = await asyncio.wait_for(read_request(reader), 10)
            if request is None:
                log(f"{peer} 连上但没发请求就断开")
                return'''
new = '''            length = (request[3] << 8) | request[4]
            if length > MAX_PAYLOAD:
                log(f"{peer} 请求长度 {length} 超限")
                return
            request += await asyncio.wait_for(reader.readexactly(length), 10) if length else b""'''
assert s.count(old) == 1, "read_request 调用处没匹配"
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched")
