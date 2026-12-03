import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 新的终态判据：认证通过但宿主一直不订阅，不能无限重来。
old = """    private var handshakeRounds = 0"""
new = """    private var handshakeRounds = 0
    /// 认证通过却没有收到开始定位的次数：用来把"永远不订阅"收敛成一个终态。
    private var readyTimeouts = 0"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """                note("停在 \\(session.phase.rawValue) 太久（宿主没有继续），重走识别")"""
new = """                if session.phase == .ready {
                    readyTimeouts += 1
                    if readyTimeouts >= 5 {
                        note("认证通过但宿主连续 \\(readyTimeouts) 次不订阅开始定位，停止重试")
                        stop()
                        return
                    }
                }
                note("停在 \\(session.phase.rawValue) 太久（宿主没有继续），重走识别")"""
assert s.count(old) == 1
s = s.replace(old, new)

# 真正进入定位流才算成功，计数清零
old = """            if session.phase == .ready || session.phase == .streaming { authFailures = 0 }"""
new = """            if session.phase == .streaming { readyTimeouts = 0 }
            if session.phase == .ready || session.phase == .streaming { authFailures = 0 }"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """        authFailures = 0
        linkWasEstablished = false"""
new = """        authFailures = 0
        linkWasEstablished = false
        readyTimeouts = 0"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
