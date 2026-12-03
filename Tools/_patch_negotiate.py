import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 入站日志放宽到 16 字节，便于认帧型
old = """                let head = bytes.prefix(8).map { byte in String(format: "%02X", byte) }.joined(separator: " ")"""
new = """                let head = bytes.prefix(16).map { byte in String(format: "%02X", byte) }.joined(separator: " ")"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 2) 识别帧从"挂载即发"改成"探测通过后再发"
#    真实顺序是 探测(链路同步) → 识别 → 鉴权；之前在链路还没同步时就把识别帧推出去，
#    宿主直接丢弃，所以永远等不到回应。
old2 = """            let effects = session.handle(.linkOpened)
            var outbound: [UInt8] = []
            for effect in effects {
                if let bytes = apply(effect) { outbound += bytes }
            }
            for bytes in stride(from: 0, to: outbound.count, by: 64) {
                handle.deliver(Array(outbound[bytes..<min(bytes + 64, outbound.count)]))
            }
            phase = session.phase.rawValue
"""
new2 = """            phase = session.phase.rawValue
"""
assert s.count(old2) == 1
s = s.replace(old2, new2, 1)

# 3) ticker 里：探测一旦 established，立刻走 linkOpened 并把识别帧发出去
old3 = """                        let phase = await channel.advanceDetection()
                        if phase == .gaveUp, !self.reportedProbeFailure {
                            self.reportedProbeFailure = true
                            self.note("探测握手失败：3 次都没有回声")
                        }"""
new3 = """                        let phase = await channel.advanceDetection()
                        if phase == .gaveUp, !self.reportedProbeFailure {
                            self.reportedProbeFailure = true
                            self.note("探测握手失败：3 次都没有回声")
                        }
                        if phase == .established, !self.negotiationStarted {
                            self.negotiationStarted = true
                            self.note("探测通过，开始发送识别帧")
                            var outbound: [UInt8] = []
                            for effect in self.session.handle(.linkOpened) {
                                if let bytes = self.apply(effect) { outbound += bytes }
                            }
                            if let handle = self.handle {
                                for bytes in stride(from: 0, to: outbound.count, by: 64) {
                                    handle.deliver(Array(outbound[bytes..<min(bytes + 64, outbound.count)]))
                                }
                            }
                            self.phase = self.session.phase.rawValue
                        }"""
assert s.count(old3) == 1
s = s.replace(old3, new3, 1)

# 4) 声明状态位，并在 stop() 里复位
old4 = """    private var pump: Task<Void, Never>?"""
new4 = """    private var negotiationStarted = false
    private var pump: Task<Void, Never>?"""
assert s.count(old4) == 1
s = s.replace(old4, new4, 1)

old5 = """        running = false
        phase = session.phase.rawValue
        note("已摘除")"""
new5 = """        running = false
        negotiationStarted = false
        phase = session.phase.rawValue
        note("已摘除")"""
assert s.count(old5) == 1
s = s.replace(old5, new5, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
