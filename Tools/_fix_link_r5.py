import io

p = "Sources/RelayLink/IAP2Link.swift"
s = io.open(p, encoding="utf-8").read()
orig = s

def sub(old, new, count=1):
    global s
    assert s.count(old) == count, f"命中 {s.count(old)} 次（期望 {count}）：{old[:60]!r}"
    s = s.replace(old, new, count)

# --- P1-3 / P2: ack 窗口不再用 0x80 魔数，改成与"已发未确认的最后一片"比 ---
sub("""    private func acknowledgeUpTo(_ ack: UInt8, hasPayload _: Bool) {
        guard let base = pendingChunks.first?.sequence else { return }
        let ahead = Int((ack &- base) & 0xFF)
        // 距离过半说明是过期/伪造的 ack（或回绕到很后面），不认。
        guard ahead < 0x80 else { return }""",
"""    private func acknowledgeUpTo(_ ack: UInt8) {
        guard let base = pendingChunks.first?.sequence,
              let last = pendingChunks.last?.sequence else { return }
        // 合法范围只看"已发未确认"的跨度，不用固定魔数：
        // 未确认片数可以超过 127，用 0x80 判会把合法 ack 全丢掉，队列永远排不空。
        let span = Int((last &- base) & 0xFF)
        let ahead = Int((ack &- base) & 0xFF)
        guard ahead <= span else { return }""")

sub("acknowledgeUpTo(packet.acknowledgement, hasPayload: !packet.payload.isEmpty)",
    "acknowledgeUpTo(packet.acknowledgement)")

# --- P2: 重复包单独处理，不计乱序 ---
sub("""        let expected = peerSequence &+ 1
        guard packet.sequence == expected else {""",
"""        // 已收过的重复包（本方 ACK 丢失导致对端重传）不是乱序，补一个 ACK 就够；
        // 混进乱序计数会让正常的重传把链路判死。
        if packet.sequence == peerSequence {
            acknowledge()
            return
        }
        let expected = peerSequence &+ 1
        guard packet.sequence == expected else {""")

# --- P1-2: isAck 必须处于等待 SYN|ACK 的状态 ---
sub("""        if isAck {
            guard payload.count >= 10 else {""",
"""        if isAck {
            // 只有我们自己发过 SYN 才接受 SYN|ACK；否则迟到的旧包会把链路
            // 从 idle/reset/failed 直接推成 established，之后 startHandshake 还会被拒。
            guard _phase == .synSent else {
                emit("非握手期收到 SYN|ACK，丢弃")
                return
            }
            guard payload.count >= 10 else {""")

# --- P1-1: 不再把序号倒回去 ---
sub("""            peerSequence = packet.sequence
            if let synSequence, !synAckConsumedSequence { sequence = synSequence }
            outOfOrderCount = 0""",
"""            // 序号只允许单调前进：这里回退会让新分片复用还挂在队列里的序号，
            // 对端按重复包丢弃、我们却把它当已确认删掉，消息层会静默丢片。
            if (Int((packet.sequence &- peerSequence) & 0xFF)) < 0x80 {
                peerSequence = packet.sequence
            }
            outOfOrderCount = 0""")

# synAckConsumedSequence 现在无人读，删掉避免 warning
sub("""        sequence = sequence &+ 1
        synAckConsumedSequence = true""",
"""        sequence = sequence &+ 1""")
s = s.replace("    private var synAckConsumedSequence = false\n", "")
s = s.replace("            synAckConsumedSequence = false\n", "")

# --- P1-2 配套: reset 清 synSequence ---
sub("""            lastSynAck.removeAll()
            lastSynAckAt = nil
            synAttempts = 0
            synAckConsumedSequence = false
            outOfOrderCount = 0""",
"""            lastSynAck.removeAll()
            lastSynAckAt = nil
            synAttempts = 0
            // 不清掉的话，上一会话的 SYN|ACK 还能通过确认号校验。
            synSequence = nil
            outOfOrderCount = 0""")

# --- P2: 从 failed 重来时把上一次的计数与协商参数恢复默认 ---
sub("""            guard _phase == .idle || _phase == .failed || _phase == .reset else { return }
            synAttempts = 0""",
"""            guard _phase == .idle || _phase == .failed || _phase == .reset else {
                emit("链路已在 \(_phase)，忽略重复握手")
                return
            }
            synAttempts = 0
            outOfOrderCount = 0
            maximumPacket = IAP2Packet.maximumLength
            retransmitSeconds = IAP2Link.defaultRetransmitSeconds""")

# --- P1-3 配套: send 背压，未确认片数封顶 ---
sub("""            let chunkLimit = max(1, maximumPacket - IAP2Packet.overhead)
            var offset = 0""",
"""            let chunkLimit = max(1, maximumPacket - IAP2Packet.overhead)
            let chunkCount = (raw.count + chunkLimit - 1) / chunkLimit
            guard pendingChunks.count + chunkCount <= IAP2Link.maxPendingChunks else {
                emit("未确认分片 \(pendingChunks.count) 片，背压拒发 0x\\(String(message.identifier, radix: 16))")
                return
            }
            var offset = 0""")

# --- P2: giveUp 先发 RST；删死代码 where ---
sub("""            if !giveUp.isEmpty {
                // 一条消息少任何一片，对端都拼不出来，而且对端的重组缓冲会留下永久空洞；
                // 只丢这一片会让后续字节被误判成消息头。所以整条链路判失败，让上层重建。
                emit("分片重发 \\(maxDataAttempts) 次未确认（\\(giveUp.count) 片），放弃整条链路")
                pendingChunks.removeAll()
                _phase = .failed
                return
            }
            for item in retransmit where !giveUp.contains(item.sequence) {""",
"""            if !giveUp.isEmpty {
                // 一条消息少任何一片，对端都拼不出来，而且对端的重组缓冲会留下永久空洞；
                // 只丢这一片会让后续字节被误判成消息头。所以整条链路判失败，让上层重建。
                emit("分片重发 \\(maxDataAttempts) 次未确认（\\(giveUp.count) 片），放弃整条链路")
                pendingChunks.removeAll()
                let rst = IAP2Packet(flags: IAP2Flags.rst.rawValue,
                                     sequence: sequence,
                                     acknowledgement: peerSequence,
                                     session: 0)
                _phase = .failed
                sendBytes(rst.encode())
                return
            }
            for item in retransmit {""")

# --- P2: parameter 长度守卫 ---
sub("""    static func parameter(""",
"""    static func parameter(""") if False else None

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched", len(orig), "->", len(s))
