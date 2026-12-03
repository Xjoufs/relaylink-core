import io

# ── 1) IAP2Link：加一次性的 reset()，原地复位而不换对象 ───────────────────
p = "Sources/RelayLink/IAP2Link.swift"
s = io.open(p, encoding="utf-8").read()
anchor = "    private func sendSyn(now: Date) {"
assert s.count(anchor) == 1
new = """    /// 原地复位：发 RST 通知对端，然后把自己恢复到可以重新握手的起点。
    ///
    /// 注意这里**不能**换对象：链路层的入站接线挂在创建时捕获的实例上，
    /// 换新对象会让后续帧继续喂给旧实例，新实例永远收不到 SYN|ACK。
    public func reset() {
        locked {
            let wasLive = _phase == .established || _phase == .synSent
            _phase = .idle
            rxBuffer.removeAll()
            messageBuffer.removeAll()
            pendingChunks.removeAll()
            lastSynAck.removeAll()
            lastSynAckAt = nil
            synAttempts = 0
            if wasLive {
                let packet = IAP2Packet(
                    flags: IAP2Flags.rst.rawValue,
                    sequence: sequence,
                    acknowledgement: peerSequence,
                    session: 0
                )
                sendBytes(packet.encode())
            }
            emit("链路已复位")
        }
    }

    private func sendSyn(now: Date) {"""
s = s.replace(anchor, new, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("link reset added")
