import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

old = """    private var negotiationStarted = false"""
new = """    private var negotiationStarted = false
    /// 认证用的私钥来源：签名在配件板子的安全芯片里做，App 只转发摘要。
    /// 板子默认热点地址 192.168.4.1:8765（HTTP 台架在 80，TCP 转发在 8765）。
    private lazy var signingBackend: SigningBackend? = RelaySigningBackend(
        channel: TCPSignatureChannel.benchEndpoint
    )"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
