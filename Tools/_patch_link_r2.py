import io, re

# ── IAP2Link：修 P0 序号、tick 重入、累计确认、重连复位 ────────────────────
p = "Sources/RelayLink/IAP2Link.swift"
s = io.open(p, encoding="utf-8").read()

old = """    public func startHandshake(now: Date = Date()) {
        locked {
            guard _phase == .idle || _phase == .failed else { return }
            synAttempts = 0
            rxBuffer.removeAll()
            messageBuffer.removeAll()
            pendingChunks.removeAll()
            if synSequence == nil {
                sequence = sequence &+ 1
                synSequence = sequence
            }
            _phase = .synSent
            sendSyn(now: now)
        }
    }"""
new = """    public func startHandshake(now: Date = Date()) {
        locked {
            // .reset 也必须能重来，否则收到对端 RST 之后这条链路就是死的。
            guard _phase == .idle || _phase == .failed || _phase == .reset else { return }
            synAttempts = 0
            rxBuffer.removeAll()
            messageBuffer.removeAll()
            pendingChunks.removeAll()
            lastSynAck.removeAll()
            lastSynAckAt = nil
            // 每一轮都用新序号：复用旧序号会让对端把新 SYN 当成重复包丢掉。
            sequence = sequence &+ 1
            synSequence = sequence
            _phase = .synSent
            sendSyn(now: now)
        }
    }"""
assert s.count(old) == 1, "startHandshake"
s = s.replace(old, new, 1)

# 建链后把 sequence 对齐到 SYN 序号（否则数据从 syn+N 开始，对端全部丢弃）
old = """            peerSequence = packet.sequence
            _phase = .established
            emit("链路建立 max=\\(maximumPacket) 重传=\\(Int(retransmitSeconds * 1000))ms")"""
new = """            peerSequence = packet.sequence
            if let synSequence { sequence = synSequence }
            _phase = .established
            emit("链路建立 max=\\(maximumPacket) 重传=\\(Int(retransmitSeconds * 1000))ms")"""
assert s.count(old) == 1, "established seq"
s = s.replace(old, new, 1)

# 主动分支里如果对端已建立过又发新 SYN（序号不同），按新会话全量复位
old = """        // 对方主动发 SYN：回 SYN|ACK。已经建过链就原样重发上次那一份，序号不动。
        if _phase == .established, !lastSynAck.isEmpty {"""
new = """        // 对方用新序号发 SYN：说明它那边重启了，按新会话处理，旧的半条消息必须丢掉。
        if _phase == .established, packet.sequence != peerSequence {
            pendingChunks.removeAll()
            messageBuffer.removeAll()
            rxBuffer.removeAll()
            lastSynAck.removeAll()
            emit("对端换了序号，按新会话复位")
        }
        // 对方主动发 SYN：回 SYN|ACK。已经建过链就原样重发上次那一份，序号不动。
        if _phase == .established, !lastSynAck.isEmpty {"""
assert s.count(old) == 1, "established reset"
s = s.replace(old, new, 1)

# 累计确认：ack == base 就是"base 已确认"，不要特殊化
old = """        if ahead == 0 {
            // 只有纯 ACK 且 ack 不认识时才什么都不删；带负载的包会推进 peerSequence，靠下面的分支兜底。
            if !hasPayload { return }
        }
"""
assert s.count(old) == 1, "ack special case"
s = s.replace(old, "", 1)
s = s.replace("""    private func acknowledgeUpTo(_ ack: UInt8, hasPayload: Bool) {""",
              """    private func acknowledgeUpTo(_ ack: UInt8, hasPayload _: Bool) {""", 1)

# tick：先收集再改，避免同步回调里重入 feed 后下标失效
old = """            // 从后往前删，避免边遍历边删导致索引越界。
            var index = pendingChunks.count - 1
            while index >= 0 {
                let item = pendingChunks[index]
                if now.timeIntervalSince(item.sentAt) >= retransmitSeconds {
                    if item.attempts >= maxDataAttempts {
                        emit("分片 seq=\\(item.sequence) 重发 \\(item.attempts) 次未确认，放弃")
                        pendingChunks.remove(at: index)
                    } else {
                        pendingChunks[index].attempts += 1
                        pendingChunks[index].sentAt = now
                        writePacket(chunk: item.chunk, sequence: item.sequence)
                    }
                }
                index -= 1
            }"""
new = """            // 先算，再改，最后发：回调里可能重入（例如对端 RST 直接清空队列），
            // 边遍历边删或边发都会让下标失效。
            var retransmit: [(sequence: UInt8, chunk: [UInt8])] = []
            var giveUp: [UInt8] = []
            for item in pendingChunks where now.timeIntervalSince(item.sentAt) >= retransmitSeconds {
                if item.attempts >= maxDataAttempts {
                    giveUp.append(item.sequence)
                } else {
                    retransmit.append((item.sequence, item.chunk))
                }
            }
            for item in retransmit {
                if let index = pendingChunks.firstIndex(where: { $0.sequence == item.sequence }) {
                    pendingChunks[index].attempts += 1
                    pendingChunks[index].sentAt = now
                }
            }
            if !giveUp.isEmpty {
                // 一条消息少任何一片，对端都拼不出来；整条放弃比对端收到半条要好。
                for sequence in giveUp {
                    emit("分片 seq=\\(sequence) 重发 \\(maxDataAttempts) 次未确认，整批放弃")
                }
                pendingChunks.removeAll { giveUp.contains($0.sequence) }
            }
            for item in retransmit where !giveUp.contains(item.sequence) {
                writePacket(chunk: item.chunk, sequence: item.sequence)
            }"""
assert s.count(old) == 1, "tick loop"
s = s.replace(old, new, 1)

# onEvent/onMessage 加锁读写（外部换闭包与内部调用可能并发）
old = """    /// 回调都在 feed/tick 的调用线程上同步触发，回调里再调本对象的方法不会死锁（递归锁）。
    public var onEvent: (@Sendable (String) -> Void)?
    public var onMessage: (@Sendable (IAP2Message) -> Void)?"""
new = """    /// 回调都在 feed/tick 的调用线程上同步触发，回调里再调本对象的方法不会死锁（递归锁）。
    private var _onEvent: (@Sendable (String) -> Void)?
    private var _onMessage: (@Sendable (IAP2Message) -> Void)?
    public var onEvent: (@Sendable (String) -> Void)? {
        get { locked { _onEvent } }
        set { locked { _onEvent = newValue } }
    }
    public var onMessage: (@Sendable (IAP2Message) -> Void)? {
        get { locked { _onMessage } }
        set { locked { _onMessage = newValue } }
    }"""
assert s.count(old) == 1, "closures"
s = s.replace(old, new, 1)
s = s.replace("    private func emit(_ text: String) { onEvent?(text) }",
              "    private func emit(_ text: String) { _onEvent?(text) }", 1)
s = s.replace("            onMessage?(IAP2Message(identifier: identifier, body: body))",
              "            _onMessage?(IAP2Message(identifier: identifier, body: body))", 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("link patched")
