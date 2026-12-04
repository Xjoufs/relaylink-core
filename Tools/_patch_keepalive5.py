# -*- coding: utf-8 -*-
"""第五轮：修 P0（后台作废会话的两条调用路径）与 P1（计数复位、授权前台守卫）。"""
import io

a = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(a, encoding="utf-8").read()


def rep(old, new):
    global s
    assert old in s, "anchor missing: " + old[:70]
    s = s.replace(old, new, 1)


# P0-1：默认不再当作"用户主动停止"；自动路径（认证失败、重挂上限）不该关订阅
rep("    func stop(userInitiated: Bool = true) {", "    func stop(userInitiated: Bool = false) {")

# P0-2：后台不作废后台会话（一次性丢资格，且无人重建）
rep('''        keepAlive.stopUpdatingLocation()
        keepAliveSession?.invalidate()
        keepAliveSession = nil
        keepAlive.delegate = nil
''', '''        keepAlive.stopUpdatingLocation()
        // 后台里作废会话等于永久失去后台执行资格（系统不允许后台新建），只在前台作废。
        if isForeground {
            keepAliveSession?.invalidate()
            keepAliveSession = nil
        }
        keepAlive.delegate = nil
''')

# P1-1：统计复位会抵消重挂上限，删除进入 ready 时的 reattachRounds 复位
rep('''            if session.phase == .ready {
                reattachRounds = 0
                startKeepAlive()''', '''            if session.phase == .ready {
                startKeepAlive()''')

# P1-2：会话只在"已授权且前台"首次创建；后台不做首次创建
rep('''        // 后台活动会话必须先于 startUpdatingLocation 创建，且不以前台为前提：
        // 一旦在后台把会话作废又重建，重建出来的无效，之后就再也拿不到后台执行资格。
        if keepAliveSession == nil {
            keepAliveSession = CLBackgroundActivitySession()
        }
''', '''        // 后台活动会话要在 startUpdatingLocation 之前建好；但系统只认可"在活跃状态下创建"的会话，
        // 所以首次创建要求前台，之后靠 stopKeepAlive 只在前后台可用的时机作废。
        if keepAliveSession == nil, isForeground {
            keepAliveSession = CLBackgroundActivitySession()
        }
''')

# P1-3：授权请求也要求前台，后台请求会被静默丢弃
rep('''        if status == .notDetermined {
            keepAlive.requestWhenInUseAuthorization()
            AccessoryHandle.trace("keepalive: 首次请求定位授权")
            return
        }
''', '''        if status == .notDetermined {
            guard isForeground else {
                AccessoryHandle.trace("keepalive: 在后台，等回到前台再请求授权")
                return
            }
            keepAlive.requestWhenInUseAuthorization()
            AccessoryHandle.trace("keepalive: 首次请求定位授权")
            return
        }
''')

# P2：manager 不可 Sendable，进 Task 前先取值
rep('''        let stamp = Int(last.timestamp.timeIntervalSince1970)
        Task { @MainActor [weak self] in
''', '''        let stamp = Int(last.timestamp.timeIntervalSince1970)
        let accuracyAuth = manager.accuracyAuthorization
        Task { @MainActor [weak self] in
''')
rep('''            AccessoryHandle.trace("keepalive: fix 来源=\\(fromAccessory ? "配件" : "内部") 精度=\\(accuracy)m 精度档=\\(manager.accuracyAuthorization == .fullAccuracy ? "full" : "reduced")")
''', '''            AccessoryHandle.trace("keepalive: fix 来源=\\(fromAccessory ? "配件" : "内部") 精度=\\(accuracy)m 精度档=\\(accuracyAuth == .fullAccuracy ? "full" : "reduced")")
''')

io.open(a, "w", encoding="utf-8", newline="\n").write(s)
print("swift ok", len(s))

# 用户点"停止"显式传 true
m = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\MapScreen.swift"
t = io.open(m, encoding="utf-8").read()
assert "model.stop()" in t
t = t.replace("model.stop()", "model.stop(userInitiated: true)", 1)
io.open(m, "w", encoding="utf-8", newline="\n").write(t)
print("mapscreen ok")

# MapScreen 回前台时补一次保活启动（后台被跳过的那次）
t2 = t
old_scene = "if phase == .active {"
assert old_scene in t2
t2 = t2.replace(old_scene, "if phase == .active {\n                model.resumeKeepAliveIfNeeded()", 1)
io.open(m, "w", encoding="utf-8", newline="\n").write(t2)
print("scene ok")
