import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# ready 阶段不再"到点就推倒重来"：宿主可能十几秒后才订阅，推倒会让它永远等不到首帧。
old = """        // #9 停在中间态没有兜底的话，用户只能点停止；给一条超时退路。
        if session.phase == .negotiating || session.phase == .authenticating || session.phase == .ready {
            // ready 也算中间态：认证通过后宿主不订阅（不发 0xFFFA）是和"链路已死"无法区分的一种状态，
            // 不放超时就永远绿点亮着、一帧数据都不发。
            if now.timeIntervalSince(phaseEnteredAt) > (session.phase == .ready ? 10 : 15) {
                if session.phase == .ready {
                    // 认证通过但宿主不发 0xFFFA：这时配件在系统眼里"已认证"，
                    // 多挂几次会把手机上所有取定位的 App 一起拖住，所以最多试 3 次。
                    readyTimeouts += 1
                    if readyTimeouts >= 3 {
                        note("认证通过但宿主 \\(readyTimeouts) 次不订阅开始定位，已摘除并停止（避免拖住系统定位）")
                        stop()
                        return
                    }
                }
                note("停在 \\(session.phase.rawValue) 太久（宿主没有继续），重走识别")"""
new = """        // 中间态兜底：negotiating/authenticating 卡住要重来。
        // ready 不一样——认证已经过了，宿主可能过几十秒才来订阅（它要等系统里真的有人取定位），
        // 这时候把链路推倒重来只会让它永远拿不到首帧，所以 ready 只记一次日志、继续等。
        if session.phase == .ready {
            let idle = now.timeIntervalSince(phaseEnteredAt)
            if idle > 60, !readyIdleNoted {
                readyIdleNoted = true
                note("认证已通过，等了 60 秒宿主仍未订阅开始定位（0xFFFA）；保持挂载，不动链路")
            }
        }
        if session.phase == .negotiating || session.phase == .authenticating {
            if now.timeIntervalSince(phaseEnteredAt) > 15 {
                note("停在 \\(session.phase.rawValue) 太久（宿主没有继续），重走识别")"""
assert s.count(old) == 1, "中间态看门狗没匹配"
s = s.replace(old, new)

old = """    private var readyTimeouts = 0"""
new = """    private var readyIdleNoted = false"""
assert s.count(old) == 1
s = s.replace(old, new)

# 进 ready / 离开 ready 时复位日志标志
old = """        if session.phase == .streaming { readyTimeouts = 0 }"""
new = """        if session.phase == .streaming { readyIdleNoted = false }"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
