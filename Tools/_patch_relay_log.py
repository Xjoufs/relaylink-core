import io

p = r"Tools\sign-relay.py"
s = io.open(p, encoding="utf-8").read()

old = '''    async def handle_app(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        try:'''
new = '''    async def handle_app(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log(f"手机连入 {peer}")
        try:'''
assert s.count(old) == 1
s = s.replace(old, new)

# 读请求超时/EOF 时也说一声，否则只看到"连入"没有下文
old = '''            request = await asyncio.wait_for(read_request(reader), 10)
            if request is None:
                return'''
new = '''            request = await asyncio.wait_for(read_request(reader), 10)
            if request is None:
                log(f"{peer} 连上但没发请求就断开")
                return'''
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched")
