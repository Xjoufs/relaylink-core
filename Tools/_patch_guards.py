import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) ready 超时不再无限重来：3 次就彻底摘除并停手。
old = """                if session.phase == .ready {
                    readyTimeouts += 1
                    if readyTimeouts >= 5 {
                        note("认证通过但宿主连续 \\(readyTimeouts) 次不订阅开始定位，停止重试")
                        stop()
                        return
                    }
                }"""
new = """                if session.phase == .ready {
                    // 认证通过但宿主不发 0xFFFA：这时配件在系统眼里"已认证"，
                    // 多挂几次会把手机上所有取定位的 App 一起拖住，所以最多试 3 次。
                    readyTimeouts += 1
                    if readyTimeouts >= 3 {
                        note("认证通过但宿主 \\(readyTimeouts) 次不订阅开始定位，已摘除并停止（避免拖住系统定位）")
                        stop()
                        return
                    }
                }"""
assert s.count(old) == 1, "ready 看门狗没匹配"
s = s.replace(old, new)

# 2) 重挂上限。计数不能在 stop() 里清零，否则每次重挂都归零 → 死循环。
old = """    private var reattachScheduled = false"""
new = """    private var reattachScheduled = false
    private var reattachRounds = 0"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """    private func scheduleReattach() {
        guard !reattachScheduled else { return }
        reattachScheduled = true"""
new = """    private func scheduleReattach() {
        guard !reattachScheduled else { return }
        // 重挂能把被宿主复位的链路救回来，但必须有上限：否则就是"建连接→复位→再建"的死循环。
        reattachRounds += 1
        if reattachRounds > 4 {
            note("链路反复被复位，停止自动重试（已重挂 \\(reattachRounds - 1) 次）；请点停止再重来")
            reattachScheduled = false
            stop()
            return
        }
        reattachScheduled = true"""
assert s.count(old) == 1
s = s.replace(old, new)

# 3) stop(userInitiated:) —— 自动重挂不清零计数，用户手动停止才清零。
old = """    func stop() {"""
new = """    func stop(userInitiated: Bool = true) {
        if userInitiated { reattachRounds = 0 }"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """            await self.stop()"""
new = """            await self.stop(userInitiated: false)"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
