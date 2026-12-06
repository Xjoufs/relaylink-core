//
//  最小宿主壳。
//
//  装配件、建通道、把库的 Effect 变成线上字节、把界面上的按钮接到状态机。
//  没有它就没有 IPA——framework 是装不进手机的。
//
import SwiftUI
import UIKit
import CoreLocation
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
        // 闭包挂在 accessory 上、又强持 handle：不断开就是一条活到进程结束的环，
        // 顺带把整条框架连接一起漏掉。
        accessory.onOutbound = nil
        accessory.onTrace = nil
        accessory.detach()
    }
}

@MainActor
final class InjectionModel: NSObject, ObservableObject {
    @Published private(set) var running = false
    /// 挂载进行中（扫参数可能要几百次框架调用，这期间也要能点停止）。
    @Published private(set) var attaching = false
    @Published private(set) var phase: String = "dormant"
    @Published private(set) var lines: [String] = []

    /// 注入目标。地图上点一下就能改；默认中山大学（距本机真实位置约 11.4 km，在 15 km 判据内）。
    @Published var target = Position(latitude: 23.099_353, longitude: 113.292_631, altitude: 12.0)

    func setTarget(_ coordinate: CLLocationCoordinate2D, label: String? = nil) {
        let next = Position(latitude: coordinate.latitude, longitude: coordinate.longitude, altitude: 12.0)
        target = next
        if let label { placeName = label }
        // 正在注入时改目标必须同步给合成器，否则地图动了、发出去的坐标还是旧的。
        if session.phase == .streaming {
            director.mode = .injecting(next)
        }
    }

    @Published var placeName: String = "中山大学（默认）"

    /// 起点默认读偏好（originLat/originLon）；没配过就直接从目标点开始，不做漂移。
    override init() {
        super.init()
        let defaults = UserDefaults.standard
        let lat = defaults.double(forKey: "originLat")
        let lon = defaults.double(forKey: "originLon")
        if lat != 0 || lon != 0 {
            origin = Position(latitude: lat, longitude: lon, altitude: 0)
        }
    }

    /// 漂移起点：宿主要在"配件当前位置"基础上判断位移，直接跳到几百公里外会被撤销订阅，
    /// 所以先从这里的起点出发，每拍推进 driftStepMeters。
    @Published var origin = Position(latitude: 0, longitude: 0, altitude: 0)
    private var drifting = false
    private var driftStepMeters: Double = 4_000

    private var session = Session()
    private var director = Director(mode: .passive)
    private var jitter = JitterSource()
    private var link: IAP2Link?
    private var handle: AccessoryHandle?
    private var attached = false

    /// 握手轮次与下次重试时刻：失败不能每拍都重来，否则就是无限 SYN。
    private var handshakeRounds = 0
    /// 认证通过却没有收到开始定位的次数：用来把"永远不订阅"收敛成一个终态。
    private var readyIdleNoted = false
    private var retryHandshakeAt: Date?
    private var reattachScheduled = false
    private var reattachRounds = 0
    /// 每次 start 一代；陈旧回调靠它识别自己已过期（跨线程，所以用加锁的小盒子）。
    private var generation = 0
    private let generationToken = GenerationToken()
    private var locationTicks = 0
    /// 这条链路上会话是否已经打开过（避免每拍都推一次 linkOpened）。
    private var openedForLink = false
    /// 挂起期间收到的开始定位请求：相位恢复后要补发，否则宿主以为已订阅。
    private var pendingLocationRequest = false
    /// 当前 receive 回调所属的代际；由 onMessage 闭包在投递时设置。
    private var guardGeneration: Int?
    private var linkWasEstablished = false
    private var authFailures = 0
    /// 进入当前 phase 的时刻：negotiating/authenticating 卡住要能超时。
    private var phaseEnteredAt = Date()
    /// 所有会阻塞的框架调用都排到这条串行队列，主线程只负责节拍与 UI。
    private let ioQueue = DispatchQueue(label: "com.xjoufs.relaylink.io")
    /// 回调在框架线程上触发，节拍在主 actor 上跑，用一个加锁的布尔传信。
    private let synced = SyncFlag()

    /// 认证用的私钥来源：签名在配件板子的安全芯片里做，App 只转发摘要。
    /// 地址可在界面上改（板子热点 192.168.4.1，或中继/云签名机）。
    @Published var backendHost: String = UserDefaults.standard.string(forKey: "backendHost") ?? "192.168.4.1" {
        didSet { UserDefaults.standard.set(backendHost, forKey: "backendHost"); resetBackend() }
    }
    @Published var backendPort: String = UserDefaults.standard.string(forKey: "backendPort") ?? "8765" {
        didSet { UserDefaults.standard.set(backendPort, forKey: "backendPort"); resetBackend() }
    }
    private var backend: SigningBackend?

    private func resetBackend() {
        backend = nil
    }

    private var signingBackend: SigningBackend? {
        if let backend { return backend }
        guard let port = UInt16(backendPort.trimmingCharacters(in: .whitespaces)), !backendHost.isEmpty else {
            AccessoryHandle.trace("签名服务器地址无效：\(backendHost):\(backendPort)")
            return nil
        }
        let made = RelaySigningBackend(channel: TCPSignatureChannel(host: backendHost, port: port))
        backend = made
        return made
    }
    private var ticker: Task<Void, Never>?
    private var screenAwake = false

    /// 前台常亮的唯一入口：UIKit 在进后台时会自行把 isIdleTimerDisabled 复位，
    /// 所以回到前台必须重新置一次（MapScreen 里监听 scenePhase 调用 rearmScreenAwake）。
    func setScreenAwake(_ on: Bool, force: Bool = false) {
        guard force || screenAwake != on else { return }
        screenAwake = on
        UIApplication.shared.isIdleTimerDisabled = on
    }

    /// 回到前台时补一次：系统进后台会把 isIdleTimerDisabled 自己复位，
    /// 而 screenAwake 还留着 true，所以这里必须强制写一遍。
    func rearmScreenAwake() {
        guard running else { return }
        setScreenAwake(true, force: true)
    }

    private func note(_ text: String) {
        // 同时写系统日志：真机上 UI 之外唯一的取证通道（pymobiledevice3 syslog live）。
        NSLog("[RelayLink] %@", text)
        // note 与 trace 分过家，结果排查时总要去拉两个文件；合成一条通道。
        AccessoryHandle.trace("note: \(text)")
        lines.append(text)
        if lines.count > 400 { lines.removeFirst(lines.count - 400) }
        // 再落一份到沙盒 Documents：`pymobiledevice3 apps pull` 可以直接取回，
        // 不依赖 syslog 是否抓得到。
        if let dir = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first {
            let url = dir.appendingPathComponent("diagnostic.txt")
            // 400 行：失败时要连类的方法清单一起带回来，20 行不够。
            let body = lines.joined(separator: "\n")
            try? body.write(to: url, atomically: true, encoding: .utf8)
        }
    }

    func start() async {
        guard !running, !attached else { return }
        attached = true
        attaching = true
        defer { attaching = false }
        generation += 1
        generationToken.value = generation
        let myGeneration = generation
        var pendingHandle: AccessoryHandle?
        do {
            // 先把这类的方法签名落到文件里再动手：万一下面的调用把进程打崩，
            // 诊断文件里仍然留着完整的 type encoding，不用再猜一次。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 200))
            let accessory = try VirtualAccessory()
            note("连接对象：\(accessory.connectionDescription)")
            let handle = AccessoryHandle(accessory)
            pendingHandle = handle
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
                // 只要收到合法 iAP2 帧，说明对端已经在跟我们说话了，同步阶段直接结束。
                if bytes.count >= 2, bytes[0] == 0xFF, bytes[1] == 0x5A {
                    if !synced.value { AccessoryHandle.trace("收到 iAP2 帧，同步完成") }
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
                setScreenAwake(false)
                return
            }
            note("建端点返回：\(endpointID)")
            self.handle = handle
            running = true
            note("配件已挂载：\(accessory.connectionIdentifier)")
            // 保活必须从这一刻开始，而不是等认证通过：用户点完按钮就切地图，
            // 取证书/取签名会落在后台，没有保活进程会在两秒内被挂起，0xAA03 永远发不出去。
            BackgroundAudioKeepAlive.shared.start { [weak self] line in self?.note(line) }
            // 类已经 dlopen 进来了，这时再摊方法表才有内容。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 400))
            phase = session.phase.rawValue
            startTicker()
            setScreenAwake(true)
            startExperimentWindow()
        // 会话建立后手机一自动锁屏，进程被挂起，iAP2 链路与定位流一起断。
        // 这是工具类 App 的常规做法：前台时保持屏幕常亮。
        UIApplication.shared.isIdleTimerDisabled = true
        } catch {
            // 失败路径同样要拆：init 里已经向框架登记过连接，不拆就会一次次累积。
            pendingHandle?.detach()
            attached = false
            note("挂载失败：\(error)")
            note(VirtualAccessory.methodCensus())
            running = false
            setScreenAwake(false)
        }
    }

    /// 单次实验窗口：从挂载成功起最多 150 秒，到点自动摘除。
    /// 这不是"省电"选项——是一个硬上限：定位消费者不会在你手机里过夜。
    /// 150 秒是因为"切到地图点定位"这段人工操作要花几十秒，60 秒会被吃掉大半。
    private func startExperimentWindow() {
        // 重挂会再次调用 start()：同一轮实验不能因为重挂就把窗口重置成满额，
        // 否则 5 次重挂最坏能拖到十几分钟，与"绝不过夜"的初衷相反。
        if experimentDeadline == nil {
            experimentDeadline = Date().addingTimeInterval(TimeInterval(experimentWindowSeconds))
        }
        guard let deadline = experimentDeadline else { return }
        experimentTask?.cancel()
        experimentRemaining = max(0, Int(deadline.timeIntervalSinceNow.rounded(.up)))
        let myGeneration = generation
        experimentTask = Task { @MainActor [weak self] in
            while true {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let self, !Task.isCancelled, self.generation == myGeneration, self.running else { return }
                // 按死线算，而不是"每秒减一"：后台被挂起时 sleep 会跳拍，计数会落后于墙钟。
                let left = max(0, Int(deadline.timeIntervalSinceNow.rounded(.up)))
                self.experimentRemaining = left
                if left == 0 {
                    self.note("实验窗口 \(self.experimentWindowSeconds) 秒到点，自动摘除")
                    self.stop(userInitiated: true)
                    return
                }
            }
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
            // 带上投递时刻的代际：链路被重建/会话被停止之后才轮到执行的消息会被丢掉。
            let deliveredGeneration = self?.generationToken.value ?? -1
            Task { @MainActor in
                guard let self else { return }
                self.guardGeneration = deliveredGeneration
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

    /// 记录前后台相位切换：定位流突然断掉时，这是第一嫌疑，必须留时间戳。
    /// 前后台切换是"流突然停掉"的第一嫌疑，必须留证据。
    func noteScenePhase(_ phase: ScenePhase) {
        switch phase {
        case .active: note("前后台：进入前台")
        case .inactive: note("前后台：inactive")
        case .background: note("前后台：进入后台")
        @unknown default: note("前后台：未知状态")
        }
    }

    private let experimentWindowSeconds = 150
    private var experimentDeadline: Date?
    private var experimentTask: Task<Void, Never>?
    @Published private(set) var experimentRemaining = 0

    /// 拆掉当前挂载并重新挂一次。宿主对旧端点已经记成"复位"状态，原地重发 SYN 只会继续收 RST。
    private func scheduleReattach() {
        guard !reattachScheduled else { return }
        // 重挂能把被宿主复位的链路救回来，但必须有上限：否则就是"建连接→复位→再建"的死循环。
        reattachRounds += 1
        if reattachRounds > 4 {
            note("链路反复被复位，停止自动重试（已重挂 \(reattachRounds - 1) 次）；请点停止再重来")
            reattachScheduled = false
            stop()
            return
        }
        reattachScheduled = true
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
    }

    private func tick() {
        let now = Date()
        // 不再发 6 字节同步探测：对端的 iAP2 解析器会把这种裸字节当噪声，
        // 正确做法是我们自己先发 SYN 协商链路参数。
        if let link {
            switch link.phase {
            case .idle:
                AccessoryHandle.trace("同步完成，发起链路协商")
                link.startHandshake(now: now)
            case .failed, .reset:
                // 失败/RST 之后**不能**在同一条连接上重发 SYN：宿主会把新 SYN 一律回 RST。
                // 正确做法是拆掉端点与连接、重新挂一次，宿主才会给新端点干净的链路状态。
                let due = retryHandshakeAt.map { now >= $0 } ?? true
                if due, !reattachScheduled {
                    retryHandshakeAt = now.addingTimeInterval(3.0)
                    handshakeRounds += 1
                    if handshakeRounds > 6 {
                        if handshakeRounds == 7 {
                            note("链路反复被复位，已停止自动重试；请点停止再重来")
                        }
                    } else {
                        note("链路被复位，重新挂载（第 \(handshakeRounds) 次）")
                        scheduleReattach()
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

        // 中间态兜底：negotiating/authenticating 卡住要重来。
        // ready 不一样——认证已经过了，宿主可能过几十秒才来订阅（它要等系统里真的有人取定位），
        // 这时候把链路推倒重来只会让它永远拿不到首帧，所以 ready 只记一次日志、继续等。
        if session.phase == .ready {
            let idle = now.timeIntervalSince(phaseEnteredAt)
            if idle > 60, !readyIdleNoted {
                readyIdleNoted = true
                note("认证已通过，等了 60 秒宿主仍未订阅开始定位（0xFFFA）；保持挂载，不动链路")
            }
        }
        if session.phase == .negotiating || session.phase == .authenticating {
            if now.timeIntervalSince(phaseEnteredAt) > 15 {
                note("停在 \(session.phase.rawValue) 太久（宿主没有继续），重走识别")
                // 只发 linkLost 不 reset 的话，下面的 !openedForLink 永远是 false，
                // session 会永久停在 dormant 再也不重来。
                openedForLink = false
                applySession(event: .linkLost)
                link?.reset()
            }
        }

        emitLocationTick()
    }

    func stop(userInitiated: Bool = false) {
        // 自动重挂（userInitiated == false）只是换端点，必须把后台保活留着：
        // 后台里把它停掉，app 可能在 1.2 秒的重挂间隙被系统挂起，再也起不来。
        if userInitiated { BackgroundAudioKeepAlive.shared.stop() }
        if userInitiated { reattachRounds = 0 }
        // 新会话不能继承上一轮挂起的订阅请求：否则一进 ready 就伪造宿主订阅、直接开流，
        // 而 phase 一旦是 streaming，ready 的超时兜底就再也不会触发。
        pendingLocationRequest = false
        // 先让代际失效，再进行可能阻塞的拆除：否则旧回调会在拆除期间继续喂数据。
        generation += 1
        generationToken.value = generation
        ticker?.cancel()
        ticker = nil
        experimentTask?.cancel()
        experimentTask = nil
        experimentDeadline = nil
        experimentRemaining = 0
        setScreenAwake(false)
        reattachScheduled = false
        authFailures = 0
        linkWasEstablished = false
        readyIdleNoted = false
        guardGeneration = nil
        if let handle {
            // 拆除要打框架的同步调用，不能压在主线程上。
            ioQueue.async { handle.detach() }
        }
        handle = nil
        link = nil
        session = Session()
        director = Director(mode: .passive)
        running = false
        attached = false
        synced.clear()
        handshakeRounds = 0
        retryHandshakeAt = nil
        locationTicks = 0
        openedForLink = false
        phase = session.phase.rawValue
        note("已摘除")
    }

    // MARK: 收到 iAP2 控制消息

    private func receive(_ message: IAP2Message) {
        // 代际守卫：跨 stop()/重新 start() 的陈消息不能算到当前会话头上。
        if let guardGeneration, guardGeneration != generation { return }
        guardGeneration = nil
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
            let myGeneration = generation
            guard let backend = signingBackend else {
                note("没有可用的签名后端，直接拒绝认证")
                send(SessionMessage.authenticationFailed.rawValue, body: [0x01])
                failAuthentication(code: 0x01)
                return
            }
            note("向 \(backendHost):\(backendPort) 要证书…")
            Task { @MainActor [weak self] in
                guard let self else { return }
                do {
                    let chain = try await backend.certificate()
                    guard self.generation == myGeneration else { return }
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
            let myGeneration = generation
            let challenge = IAP2Payload.firstParameter(message.body) ?? message.body
            guard challenge.count == 32 else {
                note("挑战长度不对：\(challenge.count)")
                send(SessionMessage.authenticationFailed.rawValue, body: [0x03])
                failAuthentication(code: 0x03)
                return
            }
            Task { @MainActor [weak self] in
                guard let self else { return }
                guard let backend = self.signingBackend else {
                    self.note("没有可用的签名后端，拒绝挑战")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x02])
                    self.failAuthentication(code: 0x02)
                    return
                }
                do {
                    let signature = try await backend.sign(digest: challenge)
                    guard self.generation == myGeneration else { return }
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
            // 宿主发来开始定位后，如果第一拍不立刻给坐标，它会很快发 0xFFFC 撤销订阅
            // （实测 0xFFFA 与 0xFFFC 相隔 2 毫秒）。所以进来先同步补一拍，再补两拍。
            note("0xFFFA 参数 \(IAP2Payload.parse(message.body).map { $0.identifier })")
            applySession(event: .hostRequestedLocation)
            if session.phase == .streaming { emitLocationTick() }
            let burst = generation
            Task { @MainActor [weak self] in
                for delay in [200, 400] {
                    try? await Task.sleep(nanoseconds: UInt64(delay) * 1_000_000)
                    guard let self, self.generation == burst, self.session.phase == .streaming else { return }
                    self.emitLocationTick()
                }
            }

        case SessionMessage.stopLocation.rawValue:
            applySession(event: .hostWithdrewLocation)

        default:
            note("未处理的消息 0x\(String(format: "%04X", message.identifier))")
        }
    }

    private func applySession(event: Session.Event) {
        // 相位不对时宿主仍可能发 0xFFFA（例如刚从挂起恢复）。丢掉它等于让对方永远认为
        // 已经订阅过——所以先挂起，等相位回到 ready 时补一次。
        if event == .hostRequestedLocation, session.phase == .dormant || session.phase == .negotiating || session.phase == .authenticating {
            pendingLocationRequest = true
            note("收到开始定位请求，但当前在 \(session.phase.rawValue)，已记下待补")
            return
        }
        let before = session.phase
        for effect in session.handle(event) {
            if let payload = apply(effect) {
                send(SessionMessage.locationInformation.rawValue, body: payload)
            }
        }
        if session.phase != before {
            phaseEnteredAt = Date()
            note("阶段 \(before.rawValue) -> \(session.phase.rawValue)")
            // 成功进到 ready/streaming 就把失败计数清掉，否则历史失败会累加成"一失败就停"。
            if session.phase == .ready {
                note("已认证；请打开地图点定位，让系统向本配件要坐标")
                // 兜底：start() 幂等，保活其实在挂载成功那一刻就已启动。
                BackgroundAudioKeepAlive.shared.start { [weak self] line in self?.note(line) }
            }
        if session.phase == .streaming { readyIdleNoted = false }
            if session.phase == .ready || session.phase == .streaming { authFailures = 0 }
            // 只有真正谈成（ready/streaming）才算这一轮成功；在 negotiating 上清零会让
            // 下面的 5 轮上限永远达不到，退化成无限重试。
            if session.phase == .ready || session.phase == .streaming { handshakeRounds = 0 }
        }
        phase = session.phase.rawValue
        if pendingLocationRequest, session.phase == .ready {
            pendingLocationRequest = false
            note("补发开始定位请求")
            applySession(event: .hostRequestedLocation)
        }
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
        if drifting {
            let remaining = Self.meters(from: currentDrift, to: target)
            if remaining <= driftStepMeters {
                drifting = false
                currentDrift = target
            } else {
                currentDrift = Self.step(from: currentDrift, to: target, distance: driftStepMeters)
            }
            director.mode = .injecting(currentDrift)
        }
        let sentences = director.payload(at: Date(), jitter: &jitter)
        // 定位信息也必须是参数编码，裸 NMEA 文本宿主认不出来。
        send(SessionMessage.locationInformation.rawValue, body: IAP2Payload.location(sentences: sentences))
    }

    private var currentDrift = Position(latitude: 0, longitude: 0, altitude: 0)

    /// 两点间距离（米），用等距圆柱近似足够判断 15 km 这种量级。
    static func meters(from a: Position, to b: Position) -> Double {
        let dy = (b.latitude - a.latitude) * 111_320.0
        let dx = (b.longitude - a.longitude) * 111_320.0 * cos(a.latitude * .pi / 180)
        return (dx * dx + dy * dy).squareRoot()
    }

    /// 沿大圆方向推进一步，返回新的位置。
    static func step(from a: Position, to b: Position, distance: Double) -> Position {
        let total = Self.meters(from: a, to: b)
        guard total > 1 else { return b }
        let ratio = distance / total
        return Position(latitude: a.latitude + (b.latitude - a.latitude) * ratio,
                        longitude: a.longitude + (b.longitude - a.longitude) * ratio,
                        altitude: a.altitude + (b.altitude - a.altitude) * ratio)
    }

    /// Effect → 需要单独发出去的会话消息体（不含消息号前缀）。
    private func apply(_ effect: Session.Effect) -> [UInt8]? {
        switch effect {
        case .beginPositionFeed:
            let start = origin.latitude == 0 && origin.longitude == 0 ? target : origin
            let total = Self.meters(from: start, to: target)
            if total > 15_000 {
                // 超出宿主容忍范围：只能逐拍逼近，否则必然被撤销订阅。
                drifting = true
                currentDrift = start
                director.mode = .injecting(start)
                note("目标距本机 \(Int(total)) 米，超出 15 km；从起点逐拍逼近，每拍 \(Int(driftStepMeters)) 米")
            } else {
                // 15 km 内直接落到目标点（与参考实现一致：不做漂移）。
                drifting = false
                director.mode = .injecting(target)
                note("开始合成定位流：直接落到目标 \(String(format: "%.5f,%.5f", target.latitude, target.longitude))（距本机 \(Int(total)) 米）")
            }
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
            // 原地复位：换新对象会让入站帧继续喂给旧实例（接线是在创建时捕获的）。
            openedForLink = false
            linkWasEstablished = false
            link?.reset()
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
