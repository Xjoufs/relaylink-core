import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, why):
    global s
    assert s.count(old) == 1, why
    s = s.replace(old, new, 1)

# 1) 递归锁：框架回调可能在同一调用栈里再次进 deliver
sub("""final class AccessoryHandle: @unchecked Sendable {
    private let lock = NSLock()""",
    """final class AccessoryHandle: @unchecked Sendable {
    /// 递归锁：框架回调可能在 attach/deliver 的同一调用栈里再进来。
    private let lock = NSRecursiveLock()""", "recursive lock")

# 2) 模型状态：链路开启标志 + 串行 IO 队列 + 认证失败计数
sub("""    private let generationToken = GenerationToken()
    private var locationTicks = 0""",
    """    private let generationToken = GenerationToken()
    private var locationTicks = 0
    /// 这条链路上会话是否已经打开过（避免每拍都推一次 linkOpened）。
    private var openedForLink = false
    private var authFailures = 0
    /// 所有会阻塞的框架调用都排到这条串行队列，主线程只负责节拍与 UI。
    private let ioQueue = DispatchQueue(label: "com.xjoufs.relaylink.io")""", "model state")

# 3) start：代际先记，await 后校验；link 构造抽成方法
sub("""    func start() async {
        guard !running, !attached else { return }
        attached = true
        generation += 1
        generationToken.value = generation
        do {""",
    """    func start() async {
        guard !running, !attached else { return }
        attached = true
        generation += 1
        generationToken.value = generation
        let myGeneration = generation
        do {""", "start gen")

sub("""            let handle = AccessoryHandle(accessory)
            let synced = self.synced
            let link = IAP2Link { bytes in handle.deliver(bytes) }
            link.onEvent = { line in AccessoryHandle.trace("link: \\(line)") }
            link.onMessage = { message in
                Task { @MainActor in InjectionModel.handle(message: message, on: self) }
            }
            self.link = link""",
    """            let handle = AccessoryHandle(accessory)
            let synced = self.synced
            let link = makeLink(for: handle)
            self.link = link""", "make link")

sub("""            let myGeneration = generation
            let token = generationToken
            accessory.onOutbound = { payload in""",
    """            let token = generationToken
            accessory.onOutbound = { payload in""", "outbound gen")

sub("""            let endpointID = try await Task.detached { [handle] in try handle.attach() }.value
            note("建端点返回：\\(endpointID)")
            self.handle = handle""",
    """            let endpointID = try await Task.detached { [handle] in try handle.attach() }.value
            // await 期间可能被 stop()：代际变了就把刚建好的东西拆掉，绝不接回模型。
            guard generationToken.value == myGeneration else {
                note("挂载过程中被停止，已丢弃这次结果")
                handle.detach()
                return
            }
            note("建端点返回：\\(endpointID)")
            self.handle = handle""", "await gen check")

# 4) makeLink + 重置链路
sub("""    private func startTicker() {""",
    """    /// 造一条链路层：写入走串行队列，消息回到主 actor。
    private func makeLink(for handle: AccessoryHandle) -> IAP2Link {
        let link = IAP2Link { bytes in
            // write 在链路层锁内被调用，绝不能在这里同步做 XPC。
            self.ioQueue.async { handle.deliver(bytes) }
        }
        link.onEvent = { line in AccessoryHandle.trace("link: \\(line)") }
        link.onMessage = { [weak self] message in
            Task { @MainActor in
                guard let self else { return }
                self.receive(message)
            }
        }
        openedForLink = false
        return link
    }

    private func startTicker() {""", "makeLink")

# 5) tick：打开会话用标志位；重试路径清标志
sub("""            if link.phase == .established, session.phase == .dormant {
                // 链路真正建立才算打开会话：这一步以前漏了，状态机永远停在 dormant。
                applySession(event: .linkOpened)
            }""",
    """            if link.phase == .established, session.phase == .dormant, !openedForLink {
                // 链路真正建立才算打开会话，而且只开一次。
                openedForLink = true
                applySession(event: .linkOpened)
            }""", "tick open")

sub("""                        handshakeRounds += 1
                        retryHandshakeAt = now.addingTimeInterval(2.0)""",
    """                        handshakeRounds += 1
                        retryHandshakeAt = now.addingTimeInterval(2.0)
                        openedForLink = false""", "retry flag")

sub("""                link.startHandshake(now: now)
            case .failed, .reset:""",
    """                link.startHandshake(now: now)
            case .failed, .reset:""", "noop")

# 6) stop：代际立刻失效，再拆东西
sub("""    func stop() {
        ticker?.cancel()
        ticker = nil
        handle?.detach()""",
    """    func stop() {
        // 先让代际失效，再进行可能阻塞的拆除：否则旧回调会在拆除期间继续喂数据。
        generation += 1
        generationToken.value = generation
        ticker?.cancel()
        ticker = nil
        handle?.detach()""", "stop gen")

sub("""        locationTicks = 0
        generation += 1
        generationToken.value = generation
        phase = session.phase.rawValue
        note("已摘除")""",
    """        locationTicks = 0
        openedForLink = false
        phase = session.phase.rawValue
        note("已摘除")""", "stop tail")

# 7) receive：先补 linkOpened，避免宿主的 0x1D02 落在 dormant 上被丢掉
sub("""    private func receive(_ message: IAP2Message) {
        let bodyHead""",
    """    private func receive(_ message: IAP2Message) {
        if session.phase == .dormant, link?.phase == .established {
            openedForLink = true
            applySession(event: .linkOpened)
        }
        let bodyHead""", "receive open")

# 8) 认证失败：本地也要推进状态机，并按次数止损
sub("""                    self.note("取证书失败：\\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x01])""",
    """                    self.note("取证书失败：\\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x01])
                    self.failAuthentication(code: 0x01)""", "cert fail")
sub("""                    self.note("签名失败：\\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x02])""",
    """                    self.note("签名失败：\\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x02])
                    self.failAuthentication(code: 0x02)""", "sign fail")
sub("""                send(SessionMessage.authenticationFailed.rawValue, body: [0x03])
                return""",
    """                send(SessionMessage.authenticationFailed.rawValue, body: [0x03])
                failAuthentication(code: 0x03)
                return""", "len fail")

# 9) send：真正写链路排到 IO 队列
sub("""        link.send(IAP2Message(identifier: identifier, body: body))
    }""",
    """        // 写链路会同步走框架的 XPC，排到串行队列，别占主线程。
        ioQueue.async { link.send(IAP2Message(identifier: identifier, body: body)) }
    }

    /// 认证失败时本地也要跟着推进；连续失败太多次就停下，别和宿主互相重开。
    private func failAuthentication(code: UInt8) {
        authFailures += 1
        applySession(event: .authenticationFailed(code: code))
        if authFailures >= 3 {
            note("认证连续失败 \\(authFailures) 次，停止重试")
            stop()
        }
    }""", "send async")

# 10) resetLink 真的重置：换一条新链路
sub("""        case .resetLink:
            note("重置链路")
            return nil""",
    """        case .resetLink:
            note("重置链路")
            if let handle {
                link = makeLink(for: handle)
            }
            return nil""", "resetLink")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app patched")
