import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 进入 ready 时开音频保活
old = """            if session.phase == .ready {
                note("已认证；请打开地图点定位，让系统向本配件要坐标")"""
assert old in s
new = """            if session.phase == .ready {
                note("已认证；请打开地图点定位，让系统向本配件要坐标")
                // 一认证通过就要活下来：用户切到地图的瞬间本 App 会进后台，
                // 没有音频保活会被挂起，定位流立刻断，宿主就把蓝点收回去。
                BackgroundAudioKeepAlive.shared.start { [weak self] line in self?.note(line) }"""
s = s.replace(old, new, 1)

# 2) 停止时关掉
old2 = """    func stop(userInitiated: Bool = false) {"""
assert old2 in s
s = s.replace(old2, """    func stop(userInitiated: Bool = false) {
        BackgroundAudioKeepAlive.shared.stop { [weak self] line in self?.note(line) }""", 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
