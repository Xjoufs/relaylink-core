//
//  最小宿主壳。
//
//  它只做四件事：装配件、建通道、把库的 Effect 变成线上字节、把界面上的按钮接到状态机。
//  没有它就没有 IPA——framework 是装不进手机的。
//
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

    /// 注入目标。真机上应当由 CLLocationManager 的地理编码结果填入；
    /// 这里留一个上海坐标，避免为了跑通而引入定位权限的额外状态。
    private let target = Position(latitude: 31.230_400, longitude: 121.473_700, altitude: 12.0)

    private var session = Session()
    private var director = Director(mode: .passive)
    private var jitter = JitterSource()
    private var channel: Channel?
    private var handle: AccessoryHandle?
    private var pump: Task<Void, Never>?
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
                let head = bytes.prefix(8).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
                AccessoryHandle.trace("inbound \(bytes.count)B: \(head)")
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

            let effects = session.handle(.linkOpened)
            var outbound: [UInt8] = []
            for effect in effects {
                if let bytes = apply(effect) { outbound += bytes }
            }
            for bytes in stride(from: 0, to: outbound.count, by: 64) {
                handle.deliver(Array(outbound[bytes..<min(bytes + 64, outbound.count)]))
            }
            phase = session.phase.rawValue

            pump = Task { [weak self] in
                for await frame in channel.inbound {
                    guard let self else { break }
                    self.consume(frame)
                }
            }
            ticker = Task { [weak self] in
                while (try? await Task.sleep(for: .seconds(1))) != nil {
                    guard let self else { break }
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
        phase = session.phase.rawValue
        note("已摘除")
    }

    private func consume(_ frame: Frame) {
        guard let message = SessionMessage(wireBytes: frame.payload) else { return }
        guard let event = Session.event(for: message) else { return }
        note("收到 \(message)")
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

struct ContentView: View {
    @ObservedObject var model: InjectionModel

    var body: some View {
        VStack(spacing: 16) {
            HStack {
                Text(model.phase.uppercased())
                    .font(.system(.title2, design: .monospaced))
                Circle()
                    .fill(model.running ? Color.green : Color.secondary)
                    .frame(width: 10, height: 10)
            }

            HStack(spacing: 12) {
                Button("挂载并开始") { Task { await model.start() } }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.running)
                Button("停止") { model.stop() }
                    .buttonStyle(.bordered)
                    .disabled(!model.running)
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(model.lines.enumerated()), id: \.offset) { _, line in
                        Text(line)
                            .font(.system(.caption, design: .monospaced))
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
            .background(Color.secondary.opacity(0.08))
            .clipShape(RoundedRectangle(cornerRadius: 8))
        }
        .padding()
    }
}
