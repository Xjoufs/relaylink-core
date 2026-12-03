import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
old = """    private func applySession(event: Session.Event) {
        for effect in session.handle(event) {
            if let payload = apply(effect) {
                send(SessionMessage.locationInformation.rawValue, body: payload)
            }
        }
        phase = session.phase.rawValue
    }"""
new = """    private func applySession(event: Session.Event) {
        let before = session.phase
        for effect in session.handle(event) {
            if let payload = apply(effect) {
                send(SessionMessage.locationInformation.rawValue, body: payload)
            }
        }
        if session.phase != before {
            phaseEnteredAt = Date()
            // 成功进到 ready/streaming 就把失败计数清掉，否则历史失败会累加成"一失败就停"。
            if session.phase == .ready || session.phase == .streaming { authFailures = 0 }
            if session.phase == .negotiating { handshakeRounds = 0 }
        }
        phase = session.phase.rawValue
    }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("applySession patched")
