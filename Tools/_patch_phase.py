import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 阶段变化写进 trace：卡在哪个 phase 一眼可见
old = """        if session.phase != before {
            phaseEnteredAt = Date()"""
new = """        if session.phase != before {
            phaseEnteredAt = Date()
            note("阶段 \\(before.rawValue) -> \\(session.phase.rawValue)")"""
assert s.count(old) == 1, s.count(old)
s = s.replace(old, new)

# 2) 前台期间不要自动锁屏：锁屏即挂起，iAP2 会话会连同定位流一起断掉
old = """        startTicker()"""
new = """        startTicker()
        // 会话建立后手机一自动锁屏，进程被挂起，iAP2 链路与定位流一起断。
        // 这是工具类 App 的常规做法：前台时保持屏幕常亮。
        UIApplication.shared.isIdleTimerDisabled = true"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """        ticker?.cancel()
        ticker = nil"""
new = """        ticker?.cancel()
        ticker = nil
        UIApplication.shared.isIdleTimerDisabled = false"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
