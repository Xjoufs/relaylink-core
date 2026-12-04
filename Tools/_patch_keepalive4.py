# -*- coding: utf-8 -*-
"""第四轮：修 P0（后台作废会话）+ P1（代际基线、授权晚到、nudge、updating 镜像）。"""
import io

p = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()


def rep(old, new):
    global s
    assert old in s, "anchor missing: " + old[:70]
    s = s.replace(old, new, 1)


# 1) 去掉 keepAliveUpdating 镜像，startUpdatingLocation 幂等，永远直接调
rep('''    private var keepAliveReady = false
    private var keepAliveUpdating = false
''', '''    private var keepAliveReady = false
''')
rep('''        if !keepAliveUpdating {
            keepAlive.startUpdatingLocation()
            keepAliveUpdating = true
        }
''', '''        // startUpdatingLocation 本身幂等，不需要自己维护"是否在更新"的镜像标志。
        keepAlive.startUpdatingLocation()
''')
rep('''            self.keepAlive.desiredAccuracy = kCLLocationAccuracyBestForNavigation
            self.keepAlive.startUpdatingLocation()
            self.keepAliveUpdating = true
            AccessoryHandle.trace("keepalive: 精度档 nearest→navigation 后重订")
''', '''            self.keepAlive.desiredAccuracy = kCLLocationAccuracyBestForNavigation
            self.keepAlive.startUpdatingLocation()
            AccessoryHandle.trace("keepalive: 精度档 best→navigation 后重订")
''')
# nudge 对齐参考实现：先 best，再 0.15s 后 bestForNavigation，不 stop
rep('''        keepAlive.desiredAccuracy = kCLLocationAccuracyNearestTenMeters
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
''', '''        keepAlive.desiredAccuracy = kCLLocationAccuracyBest
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
''')

# 2) pulse：后台不作废会话（后台重建无效，会永久失去后台资格）
rep('''    private func pulseKeepAlive() {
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
''', '''    private func pulseKeepAlive() {
        guard keepAliveReady else { return }
        keepAlive.stopUpdatingLocation()
        // 后台会话只能在前后台都可用的情况下重建；一旦在后台作废就再也拿不回来，
        // 所以只有前台才做"作废 + 重建"，后台只重启更新。
        if isForeground {
            keepAliveSession?.invalidate()
            keepAliveSession = nil
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            guard let self, self.keepAliveReady else { return }
            self.configureKeepAlive()
            AccessoryHandle.trace("keepalive: 已脉冲重订（前台=\\(self.isForeground)）")
        }
    }
''')

# 3) stopKeepAlive 里去掉镜像字段
rep('''        keepAliveReady = false
        keepAliveUpdating = false
        keepAlive.stopUpdatingLocation()
''', '''        keepAliveReady = false
        keepAlive.stopUpdatingLocation()
''')
rep('''        keepAlive.delegate = nil
        keepAliveAskedAlways = false
    }
''', '''        keepAlive.delegate = nil
        keepAliveAskedAlways = false
        lastFixKey = ""
    }
''')
rep('''    private func stopKeepAlive() {
        escalationTask?.cancel()''', '''    private func stopKeepAlive() {
        escalationTask?.cancel()''')

# 4) 升级序列：未授权时不再直接放弃，而是等授权回调把它接回来
rep('''                guard self.keepAliveReady else {
                    AccessoryHandle.trace("订阅升级：定位订阅还没起来（可能未授权），不做升级")
                    return
                }
''', '''                guard self.keepAliveReady else {
                    // 授权弹窗还挂着时先不动链路：等 delegate 的授权回调把升级重新排上。
                    AccessoryHandle.trace("订阅升级：等用户允许定位后再继续")
                    return
                }
''')
rep('''            guard self.keepAliveReady, !self.escalationReconnected else { return }
''', '''            guard self.keepAliveReady, !self.escalationReconnected else {
                AccessoryHandle.trace("订阅升级：定位还没真正跑起来，跳过重挂")
                return
            }
''')

# 5) 授权回调里若已 ready 但升级没跑，补排一次
rep('''            if status == .authorizedWhenInUse || status == .authorizedAlways {
                self.configureKeepAlive()
            }
''', '''            if status == .authorizedWhenInUse || status == .authorizedAlways {
                self.configureKeepAlive()
                // 首装时用户点"允许"往往晚于升级序列的 1.5s 起点，这里把它接回来。
                if self.running, self.session.phase == .ready {
                    self.scheduleSubscriptionEscalation()
                }
            }
''')

# 6) 重挂：代际基线在 stop 之前取，Task 里先核对；自动重挂不再关掉保活
rep('''        reattachScheduled = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reattachScheduled = false }
            self.note("重新挂载：先摘除再挂上")
            self.stop(userInitiated: false)
            // stop() 自己会把代际加一，所以基准要取 stop 之后的值。
            let expected = self.generation
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            // 代际又变了 = 用户在这 1.2 秒里点过停止（或又排了别的重挂），这一轮作废。
            guard !Task.isCancelled, self.generation == expected, !self.running else { return }
            await self.start()
        }
''', '''        reattachScheduled = true
        let baseline = generation
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reattachScheduled = false }
            // 排完任务到任务真正开跑之间，用户可能已经点过停止。
            guard !Task.isCancelled, self.generation == baseline else { return }
            self.note("重新挂载：先摘除再挂上")
            // 自动重挂不能顺手把定位订阅关掉：后台里关掉就再也起不来了。
            self.stop(userInitiated: false)
            let expected = self.generation
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            guard !Task.isCancelled, self.generation == expected, !self.running else { return }
            await self.start()
        }
''')

# 7) stop()：自动重挂时保留保活；用户停止才彻底关
rep('''        setScreenAwake(false)
        stopKeepAlive()
        authFailures = 0
''', '''        setScreenAwake(false)
        // 只有用户主动停止才关掉定位订阅；自动重挂期间必须继续维持消费者身份。
        if userInitiated { stopKeepAlive() }
        reattachScheduled = false
        authFailures = 0
''')

# 8) 建链成功后把重挂计数复位
rep('''            if session.phase == .ready {
                startKeepAlive()
                scheduleSubscriptionEscalation()
''', '''            if session.phase == .ready {
                reattachRounds = 0
                startKeepAlive()
                scheduleSubscriptionEscalation()
''')

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched", len(s))
