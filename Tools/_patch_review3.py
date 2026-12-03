import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 编译硬错：Session.Phase 没有 identifying
old = "session.phase == .dormant || session.phase == .negotiating || session.phase == .identifying"
new = "session.phase == .dormant || session.phase == .negotiating || session.phase == .authenticating"
assert s.count(old) == 1
s = s.replace(old, new)

# 2) 进后台时 UIKit 会把 isIdleTimerDisabled 复位，自己的标志仍是 true，
#    回前台的 guard 会把重设挡掉 -> 加 force
old = """    func setScreenAwake(_ on: Bool) {
        guard screenAwake != on else { return }
        screenAwake = on
        UIApplication.shared.isIdleTimerDisabled = on
    }

    /// 回到前台时补一次：只在会话仍在跑的时候。
    func rearmScreenAwake() {
        guard running else { return }
        setScreenAwake(true)
    }"""
new = """    func setScreenAwake(_ on: Bool, force: Bool = false) {
        guard force || screenAwake != on else { return }
        screenAwake = on
        UIApplication.shared.isIdleTimerDisabled = on
    }

    /// 回到前台时补一次：系统进后台会把 isIdleTimerDisabled 自己复位，
    /// 而 screenAwake 还留着 true，所以这里必须强制写一遍。
    func rearmScreenAwake() {
        guard running else { return }
        setScreenAwake(true, force: true)
    }"""
assert s.count(old) == 1
s = s.replace(old, new)

# 3) pendingLocationRequest 必须随会话一起清，否则新会话会凭空"被订阅"并开流
old = """    func stop() {"""
new = """    func stop() {
        // 新会话不能继承上一轮挂起的订阅请求：否则一进 ready 就伪造宿主订阅、直接开流，
        // 而 phase 一旦是 streaming，ready 的超时兜底就再也不会触发。
        pendingLocationRequest = false"""
assert s.count(old) == 1
s = s.replace(old, new)

# 4) 握手轮次不该在"进入 negotiating"时清零：每轮重试都会走一次 negotiating，
#    上限 5 就永远到不了，变成无限重试。
old = """            if session.phase == .negotiating { handshakeRounds = 0 }"""
new = """            // 只有真正谈成（ready/streaming）才算这一轮成功；在 negotiating 上清零会让
            // 下面的 5 轮上限永远达不到，退化成无限重试。
            if session.phase == .ready || session.phase == .streaming { handshakeRounds = 0 }"""
assert s.count(old) == 1
s = s.replace(old, new)

# 5) 顺带把两个跨会话残留清掉
old = """        setScreenAwake(false)"""
idx = s.index(old)  # stop() 里的那一处（第一个出现在 start 的早退分支）
# 逐个查看上下文，只在 stop() 内追加清理
import re
# 找到 stop() 方法体结束位置前的 ticker 清理处
old_stop = """        ticker?.cancel()
        ticker = nil
        setScreenAwake(false)"""
new_stop = """        ticker?.cancel()
        ticker = nil
        setScreenAwake(false)
        authFailures = 0
        linkWasEstablished = false"""
assert s.count(old_stop) == 1
s = s.replace(old_stop, new_stop)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
