//
//  最小宿主壳。
//
//  它只做四件事：装配件、建通道、把库的 Effect 变成线上字节、把界面上的按钮接到状态机。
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
    private var channel: Channel?
    private var handle: AccessoryHandle?
    private var negotiationStarted = false
    /// 认证用的私钥来源：签名在配件板子的安全芯片里做，App 只转发摘要。
    /// 板子默认热点地址 192.168.4.1:8765（HTTP 台架在 80，TCP 转发在 8765）。
    private lazy var signingBackend: SigningBackend? = RelaySigningBackend(
        channel: TCPSignatureChannel.benchEndpoint
    )
    private var pump: Task<Void, Never>?
    private var ticker: Task<Void, Never>?

    private var reportedProbeFailure = false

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
        guard !running else { return }
        do {
            // 先把这类的方法签名落到文件里再动手：万一下面的调用把进程打崩，
            // 诊断文件里仍然留着完整的 type encoding，不用再猜一次。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 200))
            let accessory = try VirtualAccessory()
            note("连接对象：\(accessory.connectionDescription)")
            let handle = AccessoryHandle(accessory)
            let channel = Channel(profile: .capturePending, wiring: .init { bytes in
                handle.deliver(bytes)
            })
            // 宿主→配件方向：框架回调里把字节喂回会话。以前这截是断的，等于会话单向。
            accessory.onOutbound = { payload in
                let bytes = [UInt8](payload)
                let head = bytes.prefix(16).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
                AccessoryHandle.trace("inbound \(bytes.count)B: \(head)")
                // 宿主的链路同步请求（EE 11）要立刻回同步应答（EE 10），
                // 靠 ticker 的 400 ms 节奏回已经晚了，宿主会放弃这次会话。
                if bytes.count >= 6, Array(bytes.prefix(5)) == [0xFF, 0x55, 0x02, 0x00, 0xEE], bytes[5] == 0x11 {
                    AccessoryHandle.trace("回链路同步 EE 10")
                    handle.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])
                }
                Task { _ = await channel.ingest(bytes) }
            }
            accessory.onTrace = { line in AccessoryHandle.trace(line) }
            note("开始建端点…")
            let endpointID = try await Task.detached { [handle] in try handle.attach() }.value
            note("建端点返回：\(endpointID)")
            self.handle = handle
            self.channel = channel
            running = true
            note("配件已挂载：\(accessory.connectionIdentifier)")
            // 类已经 dlopen 进来了，这时再摊方法表才有内容。
            note(VirtualAccessory.census(classNames: ["ACCTransportClient"], methodLimit: 400))

            phase = session.phase.rawValue

            pump = Task { [weak self] in
                for await frame in channel.inbound {
                    guard let self else { break }
                    self.consume(frame)
                }
            }
            ticker = Task { [weak self] in
                while (try? await Task.sleep(for: .milliseconds(400))) != nil {
                    guard let self else { break }
                    // 探测握手由这里驱动：没有它，FF 55 02 00 EE 10 永远不会发出去。
                    if let channel = self.channel {
                        let phase = await channel.advanceDetection()
                        if phase == .gaveUp, !self.reportedProbeFailure {
                            self.reportedProbeFailure = true
                            self.note("探测握手失败：3 次都没有回声")
                        }
                        if phase == .established, !self.negotiationStarted {
                            self.negotiationStarted = true
                            self.note("探测通过，开始发送识别帧")
                            var outbound: [UInt8] = []
                            for effect in self.session.handle(.linkOpened) {
                                if let bytes = self.apply(effect) { outbound += bytes }
                            }
                            // 识别由宿主发起（它的 0x1D00 → 我们回 0x1D01），配件侧不抢发。
                            self.note("链路同步完成，等待宿主发起识别")
                            if let handle = self.handle {
                                for bytes in stride(from: 0, to: outbound.count, by: 64) {
                                    handle.deliver(Array(outbound[bytes..<min(bytes + 64, outbound.count)]))
                                }
                            }
                            self.phase = self.session.phase.rawValue
                        }
                    }
                    self.emitLocationTick()
                }
            }
        } catch {
            note("挂载失败：\(error)")
            note(VirtualAccessory.methodCensus())
            running = false
        }
    }

    func stop() {
        pump?.cancel()
        ticker?.cancel()
        pump = nil
        ticker = nil
        handle?.detach()
        handle = nil
        channel?.close()
        channel = nil
        session = Session()
        director = Director(mode: .passive)
        running = false
        negotiationStarted = false
        phase = session.phase.rawValue
        note("已摘除")
    }

    private func consume(_ frame: Frame) {
        // 认证消息单独走身份交换：0xAA00 回证书链、0xAA02 回签名。
        // 之前这条完全没接，宿主一问证书就没人应答，握手自然停在那里。
        if frame.payload.count >= 2 {
            let head = UInt16(frame.payload[0]) << 8 | UInt16(frame.payload[1])
            if head == 0xAA00 || head == 0xAA02 || head == 0xAA04 || head == 0xAA05 {
                let backend = self.signingBackend
                Task { [channel] in
                    do {
                        let outcome = try await IdentityExchange.handle(payload: frame.payload, backend: backend)
                        switch outcome {
                        case .certificate(let bytes):
                            AccessoryHandle.trace("回证书 \(bytes.count)B")
                            _ = await channel?.send(control: [.ack], payload: bytes)
                        case .signature(let bytes):
                            AccessoryHandle.trace("回签名 \(bytes.count)B")
                            _ = await channel?.send(control: [.ack], payload: bytes)
                        case .authenticated:
                            AccessoryHandle.trace("宿主：认证通过")
                        case .rejected(let code):
                            AccessoryHandle.trace("宿主：认证被拒 code=\(code)")
                        case .notIdentityRelated:
                            break
                        }
                    } catch {
                        AccessoryHandle.trace("身份交换失败：\(error)")
                    }
                }
                return
            }
        }
        guard let message = SessionMessage(wireBytes: frame.payload) else { return }
        guard let event = Session.event(for: message) else { return }
        note("收到 \(message)")
        if message == .startIdentification {
            // 宿主认可链路后回一条 0x1D00，我们要交出识别信息 0x1D01。
            let body = Array("RelayLink".utf8)
            let payload = SessionMessage.identificationInformation.wireBytes + body
            Task { [channel] in _ = await channel?.send(control: [.ack], payload: payload) }
            note("回识别信息 \(body.count)B")
        }
        for effect in session.handle(event) {
            if let bytes = apply(effect) {
                Task { [channel] in
                    _ = await channel?.send(control: [.ack], payload: bytes)
                }
            }
        }
        phase = session.phase.rawValue
    }

    private func emitLocationTick() {
        guard session.phase == .streaming, let channel else { return }
        let sentences = director.payload(at: Date(), jitter: &jitter)
        let body = SessionMessage.locationInformation.wireBytes + Array(sentences.joined(separator: "\r\n").utf8)
        Task { _ = await channel.send(control: [.ack], payload: body) }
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
            return SessionMessage.locationInformation.wireBytes + Array(sentences.joined(separator: "\r\n").utf8)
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

