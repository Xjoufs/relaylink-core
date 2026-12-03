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
    private let lock = NSLock()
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
        do {
            // 先把这类的方法签名落到文件里再动手：万一下面的调用把进程打崩，
            // 诊断文件里仍然留着完整的 type encoding，不用再猜一次。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 200))
            let accessory = try VirtualAccessory()
            note("连接对象：\(accessory.connectionDescription)")
            let handle = AccessoryHandle(accessory)
            let synced = self.synced
            let link = IAP2Link { bytes in handle.deliver(bytes) }
            link.onEvent = { line in AccessoryHandle.trace("link: \(line)") }
            link.onMessage = { message in
                Task { @MainActor in InjectionModel.handle(message: message, on: self) }
            }
            self.link = link
            // 宿主→配件方向：回调里把字节喂回链路层，并立刻应答链路同步请求。
            accessory.onOutbound = { payload in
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
            if due, probeAttempts < 3, let handle {
                probeAttempts += 1
                probeSentAt = now
                AccessoryHandle.trace("发同步探测 \(probeAttempts)/3")
                handle.deliver(Self.probeBytes)
            }
        } else if link?.phase == .idle || link?.phase == .failed {
            // 同步通了才谈链路参数：探测只说明对面在，SYN 才建立会话。
            AccessoryHandle.trace("同步完成，发起链路协商")
            link?.startHandshake(now: now)
        }
        link?.tick(now: now)
        emitLocationTick()
    }

    func stop() {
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
        phase = session.phase.rawValue
        note("已摘除")
    }

    // MARK: 收到 iAP2 控制消息

    static func handle(message: IAP2Message, on model: InjectionModel) {
        model.receive(message)
    }

    private func receive(_ message: IAP2Message) {
        let bodyHead = message.body.prefix(12).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
        AccessoryHandle.trace("消息 0x\(String(format: "%04X", message.identifier)) body=\(message.body.count)B \(bodyHead)")
        switch message.identifier {
        case SessionMessage.startIdentification.rawValue:
            // 宿主发起识别：我们交出识别信息（0x1D01）。
            let body = Array("RelayLink".utf8)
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
                    self.send(SessionMessage.certificate.rawValue, body: chain)
                    self.note("回证书 \(chain.count)B")
                } catch {
                    self.note("取证书失败：\(error)")
                }
            }

        case SessionMessage.challenge.rawValue:
            guard message.body.count == 32 else {
                note("挑战长度不对：\(message.body.count)")
                return
            }
            Task { [weak self] in
                guard let self, let backend = self.signingBackend else { return }
                do {
                    let signature = try await backend.sign(digest: message.body)
                    self.send(SessionMessage.challengeResponse.rawValue, body: signature)
                    self.note("回签名 \(signature.count)B")
                } catch {
                    self.note("签名失败：\(error)")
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
        guard let link else { return }
        note("发送 0x\(String(format: "%04X", identifier)) \(body.count)B")
        link.send(IAP2Message(identifier: identifier, body: body))
    }

    private func emitLocationTick() {
        guard session.phase == .streaming else { return }
        let sentences = director.payload(at: Date(), jitter: &jitter)
        send(SessionMessage.locationInformation.rawValue, body: Array(sentences.joined(separator: "\r\n").utf8))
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
            return Array(sentences.joined(separator: "\r\n").utf8)
        case .resetLink:
            note("重置链路")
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
