import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) .ready 也要有看门狗：宿主认证完却不下发 0xFFFA 时，不能静默空转
old = """        if session.phase == .negotiating || session.phase == .authenticating {
            if now.timeIntervalSince(phaseEnteredAt) > 15 {"""
new = """        if session.phase == .negotiating || session.phase == .authenticating || session.phase == .ready {
            // ready 也算中间态：认证通过后宿主不订阅（不发 0xFFFA）是和"链路已死"无法区分的一种状态，
            // 不放超时就永远绿点亮着、一帧数据都不发。
            if now.timeIntervalSince(phaseEnteredAt) > (session.phase == .ready ? 10 : 15) {"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """                note("停在 \\(session.phase.rawValue) 超过 15 秒，重来")
                applySession(event: .linkLost)
                link?.reset()"""
new = """                note("停在 \\(session.phase.rawValue) 太久（宿主没有继续），重走识别")
                // 只发 linkLost 不 reset 的话，下面的 !openedForLink 永远是 false，
                // session 会永久停在 dormant 再也不重来。
                openedForLink = false
                applySession(event: .linkLost)
                link?.reset()"""
assert s.count(old) == 1
s = s.replace(old, new)

# 2) 后台/挂起期间到达的 0xFFFA 不能丢：先记下来，链路重新就绪后补发
old = """    private func receive(_ message: IAP2Message) {"""
new = """    private func receive(_ message: IAP2Message) {
        // 代际守卫：跨 stop()/重新 start() 的陈消息不能算到当前会话头上。
        if let guardGeneration, guardGeneration != generation { return }"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """    private func applySession(event: Session.Event) {
        let before = session.phase"""
new = """    private func applySession(event: Session.Event) {
        // 相位不对时宿主仍可能发 0xFFFA（例如刚从挂起恢复）。丢掉它等于让对方永远认为
        // 已经订阅过——所以先挂起，等相位回到 ready 时补一次。
        if event == .hostRequestedLocation, session.phase == .dormant || session.phase == .negotiating || session.phase == .identifying {
            pendingLocationRequest = true
            note("收到开始定位请求，但当前在 \\(session.phase.rawValue)，已记下待补")
            return
        }
        let before = session.phase"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """        phase = session.phase.rawValue"""
new = """        phase = session.phase.rawValue
        if pendingLocationRequest, session.phase == .ready {
            pendingLocationRequest = false
            note("补发开始定位请求")
            applySession(event: .hostRequestedLocation)
        }"""
# applySession 里出现 3 次 phase = session.phase.rawValue，只替换第一个（本方法内）
idx = s.index(old)
s = s[:idx] + new + s[idx + len(old):]

# 3) 状态字段
old = """    private var openedForLink = false"""
new = """    private var openedForLink = false
    /// 挂起期间收到的开始定位请求：相位恢复后要补发，否则宿主以为已订阅。
    private var pendingLocationRequest = false
    /// 当前 receive 回调所属的代际；由 onMessage 闭包在投递时设置。
    private var guardGeneration: Int?"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
