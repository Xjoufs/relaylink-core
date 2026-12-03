//
//  最小宿主壳。
//
//  装配件、建通道、把库的 Effect 变成线上字节、把界面上的按钮接到状态机。
//  没有它就没有 IPA——framework 是装不进手机的。
//
import CoreLocation
import SwiftUI
import RelayLink

@main
@MainActor
struct RelayLinkApp: App {
    @StateObject private var model = InjectionModel()

    var body: some Scene {
        WindowGroup {
            ContentView(model: model)
        }
    }
}

/// `VirtualAccessory` 是 ObjC 桥接对象，不是 Sendable；通道的写入回调是 @Sendable，
/// 所以在中间垫一层加锁的句柄，而不是把对象本身塞进闭包。
/// 跨线程代际号：回调先比一次，避免旧连接的回调污染新会话。
final class GenerationToken: @unchecked Sendable {
    private let lock = NSLock()
    private var storage = 0
    var value: Int {
        get {
            lock.lock(); defer { lock.unlock() }
            return storage
        }
        set {
            lock.lock(); defer { lock.unlock() }
            storage = newValue
        }
    }
}

/// 跨线程的一比特信号：框架回调里置位，主 actor 的节拍里读。
final class SyncFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var flag = false
    var value: Bool {
        lock.lock(); defer { lock.unlock() }
        return flag
    }
    func set() {
        lock.lock(); defer { lock.unlock() }
        flag = true
    }
    func clear() {
        lock.lock(); defer { lock.unlock() }
        flag = false
    }
}

final class AccessoryHandle: @unchecked Sendable {
    /// 递归锁：框架回调可能在 attach/deliver 的同一调用栈里再进来。
    private let lock = NSRecursiveLock()
    private let accessory: VirtualAccessory

    init(_ accessory: VirtualAccessory) {
        self.accessory = accessory
    }

    func deliver(_ bytes: [UInt8]) {
        lock.lock()
        defer { lock.unlock() }
        try? accessory.deliver(bytes)
    }

    /// 挂载放到后台线程做：XPC 的回复可能派回主队列，主线程阻塞等它就互等死。
    func attach() throws -> String {
        lock.lock()
        defer { lock.unlock() }
        return try accessory.attachEndpoint()
    }

    /// 进度落盘（后台线程可调）。诊断时用它看卡在第几次尝试上。
    static func trace(_ line: String) {
        traceLock.lock()
        defer { traceLock.unlock() }
        guard let dir = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first else { return }
        let url = dir.appendingPathComponent("trace.txt")
        let stamp = String(format: "%.3f ", Date().timeIntervalSince1970)
        if let data = (stamp + line + "\n").data(using: .utf8) {
            if let handle = try? FileHandle(forWritingTo: url) {
                handle.seekToEndOfFile()
                handle.write(data)
                try? handle.close()
            } else {
                try? data.write(to: url)
            }
        }
    }
    private static let traceLock = NSLock()

    func detach() {
        lock.lock()
        defer { lock.unlock() }
        accessory.detach()
    }
}

@MainActor
final class InjectionModel: ObservableObject {
    @Published private(set) var running = false
    @Published private(set) var phase: String = "dormant"
    @Published private(set) var lines: [String] = []

    /// 注入目标。地图上点一下就能改；没选过时用上海兜底，免得流程缺参数。
    @Published var target = Position(latitude: 31.230_400, longitude: 121.473_700, altitude: 12.0)

    func setTarget(_ coordinate: CLLocationCoordinate2D, label: String? = nil) {
        target = Position(latitude: coordinate.latitude, longitude: coordinate.longitude, altitude: 12.0)
        if let label { placeName = label }
    }

    @Published var placeName: String = "上海（默认）"

    private var session = Session()
    private var director = Director(mode: .passive)
    private var jitter = JitterSource()
    private var link: IAP2Link?
    private var handle: AccessoryHandle?
    private var attached = false

    /// 探测（链路同步）阶段的进度。EE 10 是同步包，收到任一侧的同步包就可以开始协商。
    private var probeSentAt: Date?
    private var probeAttempts = 0
    /// 握手轮次与下次重试时刻：失败不能每拍都重来，否则就是无限 SYN。
    private var handshakeRounds = 0
    private var retryHandshakeAt: Date?
    /// 每次 start 一代；陈旧回调靠它识别自己已过期（跨线程，所以用加锁的小盒子）。
    private var generation = 0
    private let generationToken = GenerationToken()
    private var locationTicks = 0
    /// 这条链路上会话是否已经打开过（避免每拍都推一次 linkOpened）。
    private var openedForLink = false
    private var authFailures = 0
    /// 所有会阻塞的框架调用都排到这条串行队列，主线程只负责节拍与 UI。
    private let ioQueue = DispatchQueue(label: "com.xjoufs.relaylink.io")
    /// 回调在框架线程上触发，节拍在主 actor 上跑，用一个加锁的布尔传信。
    private let synced = SyncFlag()
    private static let probeBytes: [UInt8] = [0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10]
    private static let syncRequest: [UInt8] = [0xFF, 0x55, 0x02, 0x00, 0xEE, 0x11]

    /// 认证用的私钥来源：签名在配件板子的安全芯片里做，App 只转发摘要。
    /// 板子默认热点地址 192.168.4.1:8765（HTTP 台架在 80，TCP 转发在 8765）。
    private lazy var signingBackend: SigningBackend? = RelaySigningBackend(
        channel: TCPSignatureChannel.benchEndpoint
    )
    private var ticker: Task<Void, Never>?

    private func note(_ text: String) {
        // 同时写系统日志：真机上 UI 之外唯一的取证通道（pymobiledevice3 syslog live）。
        NSLog("[RelayLink] %@", text)
        lines.append(text)
        if lines.count > 200 { lines.removeFirst(lines.count - 200) }
        // 再落一份到沙盒 Documents：`pymobiledevice3 apps pull` 可以直接取回，
        // 不依赖 syslog 是否抓得到。
        if let dir = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first {
            let url = dir.appendingPathComponent("diagnostic.txt")
            // 400 行：失败时要连类的方法清单一起带回来，20 行不够。
            let body = ([text] + lines.suffix(400)).joined(separator: "\n")
            try? body.write(to: url, atomically: true, encoding: .utf8)
        }
    }

    func start() async {
        guard !running, !attached else { return }
        attached = true
        generation += 1
        generationToken.value = generation
        let myGeneration = generation
        do {
            // 先把这类的方法签名落到文件里再动手：万一下面的调用把进程打崩，
            // 诊断文件里仍然留着完整的 type encoding，不用再猜一次。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 200))
            let accessory = try VirtualAccessory()
            note("连接对象：\(accessory.connectionDescription)")
            let handle = AccessoryHandle(accessory)
            let synced = self.synced
            let link = makeLink(for: handle)
            self.link = link
            // 宿主→配件方向：回调里把字节喂回链路层，并立刻应答链路同步请求。
            let token = generationToken
            accessory.onOutbound = { payload in
                guard token.value == myGeneration else { return }
                let bytes = [UInt8](payload)
                let head = bytes.prefix(16).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
                AccessoryHandle.trace("inbound \(bytes.count)B: \(head)")
                if bytes.count >= 6, Array(bytes.prefix(5)) == [0xFF, 0x55, 0x02, 0x00, 0xEE] {
                    if bytes[5] == 0x11 {
                        AccessoryHandle.trace("回链路同步 EE 10")
                        handle.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])
                    }
                    // 任何一侧的同步包都说明链路通了，可以进入协商。
                    synced.set()
                }
                link.feed(bytes)
            }
            accessory.onTrace = { line in AccessoryHandle.trace(line) }
            note("开始建端点…")
            let endpointID = try await Task.detached { [handle] in try handle.attach() }.value
            // await 期间可能被 stop()：代际变了就把刚建好的东西拆掉，绝不接回模型。
            guard generationToken.value == myGeneration else {
                note("挂载过程中被停止，已丢弃这次结果")
                handle.detach()
                return
            }
            note("建端点返回：\(endpointID)")
            self.handle = handle
            running = true
            note("配件已挂载：\(accessory.connectionIdentifier)")
            // 类已经 dlopen 进来了，这时再摊方法表才有内容。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 400))
            phase = session.phase.rawValue
            startTicker()
        } catch {
            attached = false
            note("挂载失败：\(error)")
            note(VirtualAccessory.methodCensus())
            running = false
        }
    }

    /// 造一条链路层：写入走串行队列，消息回到主 actor。
    private func makeLink(for handle: AccessoryHandle) -> IAP2Link {
        // 只捕获队列与 handle，不捕获 self：这个闭包不是 MainActor 隔离的。
        let queue = ioQueue
        let link = IAP2Link { bytes in
            // write 在链路层锁内被调用，绝不能在这里同步做 XPC。
            queue.async { handle.deliver(bytes) }
        }
        link.onEvent = { line in AccessoryHandle.trace("link: \(line)") }
        link.onMessage = { [weak self] message in
            Task { @MainActor in
                guard let self else { return }
                self.receive(message)
            }
        }
        openedForLink = false
        return link
    }

    private func startTicker() {
        ticker?.cancel()
        ticker = Task { [weak self] in
            while (try? await Task.sleep(for: .milliseconds(300))) != nil {
                guard let self else { break }
                self.tick()
            }
        }
    }

    /// 300 ms 一拍：推进同步探测、推进链路重传、在定位阶段发流。
    private func tick() {
        let now = Date()
        if !synced.value {
            let due = probeSentAt.map { now.timeIntervalSince($0) >= 1.2 } ?? true
            // 探测是链路同步的唯一入口，失败没有替代路径，所以一直发到有回应为止。
            if due, probeAttempts < 30, let handle {
                probeAttempts += 1
                probeSentAt = now
                if probeAttempts <= 3 || probeAttempts % 10 == 0 {
                    AccessoryHandle.trace("发同步探测 \(probeAttempts)")
                }
                handle.deliver(Self.probeBytes)
            }
        } else if let link {
            switch link.phase {
            case .idle:
                AccessoryHandle.trace("同步完成，发起链路协商")
                link.startHandshake(now: now)
            case .failed, .reset:
                // 失败/RST 之后要退避重来，而且轮次有上限：否则每拍都发 SYN，永远停不下来。
                let due = retryHandshakeAt.map { now >= $0 } ?? true
                if due {
                    if handshakeRounds >= 5 {
                        if handshakeRounds == 5 {
                            handshakeRounds += 1
                            note("链路协商连续失败，已停止重试；请点停止再重来")
                        }
                    } else {
                        handshakeRounds += 1
                        retryHandshakeAt = now.addingTimeInterval(2.0)
                        openedForLink = false
                        AccessoryHandle.trace("链路 \(link.phase.rawValue)，第 \(handshakeRounds) 轮重来")
                        link.startHandshake(now: now)
                    }
                }
            case .synSent, .established:
                break
            }
            if link.phase == .established, session.phase == .dormant, !openedForLink {
                // 链路真正建立才算打开会话，而且只开一次。
                openedForLink = true
                applySession(event: .linkOpened)
            }
        }
        link?.tick(now: now)
        emitLocationTick()
    }

    func stop() {
        // 先让代际失效，再进行可能阻塞的拆除：否则旧回调会在拆除期间继续喂数据。
        generation += 1
        generationToken.value = generation
        ticker?.cancel()
        ticker = nil
        handle?.detach()
        handle = nil
        link = nil
        session = Session()
        director = Director(mode: .passive)
        running = false
        attached = false
        synced.clear()
        probeSentAt = nil
        probeAttempts = 0
        handshakeRounds = 0
        retryHandshakeAt = nil
        locationTicks = 0
        openedForLink = false
        phase = session.phase.rawValue
        note("已摘除")
    }

    // MARK: 收到 iAP2 控制消息

    static func handle(message: IAP2Message, on model: InjectionModel) {
        model.receive(message)
    }

    private func receive(_ message: IAP2Message) {
        if session.phase == .dormant, link?.phase == .established {
            openedForLink = true
            applySession(event: .linkOpened)
        }
        let bodyHead = message.body.prefix(12).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
        AccessoryHandle.trace("消息 0x\(String(format: "%04X", message.identifier)) body=\(message.body.count)B \(bodyHead)")
        switch message.identifier {
        case SessionMessage.startIdentification.rawValue:
            // 宿主发起识别：我们交出识别信息（0x1D01）。
            let body = IAP2Payload.identification()
            send(SessionMessage.identificationInformation.rawValue, body: body)
            note("回识别信息 \(body.count)B")

        case SessionMessage.identificationAccepted.rawValue:
            applySession(event: .identificationAccepted)

        case SessionMessage.identificationRejected.rawValue:
            applySession(event: .identificationRejected(code: message.body.first ?? 0))

        case SessionMessage.certificateRequest.rawValue:
            // 宿主索要证书链：签名在板子里，证书也从板子取。
            Task { [weak self] in
                guard let self, let backend = self.signingBackend else { return }
                do {
                    let chain = try await backend.certificate()
                    // 证书/签名也是参数：编号 0 + 数据，裸字节宿主认不出来。
                    self.send(SessionMessage.certificate.rawValue, body: IAP2Payload.parameter(0, chain))
                    self.note("回证书 \(chain.count)B")
                } catch {
                    self.note("取证书失败：\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x01])
                    self.failAuthentication(code: 0x01)
                }
            }

        case SessionMessage.challenge.rawValue:
            let challenge = IAP2Payload.firstParameter(message.body) ?? message.body
            guard challenge.count == 32 else {
                note("挑战长度不对：\(challenge.count)")
                send(SessionMessage.authenticationFailed.rawValue, body: [0x03])
                failAuthentication(code: 0x03)
                return
            }
            Task { [weak self] in
                guard let self, let backend = self.signingBackend else { return }
                do {
                    let signature = try await backend.sign(digest: challenge)
                    self.send(SessionMessage.challengeResponse.rawValue, body: IAP2Payload.parameter(0, signature))
                    self.note("回签名 \(signature.count)B")
                } catch {
                    self.note("签名失败：\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x02])
                    self.failAuthentication(code: 0x02)
                }
            }

        case SessionMessage.authenticationFailed.rawValue:
            applySession(event: .authenticationFailed(code: message.body.first ?? 0))

        case SessionMessage.authenticationSucceeded.rawValue:
            applySession(event: .authenticationSucceeded)

        case SessionMessage.startLocation.rawValue:
            applySession(event: .hostRequestedLocation)

        case SessionMessage.stopLocation.rawValue:
            applySession(event: .hostWithdrewLocation)

        default:
            note("未处理的消息 0x\(String(format: "%04X", message.identifier))")
        }
    }

    private func applySession(event: Session.Event) {
        for effect in session.handle(event) {
            if let payload = apply(effect) {
                send(SessionMessage.locationInformation.rawValue, body: payload)
            }
        }
        phase = session.phase.rawValue
    }

    private func send(_ identifier: UInt16, body: [UInt8]) {
        guard let link else {
            note("链路对象不在，0x\(String(format: "%04X", identifier)) 丢弃")
            return
        }
        // 定位流每 300ms 一条，不能每条都写盘。
        if identifier == SessionMessage.locationInformation.rawValue {
            locationTicks += 1
            if locationTicks % 20 == 1 {
                note("定位流已发 \(locationTicks) 帧（\(body.count)B/帧）")
            }
        } else {
            note("发送 0x\(String(format: "%04X", identifier)) \(body.count)B")
        }
        // 写链路会同步走框架的 XPC，排到串行队列，别占主线程。
        ioQueue.async { link.send(IAP2Message(identifier: identifier, body: body)) }
    }

    /// 认证失败时本地也要跟着推进；连续失败太多次就停下，别和宿主互相重开。
    private func failAuthentication(code: UInt8) {
        authFailures += 1
        applySession(event: .authenticationFailed(code: code))
        if authFailures >= 3 {
            note("认证连续失败 \(authFailures) 次，停止重试")
            stop()
        }
    }

    private func emitLocationTick() {
        guard session.phase == .streaming else { return }
        let sentences = director.payload(at: Date(), jitter: &jitter)
        // 定位信息也必须是参数编码，裸 NMEA 文本宿主认不出来。
        send(SessionMessage.locationInformation.rawValue, body: IAP2Payload.location(sentences: sentences))
    }

    /// Effect → 需要单独发出去的会话消息体（不含消息号前缀）。
    private func apply(_ effect: Session.Effect) -> [UInt8]? {
        switch effect {
        case .beginPositionFeed:
            director.mode = .injecting(target)
            note("开始合成定位流")
            return nil
        case .suspendPositionFeed:
            director.mode = .passive
            note("停止合成定位流")
            return nil
        case .degradeFixQuality:
            director.mode = .degraded
            note("定位质量降级")
            return nil
        case .emitVoidSentences:
            let sentences = director.payload(at: Date(), jitter: &jitter)
            note("发出空语句 \(sentences.count) 条")
            return IAP2Payload.location(sentences: sentences)
        case .resetLink:
            note("重置链路")
            if let handle {
                link = makeLink(for: handle)
            }
            return nil
        case .releaseAccessory:
            note("释放配件")
            return nil
        case .note(let text):
            note(text)
            return nil
        }
    }
}
