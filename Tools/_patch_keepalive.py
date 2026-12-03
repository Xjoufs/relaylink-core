import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 起一个真实的 CLLocationManager：既让 App 在后台不被挂起（挂起=链路断），
#    也让系统里有真实的"有人在取定位"，宿主才会去向配件订阅（0xFFFA）。
old = """    /// 拆掉当前挂载并重新挂一次。"""
new = """    /// 只为"活着 + 有定位请求"而存在：不消费坐标，读到的值直接丢掉。
    /// 没有它，App 一进后台就被挂起，iAP2 链路随之断掉，宿主永远不会来订阅。
    private let keepAlive = CLLocationManager()
    private var keepAliveReady = false

    private func startKeepAlive() {
        guard !keepAliveReady else { return }
        keepAliveReady = true
        keepAlive.delegate = self
        if keepAlive.authorizationStatus == .notDetermined {
            keepAlive.requestWhenInUseAuthorization()
        }
        keepAlive.allowsBackgroundLocationUpdates = true
        keepAlive.pausesLocationUpdatesAutomatically = false
        keepAlive.desiredAccuracy = kCLLocationAccuracyHundredMeters
        keepAlive.startUpdatingLocation()
        AccessoryHandle.trace("keepalive: 已开始请求系统定位（授权 \\(keepAlive.authorizationStatus.rawValue)）")
    }

    private func stopKeepAlive() {
        guard keepAliveReady else { return }
        keepAliveReady = false
        keepAlive.stopUpdatingLocation()
        keepAlive.delegate = nil
    }

    /// 拆掉当前挂载并重新挂一次。"""
assert s.count(old) == 1, "scheduleReattach 注释没匹配"
s = s.replace(old, new)

# 2) ready 之后开 keepalive（挂在"进 ready 那一步"）
old = """        if session.phase == .streaming { readyIdleNoted = false }"""
assert s.count(old) == 1
s = s.replace(old, """        if session.phase == .ready { startKeepAlive() }
        if session.phase == .streaming { readyIdleNoted = false }""")

# 3) stop 里关掉
old = """        setScreenAwake(false)
        stopKeepAlive()"""
if s.count(old) != 1:
    old = """        setScreenAwake(false)"""
    assert s.count(old) >= 1
    s = s.replace(old, """        setScreenAwake(false)
        stopKeepAlive()""", 1)

# 4) delegate 扩展
old = """struct RelayLinkApp: App {"""
new = """extension InjectionModel: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        // 只记日志，不消费坐标。
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        // 读到的真实坐标直接丢掉：这个 App 的目的是让系统持续有人取定位。
    }
}

struct RelayLinkApp: App {"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
