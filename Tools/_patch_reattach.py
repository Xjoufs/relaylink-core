import io, re

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 失败/RST 之后不再原地重发 SYN：宿主对同一条连接会一直回 RST，
#    必须拆掉连接/端点重新挂一次，宿主才给新端点干净的链路状态。
old = """            case .failed, .reset:
                // 失败/RST 之后要退避重来，而且轮次有上限：否则每拍都发 SYN，永远停不下来。
                let due = retryHandshakeAt.map { now >= $0 } ?? true
                if due {
                    if handshakeRounds >= 5 {
                        if handshakeRounds == 5 {
                            handshakeRounds += 1
                            note("链路协商连续失败，已停止重试；请点停止再重来")
                        }
                    } else {
                        handshakeRounds += 1
                        retryHandshakeAt = now.addingTimeInterval(2.0)
                        openedForLink = false
                        AccessoryHandle.trace("链路 \\(link.phase.rawValue)，第 \\(handshakeRounds) 轮重来")
                        link.startHandshake(now: now)
                    }
                }"""
new = """            case .failed, .reset:
                // 失败/RST 之后**不能**在同一条连接上重发 SYN：宿主会把新 SYN 一律回 RST。
                // 正确做法是拆掉端点与连接、重新挂一次，宿主才会给新端点干净的链路状态。
                let due = retryHandshakeAt.map { now >= $0 } ?? true
                if due, !reattachScheduled {
                    retryHandshakeAt = now.addingTimeInterval(3.0)
                    handshakeRounds += 1
                    if handshakeRounds > 6 {
                        if handshakeRounds == 7 {
                            note("链路反复被复位，已停止自动重试；请点停止再重来")
                        }
                    } else {
                        note("链路被复位，重新挂载（第 \\(handshakeRounds) 次）")
                        scheduleReattach()
                    }
                }"""
assert s.count(old) == 1, "tick 分支没匹配上"
s = s.replace(old, new)

# 2) 声明两个状态位
old = """    private var retryHandshakeAt: Date?"""
new = """    private var retryHandshakeAt: Date?
    private var reattachScheduled = false"""
assert s.count(old) == 1
s = s.replace(old, new)

# 3) 实现 scheduleReattach / restart：放在 tick() 之前
old = """    private func tick() {"""
new = """    /// 拆掉当前挂载并重新挂一次。宿主对旧端点已经记成"复位"状态，原地重发 SYN 只会继续收 RST。
    private func scheduleReattach() {
        guard !reattachScheduled else { return }
        reattachScheduled = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reattachScheduled = false }
            self.note("重新挂载：先摘除再挂上")
            await self.stop()
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            guard !self.running else { return }
            await self.start()
        }
    }

    private func tick() {"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
