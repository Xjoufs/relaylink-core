# -*- coding: utf-8 -*-
"""按两轮盲审的 P0/P1 重写保活与订阅升级，并接上可观测性。"""
import io

p = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# ---------- 1. 整块替换保活实现 ----------
start_marker = "    private let keepAlive = CLLocationManager()"
end_marker = "    /// 拆掉当前挂载并重新挂一次。"
i = s.index(start_marker)
j = s.index(end_marker)
assert i < j

block = '''    private let keepAlive = CLLocationManager()
    private var keepAliveReady = false
    private var keepAliveUpdating = false
    private var keepAliveSession: CLBackgroundActivitySession?
    private var keepAliveAskedAlways = false
    private var escalationTask: Task<Void, Never>?
    private var escalationRunning = false
    private var escalationReconnected = false

    private var isForeground: Bool {
        UIApplication.shared.applicationState == .active
    }

    /// 导航级订阅：精度越高，系统越可能把定位请求交给外部配件，从而下发"开始定位"。
    /// delegate 必须在请求授权之前就挂上，否则用户点"允许"之后没有任何代码把订阅真正开起来。
    private func startKeepAlive() {
        keepAlive.delegate = self
        let status = keepAlive.authorizationStatus
        if status == .notDetermined {
            keepAlive.requestWhenInUseAuthorization()
            AccessoryHandle.trace("keepalive: 首次请求定位授权")
            return
        }
        configureKeepAlive()
    }

    private func configureKeepAlive() {
        let status = keepAlive.authorizationStatus
        guard status == .authorizedWhenInUse || status == .authorizedAlways else {
            keepAliveReady = false
            AccessoryHandle.trace("keepalive: 未获授权（\\(status.rawValue)），等用户允许")
            return
        }
        if status == .authorizedWhenInUse, !keepAliveAskedAlways, isForeground {
            keepAliveAskedAlways = true
            keepAlive.requestAlwaysAuthorization()
        }
        if keepAlive.accuracyAuthorization == .reduced {
            keepAlive.requestTemporaryFullAccuracyAuthorization(withPurposeKey: "Navigation")
        }

        keepAliveReady = true
        keepAlive.delegate = self
        keepAlive.desiredAccuracy = kCLLocationAccuracyBestForNavigation
        keepAlive.allowsBackgroundLocationUpdates = true
        keepAlive.pausesLocationUpdatesAutomatically = false
        keepAlive.showsBackgroundLocationIndicator = true
        keepAlive.activityType = .otherNavigation
        if let last = keepAlive.location {
            AccessoryHandle.trace("keepalive: 收到过定位 fix，来源=\\(last.sourceInformation?.isProducedByAccessory == true ? "配件" : "内部")，精度=\\(last.horizontalAccuracy)")
        }
        if !keepAliveUpdating {
            keepAlive.startUpdatingLocation()
            keepAliveUpdating = true
        }
        // 后台会话只在"已授权且在前台"时创建，否则建出来的是无效会话，而且再也不会重建。
        if keepAliveSession == nil, isForeground {
            keepAliveSession = CLBackgroundActivitySession()
        }
        AccessoryHandle.trace("keepalive: 导航级订阅已开启（授权 \\(status.rawValue)，精度档 \\(keepAlive.accuracyAuthorization == .fullAccuracy ? "full" : "reduced")，后台会话 \\(keepAliveSession != nil)）")
    }

    /// 第一级：制造一次真实的精度档变化（先降后升），逼系统重估供应方。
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

    /// 第二级：硬脉冲（停更新 + 作废后台会话 + 重新开始），强制系统重估供应方。
    private func pulseKeepAlive() {
        guard keepAliveReady else { return }
        keepAlive.stopUpdatingLocation()
        keepAliveUpdating = false
        keepAliveSession?.invalidate()
        keepAliveSession = nil
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            guard let self, self.keepAliveReady else { return }
            self.configureKeepAlive()
            AccessoryHandle.trace("keepalive: 已脉冲重订")
        }
    }

    private func stopKeepAlive() {
        escalationTask?.cancel()
        escalationTask = nil
        escalationRunning = false
        escalationReconnected = false
        keepAliveReady = false
        keepAliveUpdating = false
        keepAlive.stopUpdatingLocation()
        keepAliveSession?.invalidate()
        keepAliveSession = nil
        keepAlive.delegate = nil
        keepAliveAskedAlways = false
    }

    /// 认证通过后仍等不到"开始定位"时的升级序列：两次提精度 → 一次硬脉冲 → 一次整段重挂。
    private func scheduleSubscriptionEscalation() {
        escalationTask?.cancel()
        escalationRunning = true
        escalationReconnected = false
        let myGeneration = generation
        escalationTask = Task { @MainActor [weak self] in
            for attempt in 1...3 {
                let delay: UInt64 = attempt == 1 ? 1_500_000_000 : 2_000_000_000
                try? await Task.sleep(nanoseconds: delay)
                guard let self, !Task.isCancelled,
                      self.generation == myGeneration,
                      self.running, self.session.phase == .ready else { return }
                AccessoryHandle.trace("订阅升级 \\(attempt)/3（\\(attempt < 3 ? "降档再升" : "硬脉冲")）")
                if attempt < 3 {
                    self.nudgeKeepAlive()
                } else {
                    self.pulseKeepAlive()
                }
            }
            try? await Task.sleep(nanoseconds: 2_500_000_000)
            guard let self, !Task.isCancelled,
                  self.generation == myGeneration,
                  self.running, self.session.phase == .ready else { return }
            if !self.escalationReconnected {
                self.escalationReconnected = true
                // RST 之后不能在同一条连接上重发 SYN，必须整段拆掉重挂（这条路径已实测可用）。
                AccessoryHandle.trace("订阅升级：仍未订阅，重新挂载一次")
                self.scheduleReattach()
            } else {
                AccessoryHandle.trace("订阅升级：重挂也没换来订阅，等用户手动刷新")
            }
        }
    }

'''
s = s[:i] + block + s[j:]

# ---------- 2. 删掉位置错误的 stopKeepAlive() ----------
bad = "                setScreenAwake(false)\n        stopKeepAlive()\n                return\n"
assert bad in s
s = s.replace(bad, "                setScreenAwake(false)\n                return\n", 1)

# ---------- 3. stop() 里真正停掉保活与升级任务 ----------
anchor = "        setScreenAwake(false)\n        authFailures = 0\n"
assert anchor in s
s = s.replace(anchor, "        setScreenAwake(false)\n        stopKeepAlive()\n        authFailures = 0\n", 1)

# ---------- 4. delegate 改成可观测 ----------
old_del = '''extension InjectionModel: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        // 只记日志，不消费坐标。
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        // 读到的真实坐标直接丢掉：这个 App 的目的是让系统持续有人取定位。
    }
}'''
assert old_del in s, "delegate 段未匹配"
new_del = '''extension InjectionModel: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        Task { @MainActor [weak self] in
            AccessoryHandle.trace("keepalive: 授权变化 -> \\(status.rawValue)")
            // 用户刚点完"允许"，这里必须把订阅真正开起来，否则永远等不到开始定位。
            guard let self, self.running else { return }
            if status == .authorizedWhenInUse || status == .authorizedAlways {
                self.configureKeepAlive()
            }
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let last = locations.last else { return }
        let fromAccessory = last.sourceInformation?.isProducedByAccessory == true
        let accuracy = String(format: "%.0f", last.horizontalAccuracy)
        Task { @MainActor in
            AccessoryHandle.trace("keepalive: fix 来源=\\(fromAccessory ? "配件" : "内部") 精度=\\(accuracy)m")
        }
        // 读到的真实坐标直接丢掉：这个 App 只是想持续有人取定位。
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        let text = error.localizedDescription
        Task { @MainActor in
            AccessoryHandle.trace("keepalive: 定位失败 \\(text)")
        }
    }
}'''
s = s.replace(old_del, new_del, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("swift patched", len(s))

# ---------- 5. Info.plist 临时全精度说明 ----------
q = r"E:\WLOC\cleanroom\project.yml"
y = io.open(q, encoding="utf-8").read()
key = "        NSLocationAlwaysAndWhenInUseUsageDescription: 后台保持定位订阅，用于对比注入的定位流与系统真实定位。\n"
assert key in y
add = ("        NSLocationTemporaryUsageDescriptionDictionary:\n"
       "          Navigation: 需要全精度定位以复现导航级订阅。\n")
if "NSLocationTemporaryUsageDescriptionDictionary" not in y:
    y = y.replace(key, key + add, 1)
    io.open(q, "w", encoding="utf-8", newline="\n").write(y)
    print("yml patched")
else:
    print("yml already has key")
