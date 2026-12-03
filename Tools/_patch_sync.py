import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 收到的如果是宿主的同步请求 EE 11，立刻回 EE 10 —— 同步是握手，不能等 ticker 慢慢发。
old = """            accessory.onOutbound = { payload in
                let bytes = [UInt8](payload)
                let head = bytes.prefix(16).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
                AccessoryHandle.trace("inbound \\(bytes.count)B: \\(head)")
                Task { _ = await channel.ingest(bytes) }
            }"""
new = """            accessory.onOutbound = { payload in
                let bytes = [UInt8](payload)
                let head = bytes.prefix(16).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
                AccessoryHandle.trace("inbound \\(bytes.count)B: \\(head)")
                // 宿主的链路同步请求（EE 11）要立刻回同步应答（EE 10），
                // 靠 ticker 的 400 ms 节奏回已经晚了，宿主会放弃这次会话。
                if bytes.count >= 6, bytes[0...4] == [0xFF, 0x55, 0x02, 0x00, 0xEE], bytes[5] == 0x11 {
                    AccessoryHandle.trace("回链路同步 EE 10")
                    handle?.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])
                }
                Task { _ = await channel.ingest(bytes) }
            }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 2) 不再由配件方抢发 0x1D00（真实流程是宿主发 StartIdentification）。
old2 = """                            // 链路同步之后由配件方主动发起识别：0x1D00 + 参数个数 0。
                            // 之前这里什么都不发，宿主自然没有任何回应。
                            if outbound.isEmpty {
                                outbound = SessionMessage.startIdentification.wireBytes + [0x00]
                            }
                            self.note("发送识别请求 \\(outbound.map { String(format: "%02X", $0) }.joined(separator: " "))")"""
new2 = """                            // 识别由宿主发起（它的 0x1D00 → 我们回 0x1D01），配件侧不抢发。
                            self.note("链路同步完成，等待宿主发起识别")"""
assert s.count(old2) == 1
s = s.replace(old2, new2, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
