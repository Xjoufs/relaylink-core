import io

p = "Sources/RelayLink/IAP2Link.swift"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, why):
    global s
    assert s.count(old) == 1, why
    s = s.replace(old, new, 1)

# 状态字段：SYN|ACK 是否已经消耗过序号；乱序计数
sub("""    private var synSequence: UInt8?""",
    """    private var synSequence: UInt8?
    /// 已经替对端发过 SYN|ACK 并因此推进过序号：此后不能再把序号倒回 SYN 那个值，
    /// 否则同一个序号会发给两个不同的包，对端按"重复包"丢弃数据。
    private var synAckConsumedSequence = false
    /// 连续乱序次数：对端的 ack 语义一旦和我们的假设不符，就成了每包都走 else 的黑洞，
    /// 必须能升级成失败让上层重来，而不是无限吞包。
    private var outOfOrderCount = 0""", "fields")

# 建链成功时复位
sub("""            peerSequence = packet.sequence
            if let synSequence { sequence = synSequence }
            _phase = .established""",
    """            peerSequence = packet.sequence
            if let synSequence, !synAckConsumedSequence { sequence = synSequence }
            outOfOrderCount = 0
            _phase = .established""", "established seq")

# 主动回 SYN|ACK 时标记已消耗序号
sub("""        sequence = sequence &+ 1
        let reply = IAP2Packet(flags: IAP2Flags.syn.rawValue | IAP2Flags.ack.rawValue,""",
    """        sequence = sequence &+ 1
        synAckConsumedSequence = true
        let reply = IAP2Packet(flags: IAP2Flags.syn.rawValue | IAP2Flags.ack.rawValue,""", "synack flag")

# 乱序升级
sub("""        let expected = peerSequence &+ 1
        guard packet.sequence == expected else {
            acknowledge()
            return
        }
        peerSequence = packet.sequence""",
    """        let expected = peerSequence &+ 1
        guard packet.sequence == expected else {
            outOfOrderCount += 1
            if outOfOrderCount >= 8 {
                emit("连续 \\(outOfOrderCount) 个乱序包，判定链路不可用")
                _phase = .failed
            } else {
                acknowledge()
            }
            return
        }
        outOfOrderCount = 0
        peerSequence = packet.sequence""", "ooo")

# 复位时清两个新字段
sub("""            lastSynAckAt = nil
            synAttempts = 0
            if wasLive {""",
    """            lastSynAckAt = nil
            synAttempts = 0
            synAckConsumedSequence = false
            outOfOrderCount = 0
            if wasLive {""", "reset clears")

# P0-2：重传耗尽必须整条丢弃并把链路判失败，否则对端的消息缓冲留永久空洞，
# 后续只能靠逐字节重同步，可能把载荷里的 40 40 当成消息头拼出伪造控制消息。
sub("""            if !giveUp.isEmpty {
                // 一条消息少任何一片，对端都拼不出来；整条放弃比对端收到半条要好。
                for sequence in giveUp {
                    emit("分片 seq=\\(sequence) 重发 \\(maxDataAttempts) 次未确认，整批放弃")
                }
                pendingChunks.removeAll { giveUp.contains($0.sequence) }
            }""",
    """            if !giveUp.isEmpty {
                // 一条消息少任何一片，对端都拼不出来，而且对端的重组缓冲会留下永久空洞；
                // 只丢这一片会让后续字节被误判成消息头。所以整条链路判失败，让上层重建。
                emit("分片重发 \\(maxDataAttempts) 次未确认（\\(giveUp.count) 片），放弃整条链路")
                pendingChunks.removeAll()
                _phase = .failed
                return
            }""", "giveup")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("link r4 patched")
