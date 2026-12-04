# -*- coding: utf-8 -*-
"""把保活从 hundredMeters 升级为导航级 + 后台会话 + 订阅升级策略（对齐参考实现）。"""
import io, re, sys

path = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
src = io.open(path, encoding="utf-8").read()

start = src.index("    private let keepAlive = CLLocationManager()")
end_marker = "        keepAlive.delegate = nil\n    }\n"
end = src.index(end_marker) + len(end_marker)

new_block = '''    private let keepAlive = CLLocationManager()
    private var keepAliveReady = false
    private var keepAliveUpdating = false
    private var keepAliveSession: Any?
    private var keepAliveAskedAlways = false
    private var escalationRunning = false
    private var escalationReconnected = false

    /// 导航级订阅：精度越高，系统越可能把定位请求交给外部配件，从而下发 0xFFFA。
    private func startKeepAlive(forceRestart: Bool = false) {
        if keepAlive.authorizationStatus == .notDetermined {
            keepAlive.requestWhenInUseAuthorization()
        } else if keepAlive.authorizationStatus == .authorizedWhenInUse, !keepAliveAskedAlways {
            keepAliveAskedAlways = true
            keepAlive.requestAlwaysAuthorization()
        }

        if forceRestart {
            keepAlive.stopUpdatingLocation()
            keepAliveUpdating = false
            if #available(iOS 17.0, *) {
                (keepAliveSession as? CLBackgroundActivitySession)?.invalidate()
            }
            keepAliveSession = nil
        }

        if #available(iOS 17.0, *), keepAliveSession == nil {
            keepAliveSession = CLBackgroundActivitySession()
        }

        let status = keepAlive.authorizationStatus
        guard status == .authorizedWhenInUse || status == .authorizedAlways else {
            keepAliveReady = true
            AccessoryHandle.trace("keepalive: 未获授权（\\(status.rawValue)），等用户允许")
            return
        }

        keepAliveReady = true
        keepAlive.delegate = self
        keepAlive.desiredAccuracy = kCLLocationAccuracyBest
        keepAlive.allowsBackgroundLocationUpdates = true
        keepAlive.pausesLocationUpdatesAutomatically = false
        keepAlive.showsBackgroundLocationIndicator = true
        keepAlive.activityType = .automotiveNavigation
        if !keepAliveUpdating {
            keepAlive.startUpdatingLocation()
            keepAliveUpdating = true
        }
        AccessoryHandle.trace("keepalive: 导航级定位已开启（授权 \\(status.rawValue)，后台会话 \\(keepAliveSession != nil)）")
    }

    /// 第一级：只提精度并重启更新，不打断已有消费者（避免触发 0xFFFC）。
    private func nudgeKeepAlive() {
        guard keepAliveReady else { return }
        keepAlive.desiredAccuracy = kCLLocationAccuracyBest
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
            guard let self, self.keepAliveReady else { return }
            self.keepAlive.desiredAccuracy = kCLLocationAccuracyBestForNavigation
            self.keepAlive.startUpdatingLocation()
            self.keepAliveUpdating = true
            AccessoryHandle.trace("keepalive: 已提精度到 navigation 并重订")
        }
    }

    /// 第二级：硬脉冲（停更新 + 作废后台会话 + 重新开始），强制系统重估供应方。
    private func pulseKeepAlive() {
        guard keepAliveReady else { return }
        keepAlive.stopUpdatingLocation()
        keepAliveUpdating = false
        if #available(iOS 17.0, *) {
            (keepAliveSession as? CLBackgroundActivitySession)?.invalidate()
        }
        keepAliveSession = nil
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            guard let self, self.keepAliveReady else { return }
            self.startKeepAlive(forceRestart: false)
            AccessoryHandle.trace("keepalive: 已脉冲重订")
        }
    }

    private func stopKeepAlive() {
        guard keepAliveReady || keepAliveUpdating else { return }
        keepAliveReady = false
        keepAliveUpdating = false
        keepAlive.stopUpdatingLocation()
        if #available(iOS 17.0, *) {
            (keepAliveSession as? CLBackgroundActivitySession)?.invalidate()
        }
        keepAliveSession = nil
        keepAlive.delegate = nil
    }

    /// 认证通过后仍等不到 0xFFFA 时的升级序列：两次提精度 → 一次硬脉冲 → 一次链路重连。
    private func scheduleSubscriptionEscalation() {
        guard !escalationRunning else { return }
        escalationRunning = true
        escalationReconnected = false
        Task { @MainActor [weak self] in
            for attempt in 1...3 {
                let delay: UInt64 = attempt == 1 ? 1_500_000_000 : 2_000_000_000
                try? await Task.sleep(nanoseconds: delay)
                guard let self, self.running, self.session.phase == .ready else {
                    self?.escalationRunning = false
                    return
                }
                if self.session.phase == .streaming { self.escalationRunning = false; return }
                AccessoryHandle.trace("订阅升级 \\(attempt)/3（\\(attempt < 3 ? "提精度" : "硬脉冲")）")
                if attempt < 3 {
                    self.nudgeKeepAlive()
                } else {
                    self.pulseKeepAlive()
                }
            }
            try? await Task.sleep(nanoseconds: 2_500_000_000)
            guard let self, self.running, self.session.phase == .ready else {
                self?.escalationRunning = false
                return
            }
            if !self.escalationReconnected {
                self.escalationReconnected = true
                AccessoryHandle.trace("订阅升级：仍未订阅，做一次链路重连")
                self.link?.reset()
            } else {
                AccessoryHandle.trace("订阅升级：重连也没换来订阅，等用户手动刷新")
            }
            self.escalationRunning = false
        }
    }
'''

src = src[:start] + new_block + src[end:]

# ready 分支：起保活并且只跑一次升级序列
old = "        if session.phase == .ready { startKeepAlive() }"
assert old in src, "未找到 ready 分支"
new = ("        if session.phase == .ready {\n"
       "            startKeepAlive()\n"
       "            scheduleSubscriptionEscalation()\n"
       "        }\n"
       "        if session.phase != .ready { escalationRunning = false }")
src = src.replace(old, new, 1)

io.open(path, "w", encoding="utf-8", newline="\n").write(src)
print("patched", len(src))
