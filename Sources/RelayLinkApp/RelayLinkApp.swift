//
//  最小宿主壳。
//
//  装配件、建通道、把库的 Effect 变成线上字节、把界面上的按钮接到状态机。
//  没有它就没有 IPA——framework 是装不进手机的。
//
import CoreLocation
import SwiftUI
import UIKit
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

    /// 注入目标。地图上点一下就能改；没选过时用上海兜底，免得流程缺参数。
    @Published var target = Position(latitude: 31.230_400, longitude: 121.473_700, altitude: 12.0)

    func setTarget(_ coordinate: CLLocationCoordinate2D, label: String? = nil) {
        let next = Position(latitude: coordinate.latitude, longitude: coordinate.longitude, altitude: 12.0)
        target = next
        if let label { placeName = label }
        // 正在注入时改目标必须同步给合成器，否则地图动了、发出去的坐标还是旧的。
        if session.phase == .streaming {
            director.mode = .injecting(next)
        }
    }

    @Published var placeName: String = "上海（默认）"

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
            // 类已经 dlopen 进来了，这时再摊方法表才有内容。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 400))
            phase = session.phase.rawValue
            startTicker()
            setScreenAwake(true)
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

    /// 300 ms 一拍：推进同步探测、推进链路重传、在定位阶段发流。
    /// 只为"活着 + 有定位请求"而存在：不消费坐标，读到的值直接丢掉。
    /// 没有它，App 一进后台就被挂起，iAP2 链路随之断掉，宿主永远不会来订阅。
    private let keepAlive = CLLocationManager()
    private var keepAliveReady = false
    private var keepAliveSession: CLBackgroundActivitySession?
    private var keepAliveAskedAlways = false
    private var escalationTask: Task<Void, Never>?
    private var escalationReconnected = false
    private var lastFixKey = ""

    private var isForeground: Bool {
        UIApplication.shared.applicationState == .active
    }

    /// 导航级订阅：精度越高，系统越可能把定位请求交给外部配件，从而下发"开始定位"。
    /// delegate 必须在请求授权之前就挂上，否则用户点"允许"之后没有任何代码把订阅真正开起来。
    private func startKeepAlive() {
        keepAlive.delegate = self
        let status = keepAlive.authorizationStatus
        if status == .notDetermined {
            guard isForeground else {
                AccessoryHandle.trace("keepalive: 在后台，等回到前台再请求授权")
                return
            }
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
            AccessoryHandle.trace("keepalive: 未获授权（\(status.rawValue)），等用户允许")
            return
        }
        if status == .authorizedWhenInUse, !keepAliveAskedAlways, isForeground {
            keepAliveAskedAlways = true
            keepAlive.requestAlwaysAuthorization()
        }
        if keepAlive.accuracyAuthorization == .reducedAccuracy, isForeground {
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
            AccessoryHandle.trace("keepalive: 收到过定位 fix，来源=\(last.sourceInformation?.isProducedByAccessory == true ? "配件" : "内部")，精度=\(last.horizontalAccuracy)")
        }
        // 后台活动会话要在 startUpdatingLocation 之前建好；但系统只认可"在活跃状态下创建"的会话，
        // 所以首次创建要求前台，之后靠 stopKeepAlive 只在前后台可用的时机作废。
        if keepAliveSession == nil, isForeground {
            keepAliveSession = CLBackgroundActivitySession()
        }
        // startUpdatingLocation 本身幂等，不需要自己维护"是否在更新"的镜像标志。
        keepAlive.startUpdatingLocation()
        AccessoryHandle.trace("keepalive: 导航级订阅已开启（授权 \(status.rawValue)，精度档 \(keepAlive.accuracyAuthorization == .fullAccuracy ? "full" : "reduced")，后台会话 \(keepAliveSession != nil)）")
    }

    /// 第一级：只改精度档再重订，不 stop——停更新会让系统认为消费者归零，可能换来"停止定位"。
    private func nudgeKeepAlive() {
        guard keepAliveReady else { return }
        keepAlive.desiredAccuracy = kCLLocationAccuracyBest
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
            guard let self, self.keepAliveReady else { return }
            self.keepAlive.desiredAccuracy = kCLLocationAccuracyBestForNavigation
            self.keepAlive.startUpdatingLocation()
            AccessoryHandle.trace("keepalive: 精度档 best→navigation 后重订")
        }
    }

    /// 第二级：硬脉冲（停更新 + 作废后台会话 + 重新开始），强制系统重估供应方。
    private func pulseKeepAlive() {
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
            AccessoryHandle.trace("keepalive: 已脉冲重订（前台=\(self.isForeground)）")
        }
    }

    /// 回到前台时补一次：后台被跳过的授权请求、后台不能新建的后台会话，都在这里补上。
    func resumeKeepAliveIfNeeded() {
        guard running, session.phase == .ready || session.phase == .streaming else { return }
        startKeepAlive()
        if session.phase == .ready { scheduleSubscriptionEscalation() }
    }

    private func stopKeepAlive() {
        escalationTask?.cancel()
        escalationTask = nil
        escalationReconnected = false
        keepAliveReady = false
        keepAlive.stopUpdatingLocation()
        // 后台里作废会话等于永久失去后台执行资格（系统不允许后台新建），只在前台作废。
        if isForeground {
            keepAliveSession?.invalidate()
            keepAliveSession = nil
        }
        keepAlive.delegate = nil
        keepAliveAskedAlways = false
        lastFixKey = ""
    }

    /// 认证通过后仍等不到"开始定位"时的升级序列：两次提精度 → 一次硬脉冲 → 一次整段重挂。
    private func scheduleSubscriptionEscalation() {
        escalationTask?.cancel()
        escalationReconnected = false
        let myGeneration = generation
        escalationTask = Task { @MainActor [weak self] in
            for attempt in 1...3 {
                let delay: UInt64 = attempt == 1 ? 1_500_000_000 : 2_000_000_000
                try? await Task.sleep(nanoseconds: delay)
                guard let self, !Task.isCancelled,
                      self.generation == myGeneration,
                      self.running, self.session.phase == .ready else { return }
                guard self.keepAliveReady else {
                    // 授权弹窗还挂着时先不动链路：等 delegate 的授权回调把升级重新排上。
                    AccessoryHandle.trace("订阅升级：等用户允许定位后再继续")
                    return
                }
                AccessoryHandle.trace("订阅升级 \(attempt)/3（\(attempt < 3 ? "改精度档" : "硬脉冲")）")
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
            guard self.keepAliveReady, !self.escalationReconnected else {
                AccessoryHandle.trace("订阅升级：定位还没真正跑起来，跳过重挂")
                return
            }
            self.escalationReconnected = true
            // RST 之后不能在同一条连接上重发 SYN，必须整段拆掉重挂（这条路径已实测可用）。
            AccessoryHandle.trace("订阅升级：仍未订阅，重新挂载一次")
            self.scheduleReattach()
        }
    }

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
        if userInitiated { reattachRounds = 0 }
        // 新会话不能继承上一轮挂起的订阅请求：否则一进 ready 就伪造宿主订阅、直接开流，
        // 而 phase 一旦是 streaming，ready 的超时兜底就再也不会触发。
        pendingLocationRequest = false
        // 先让代际失效，再进行可能阻塞的拆除：否则旧回调会在拆除期间继续喂数据。
        generation += 1
        generationToken.value = generation
        ticker?.cancel()
        ticker = nil
        setScreenAwake(false)
        // 只有用户主动停止才关掉定位订阅；自动重挂期间必须继续维持消费者身份。
        if userInitiated { stopKeepAlive() }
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
            applySession(event: .hostRequestedLocation)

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
                startKeepAlive()
                scheduleSubscriptionEscalation()
            } else {
                escalationTask?.cancel()
                escalationTask = nil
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

extension InjectionModel: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        Task { @MainActor [weak self] in
            AccessoryHandle.trace("keepalive: 授权变化 -> \(status.rawValue)")
            // 用户刚点完"允许"，这里必须把订阅真正开起来，否则永远等不到开始定位。
            guard let self, self.running else { return }
            if status == .authorizedWhenInUse || status == .authorizedAlways {
                self.configureKeepAlive()
                // 首装时用户点"允许"往往晚于升级序列的 1.5s 起点，这里把它接回来。
                if self.running, self.session.phase == .ready {
                    self.scheduleSubscriptionEscalation()
                }
            }
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let last = locations.last else { return }
        let fromAccessory = last.sourceInformation?.isProducedByAccessory == true
        let accuracy = String(format: "%.0f", last.horizontalAccuracy)
        let stamp = Int(last.timestamp.timeIntervalSince1970)
        let accuracyAuth = manager.accuracyAuthorization
        Task { @MainActor [weak self] in
            guard let self else { return }
            // 导航级每秒好几个 fix，只在来源变化或每 30 秒记一次，别把主线程耗在写盘上。
            let key = "\(fromAccessory)/\(stamp / 30)"
            guard key != self.lastFixKey else { return }
            self.lastFixKey = key
            AccessoryHandle.trace("keepalive: fix 来源=\(fromAccessory ? "配件" : "内部") 精度=\(accuracy)m 精度档=\(accuracyAuth == .fullAccuracy ? "full" : "reduced")")
        }
        // 读到的真实坐标直接丢掉：这个 App 只是想持续有人取定位。
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        let text = error.localizedDescription
        Task { @MainActor in
            AccessoryHandle.trace("keepalive: 定位失败 \(text)")
        }
    }
}
