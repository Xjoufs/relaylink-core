import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, why):
    global s
    assert s.count(old) == 1, why
    s = s.replace(old, new, 1)

# #4 detach 时断开闭包环
sub("""    func detach() {
        lock.lock()
        defer { lock.unlock() }
        accessory.detach()
    }""",
    """    func detach() {
        lock.lock()
        defer { lock.unlock() }
        // 闭包挂在 accessory 上、又强持 handle：不断开就是一条活到进程结束的环，
        // 顺带把整条框架连接一起漏掉。
        accessory.onOutbound = nil
        accessory.onTrace = nil
        accessory.detach()
    }""", "detach ring")

# #3 注入中改目标要同步给合成器
sub("""    func setTarget(_ coordinate: CLLocationCoordinate2D, label: String? = nil) {
        target = Position(latitude: coordinate.latitude, longitude: coordinate.longitude, altitude: 12.0)
        if let label { placeName = label }
    }""",
    """    func setTarget(_ coordinate: CLLocationCoordinate2D, label: String? = nil) {
        let next = Position(latitude: coordinate.latitude, longitude: coordinate.longitude, altitude: 12.0)
        target = next
        if let label { placeName = label }
        // 正在注入时改目标必须同步给合成器，否则地图动了、发出去的坐标还是旧的。
        if session.phase == .streaming {
            director.mode = .injecting(next)
        }
    }""", "setTarget live")

sub("""    @Published private(set) var running = false""",
    """    @Published private(set) var running = false
    /// 挂载进行中（扫参数可能要几百次框架调用，这期间也要能点停止）。
    @Published private(set) var attaching = false""", "attaching prop")

sub("""    private var openedForLink = false
    private var authFailures = 0""",
    """    private var openedForLink = false
    private var linkWasEstablished = false
    private var authFailures = 0
    /// 进入当前 phase 的时刻：negotiating/authenticating 卡住要能超时。
    private var phaseEnteredAt = Date()""", "phase clock")

sub("""        guard !running, !attached else { return }
        attached = true""",
    """        guard !running, !attached else { return }
        attached = true
        attaching = true
        defer { attaching = false }""", "attach flag")

sub("""        let myGeneration = generation
        do {""",
    """        let myGeneration = generation
        var pendingHandle: AccessoryHandle?
        do {""", "handle var")
sub("""            let handle = AccessoryHandle(accessory)
            let synced = self.synced""",
    """            let handle = AccessoryHandle(accessory)
            pendingHandle = handle
            let synced = self.synced""", "handle assign")
sub("""        } catch {
            attached = false
            note("挂载失败：\\(error)")""",
    """        } catch {
            // 失败路径同样要拆：init 里已经向框架登记过连接，不拆就会一次次累积。
            pendingHandle?.detach()
            attached = false
            note("挂载失败：\\(error)")""", "catch detach")

sub("""        case SessionMessage.certificateRequest.rawValue:
            // 宿主索要证书链：签名在板子里，证书也从板子取。
            Task { [weak self] in
                guard let self, let backend = self.signingBackend else { return }
                do {
                    let chain = try await backend.certificate()""",
    """        case SessionMessage.certificateRequest.rawValue:
            // 宿主索要证书链：签名在板子里，证书也从板子取。
            let myGeneration = generation
            Task { [weak self] in
                guard let self, let backend = self.signingBackend else { return }
                do {
                    let chain = try await backend.certificate()
                    guard self.generation == myGeneration else { return }""", "cert gen")

sub("""        case SessionMessage.challenge.rawValue:
            let challenge = IAP2Payload.firstParameter(message.body) ?? message.body""",
    """        case SessionMessage.challenge.rawValue:
            let myGeneration = generation
            let challenge = IAP2Payload.firstParameter(message.body) ?? message.body""", "challenge gen")

sub("""                    let signature = try await backend.sign(digest: challenge)
                    self.send(SessionMessage.challengeResponse.rawValue, body: IAP2Payload.parameter(0, signature))""",
    """                    let signature = try await backend.sign(digest: challenge)
                    guard self.generation == myGeneration else { return }
                    self.send(SessionMessage.challengeResponse.rawValue, body: IAP2Payload.parameter(0, signature))""", "sign gen")

sub("""        case .resetLink:
            note("重置链路")
            if let handle {
                link = makeLink(for: handle)
            }
            return nil""",
    """        case .resetLink:
            note("重置链路")
            // 原地复位：换新对象会让入站帧继续喂给旧实例（接线是在创建时捕获的）。
            openedForLink = false
            linkWasEstablished = false
            link?.reset()
            return nil""", "resetLink in place")

sub("""        ticker?.cancel()
        ticker = nil
        handle?.detach()
        handle = nil""",
    """        ticker?.cancel()
        ticker = nil
        if let handle {
            // 拆除要打框架的同步调用，不能压在主线程上。
            ioQueue.async { handle.detach() }
        }
        handle = nil""", "stop detach async")

sub("""        link?.tick(now: now)
        emitLocationTick()""",
    """        link?.tick(now: now)

        // #8 链路从 established 掉下来要告诉状态机，否则它停在 streaming，
        // 宿主重新发来的 0x1D00/0xAA05 全被当无关事件丢掉。
        if let link {
            if link.phase == .established {
                linkWasEstablished = true
            } else if linkWasEstablished {
                linkWasEstablished = false
                openedForLink = false
                applySession(event: .linkLost)
            }
        }

        // #9 停在中间态没有兜底的话，用户只能点停止；给一条超时退路。
        if session.phase == .negotiating || session.phase == .authenticating {
            if now.timeIntervalSince(phaseEnteredAt) > 15 {
                note("停在 \\(session.phase.rawValue) 超过 15 秒，重来")
                applySession(event: .linkLost)
                link?.reset()
            }
        }

        emitLocationTick()""", "tick linklost")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app r3 patched")
