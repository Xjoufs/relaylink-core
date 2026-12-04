import io
p = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
old = """            if session.phase == .ready {
            startKeepAlive()
            scheduleSubscriptionEscalation()
        }
        if session.phase != .ready { escalationRunning = false }
"""
new = """            if session.phase == .ready {
                startKeepAlive()
                scheduleSubscriptionEscalation()
            } else {
                escalationRunning = false
            }
"""
assert old in s, "anchor missing"
io.open(p, "w", encoding="utf-8", newline="\n").write(s.replace(old, new, 1))
print("ok")
