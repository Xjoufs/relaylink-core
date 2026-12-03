import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 探测通过后：先发 StartIdentification(0x1D00)，而不是空手等宿主
old = """                            var outbound: [UInt8] = []
                            for effect in self.session.handle(.linkOpened) {
                                if let bytes = self.apply(effect) { outbound += bytes }
                            }"""
new = """                            var outbound: [UInt8] = []
                            for effect in self.session.handle(.linkOpened) {
                                if let bytes = self.apply(effect) { outbound += bytes }
                            }
                            // 链路同步之后由配件方主动发起识别：0x1D00 + 参数个数 0。
                            // 之前这里什么都不发，宿主自然没有任何回应。
                            if outbound.isEmpty {
                                outbound = SessionMessage.startIdentification.wireBytes + [0x00]
                            }
                            self.note("发送识别请求 \\(outbound.map { String(format: "%02X", $0) }.joined(separator: " "))")"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 2) 身份交换接上：0xAA00 回证书、0xAA02 回签名
old2 = """    private func consume(_ frame: Frame) {
        guard let message = SessionMessage(wireBytes: frame.payload) else { return }"""
new2 = """    private func consume(_ frame: Frame) {
        // 认证消息单独走身份交换：0xAA00 回证书链、0xAA02 回签名。
        // 之前这条完全没接，宿主一问证书就没人应答，握手自然停在那里。
        if frame.payload.count >= 2 {
            let head = UInt16(frame.payload[0]) << 8 | UInt16(frame.payload[1])
            if head == 0xAA00 || head == 0xAA02 || head == 0xAA04 || head == 0xAA05 {
                let backend = self.signingBackend
                Task { [channel] in
                    do {
                        let outcome = try await IdentityExchange.handle(payload: frame.payload, backend: backend)
                        switch outcome {
                        case .certificate(let bytes):
                            AccessoryHandle.trace("回证书 \\(bytes.count)B")
                            _ = await channel?.send(control: [.ack], payload: bytes)
                        case .signature(let bytes):
                            AccessoryHandle.trace("回签名 \\(bytes.count)B")
                            _ = await channel?.send(control: [.ack], payload: bytes)
                        case .authenticated:
                            AccessoryHandle.trace("宿主：认证通过")
                        case .rejected(let code):
                            AccessoryHandle.trace("宿主：认证被拒 code=\\(code)")
                        case .notIdentityRelated:
                            break
                        }
                    } catch {
                        AccessoryHandle.trace("身份交换失败：\\(error)")
                    }
                }
                return
            }
        }
        guard let message = SessionMessage(wireBytes: frame.payload) else { return }"""
assert s.count(old2) == 1
s = s.replace(old2, new2, 1)

# 3) 宿主回 0x1D00 时回识别信息 0x1D01
old3 = """        for effect in session.handle(event) {
            if let bytes = apply(effect) {"""
new3 = """        if message == .startIdentification {
            // 宿主认可链路后回一条 0x1D00，我们要交出识别信息 0x1D01。
            let body = Array("RelayLink".utf8)
            let payload = SessionMessage.identificationInformation.wireBytes + body
            Task { [channel] in _ = await channel?.send(control: [.ack], payload: payload) }
            note("回识别信息 \\(body.count)B")
        }
        for effect in session.handle(event) {
            if let bytes = apply(effect) {"""
assert s.count(old3) == 1
s = s.replace(old3, new3, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
