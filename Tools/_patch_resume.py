# -*- coding: utf-8 -*-
import io

m = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\MapScreen.swift"
t = io.open(m, encoding="utf-8").read()
old = """            if phase == .active {
                model.resumeKeepAliveIfNeeded() model.rearmScreenAwake() }
"""
new = """            if phase == .active {
                model.resumeKeepAliveIfNeeded()
                model.rearmScreenAwake()
            }
"""
assert old in t
io.open(m, "w", encoding="utf-8", newline="\n").write(t.replace(old, new, 1))

a = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(a, encoding="utf-8").read()
anchor = "    private func stopKeepAlive() {"
assert anchor in s
method = """    /// 回到前台时补一次：后台被跳过的授权请求、后台不能新建的后台会话，都在这里补上。
    func resumeKeepAliveIfNeeded() {
        guard running, session.phase == .ready || session.phase == .streaming else { return }
        startKeepAlive()
        if session.phase == .ready { scheduleSubscriptionEscalation() }
    }

"""
s = s.replace(anchor, method + anchor, 1)
io.open(a, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
