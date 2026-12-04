# -*- coding: utf-8 -*-
"""第三轮：按复审意见修 P0（重挂被停止撤销）与后台会话/脉冲回归。"""
import io

p = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

def rep(old, new, count=1):
    global s
    assert old in s, "anchor missing: " + old[:60]
    s = s.replace(old, new, count)

# ---- 1. 会话无条件创建、且先于 startUpdatingLocation；临时全精度只在���台请求 ----
rep('''        if keepAlive.accuracyAuthorization == .reduced {
            keepAlive.requestTemporaryFullAccuracyAuthorization(withPurposeKey: "Navigation")
        }
''', '''        if keepAlive.accuracyAuthorization == .reduced, isForeground {
            keepAlive.requestTemporaryFullAccuracyAuthorization(withPurposeKey: "Navigation")
        }
''')

rep('''        if !keepAliveUpdating {
            keepAlive.startUpdatingLocation()
            keepAliveUpdating = true
        }
        // 后台会话只在"已授权且在前台"时创建，否则建出来的是无效会话，而且再也不会重建。
        if keepAliveSession == nil, isForeground {
            keepAliveSession = CLBackgroundActivitySession()
        }
''', '''        // 后台活动会话必须先于 startUpdatingLocation 创建，且不以前台为前提：
        // 一旦在后台把会话作废又重建，重建出来的无效，之后就再也拿不到后台执行资格。
        if keepAliveSession == nil {
            keepAliveSession = CLBackgroundActivitySession()
        }
        if !keepAliveUpdating {
            keepAlive.startUpdatingLocation()
            keepAliveUpdating = true
        }
''')

# ---- 2. nudge 不再 stop（参考实现明确避免，避免 0xFFFC）----
rep('''    /// 第一级：制造一次真实的精度档变化（先降后升），逼系统重估供应方。
    private func nudgeKeepAlive() {
        guard keepAliveReady else { return }
        keepAlive.desiredAccuracy = kCLLocationAccuracyNearestTenMeters
        keepAlive.stopUpdatingLocation()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
            guard let self, self.keepAliveReady else { return }
            self.keepAlive.desiredAccuracy = kCLLocationAccuracyBestForNavigation
            self.keepAlive.startUpdatingLocation()
            self.keepAliveUpdating = true
            AccessoryHandle.trace("keepalive: 已降档再升到 navigation")
        }
    }
''', '''    /// 第一级：只改精度档再重订，不 stop——停更新会让系统认为消费者归零，可能换来"停止定位"。
    private func nudgeKeepAlive() {
        guard keepAliveReady else { return }
        keepAlive.desiredAccuracy = kCLLocationAccuracyNearestTenMeters
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
            guard let self, self.keepAliveReady else { return }
            self.keepAlive.desiredAccuracy = kCLLocationAccuracyBestForNavigation
            self.keepAlive.startUpdatingLocation()
            self.keepAliveUpdating = true
            AccessoryHandle.trace("keepalive: 精度档 nearest→navigation 后重订")
        }
    }
''')

# ---- 3. 升级序列：保活没起来就不动链路；去掉死状态 ----
rep('''    private func scheduleSubscriptionEscalation() {
        escalationTask?.cancel()
        escalationRunning = true
        escalationReconnected = false
''', '''    private func scheduleSubscriptionEscalation() {
        escalationTask?.cancel()
        escalationReconnected = false
''')

rep('''                AccessoryHandle.trace("订阅升级 \\(attempt)/3（\\(attempt < 3 ? "降档再升" : "硬脉冲")）")
                if attempt < 3 {
                    self.nudgeKeepAlive()
                } else {
                    self.pulseKeepAlive()
                }
''', '''                guard self.keepAliveReady else {
                    AccessoryHandle.trace("订阅升级：定位订阅还没起来（可能未授权），不做升级")
                    return
                }
                AccessoryHandle.trace("订阅升级 \\(attempt)/3（\\(attempt < 3 ? "改精度档" : "硬脉冲")）")
                if attempt < 3 {
                    self.nudgeKeepAlive()
                } else {
                    self.pulseKeepAlive()
                }
''')

rep('''            if !self.escalationReconnected {
                self.escalationReconnected = true
                // RST 之后不能在同一条连接上重发 SYN，必须整段拆掉重挂（这条路径已实测可用）。
                AccessoryHandle.trace("订阅升级：仍未订阅，重新挂载一次")
                self.scheduleReattach()
            } else {
                AccessoryHandle.trace("订阅升级：重挂也没换来订阅，等用户手动刷新")
            }
''', '''            guard self.keepAliveReady, !self.escalationReconnected else { return }
            self.escalationReconnected = true
            // RST 之后不能在同一条连接上重发 SYN，必须整段拆掉重挂（这条路径已实测可用）。
            AccessoryHandle.trace("订阅升级：仍未订阅，重新挂载一次")
            self.scheduleReattach()
''')

# ---- 4. stopKeepAlive 去掉已删除字段 ----
rep('''        escalationTask?.cancel()
        escalationTask = nil
        escalationRunning = false
        escalationReconnected = false
''', '''        escalationTask?.cancel()
        escalationTask = nil
        escalationReconnected = false
''')

rep('''    private var escalationTask: Task<Void, Never>?
    private var escalationRunning = false
    private var escalationReconnected = false
''', '''    private var escalationTask: Task<Void, Never>?
    private var escalationReconnected = false
''')

# ---- 5. applySession 里对 escalationRunning 的写入改成取消任务 ----
rep('''            if session.phase == .ready {
                startKeepAlive()
                scheduleSubscriptionEscalation()
            } else {
                escalationRunning = false
            }
''', '''            if session.phase == .ready {
                startKeepAlive()
                scheduleSubscriptionEscalation()
            } else {
                escalationTask?.cancel()
                escalationTask = nil
            }
''')

# ---- 6. 重挂任务必须认代际，否则会把用户刚点的停止撤销 ----
rep('''        reattachScheduled = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reattachScheduled = false }
            self.note("重新挂载：先摘除再挂上")
            await self.stop(userInitiated: false)
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            guard !self.running else { return }
            await self.start()
        }
''', '''        reattachScheduled = true
        let myGeneration = generation
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reattachScheduled = false }
            self.note("重新挂载：先摘除再挂上")
            self.stop(userInitiated: false)
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            // 代际变了说明用户在这 1.2 秒里点过停止（或又发生了别的重挂），这一轮作废。
            guard !Task.isCancelled, self.generation == myGeneration, !self.running else { return }
            await self.start()
        }
''')

# ---- 7. 定位回调限流，别每个 fix 都写盘 ----
rep('''    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let last = locations.last else { return }
        let fromAccessory = last.sourceInformation?.isProducedByAccessory == true
        let accuracy = String(format: "%.0f", last.horizontalAccuracy)
        Task { @MainActor in
            AccessoryHandle.trace("keepalive: fix 来源=\\(fromAccessory ? "配件" : "内部") 精度=\\(accuracy)m")
        }
        // 读到的真实坐标直接丢掉：这个 App 只是想持续有人取定位。
    }
''', '''    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let last = locations.last else { return }
        let fromAccessory = last.sourceInformation?.isProducedByAccessory == true
        let accuracy = String(format: "%.0f", last.horizontalAccuracy)
        let stamp = Int(last.timestamp.timeIntervalSince1970)
        Task { @MainActor [weak self] in
            guard let self else { return }
            // 导航级每秒好几个 fix，只在来源变化或每 30 秒记一次，别把主线程耗在写盘上。
            let key = "\\(fromAccessory)/\\(stamp / 30)"
            guard key != self.lastFixKey else { return }
            self.lastFixKey = key
            AccessoryHandle.trace("keepalive: fix 来源=\\(fromAccessory ? "配件" : "内部") 精度=\\(accuracy)m 精度档=\\(manager.accuracyAuthorization == .fullAccuracy ? "full" : "reduced")")
        }
        // 读到的真实坐标直接丢掉：这个 App 只是想持续有人取定位。
    }
''')

# ---- 8. 新字段 ----
rep('''    private var escalationTask: Task<Void, Never>?
    private var escalationReconnected = false
''', '''    private var escalationTask: Task<Void, Never>?
    private var escalationReconnected = false
    private var lastFixKey = ""
''')

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched", len(s))
