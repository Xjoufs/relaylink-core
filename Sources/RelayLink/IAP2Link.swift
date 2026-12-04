// iAP2 链路层：包编解码、SYN 握手、可靠传输、控制消息组装。
//
// 为什么单独写这一层：探测串（FF 55 02 00 EE 10）只说明"对面在"，真正的会话是从
// SYN 包（FF 5A …）开始协商链路参数，之后所有控制消息（0x1D00 识别、0xAA00 认证）
// 都装在这种包里。只发探测串、不握手，对面不会主动开口。
//
// 线上格式（全部大端）：
//   包    FF 5A | 总长(2, 含头与负载校验) | flags | seq | ack | session | 头校验(1)
//         之后是负载，负载非空时尾部再跟 1 字节负载校验
//   校验  两处都是"零和校验"：把整段字节求和后 &0xFF 必须为 0，所以校验字节 = (256 - 和) & 0xFF
//   消息  40 40 | 总长(2) | 消息号(2) | 消息体
//
// 线程模型：这个类会被"框架回调线程"和"主线程节拍"同时使用，所有 public 入口都在
// 同一把递归锁内，回调也在锁内同步触发（回调里再调 send/startHandshake 不会死锁）。

import Foundation

/// iAP2 链路标志位
public struct IAP2Flags: OptionSet, Sendable {
    public let rawValue: UInt8
    public init(rawValue: UInt8) { self.rawValue = rawValue }
    public static let syn = IAP2Flags(rawValue: 0x80)
    public static let ack = IAP2Flags(rawValue: 0x40)
    public static let eak = IAP2Flags(rawValue: 0x20)
    public static let rst = IAP2Flags(rawValue: 0x10)
}

/// 一条链路包
public struct IAP2Packet: Equatable, Sendable {
    /// 单个链路包的上限，来自链路参数协商里声明的最大包长。
    public static let maximumLength = 4096
    /// 头 9 字节 + 负载校验 1 字节。
    public static let overhead = 10

    public var flags: UInt8
    public var sequence: UInt8
    public var acknowledgement: UInt8
    public var session: UInt8
    public var payload: [UInt8]

    public init(flags: UInt8, sequence: UInt8, acknowledgement: UInt8, session: UInt8, payload: [UInt8] = []) {
        self.flags = flags
        self.sequence = sequence
        self.acknowledgement = acknowledgement
        self.session = session
        self.payload = payload
    }

    /// 零和校验字节：加上它以后整段字节和 &0xFF == 0。
    static func zeroSum(_ bytes: ArraySlice<UInt8>) -> UInt8 {
        var sum = 0
        for byte in bytes { sum = (sum &+ Int(byte)) & 0xFF }
        return UInt8((256 - sum) & 0xFF)
    }

    public var encodedLength: Int { 9 + payload.count + (payload.isEmpty ? 0 : 1) }

    public func encode() -> [UInt8] {
        let hasPayload = !payload.isEmpty
        let total = encodedLength
        // 总长 10（只有头 + 一个负载校验字节、无负载）是协议里非法的形状，正常构造不会出现。
        guard total <= IAP2Packet.maximumLength, total != 10 else { return [] }
        var out: [UInt8] = [
            0xFF, 0x5A,
            UInt8((total >> 8) & 0xFF), UInt8(total & 0xFF),
            flags, sequence, acknowledgement, session,
        ]
        out.append(IAP2Packet.zeroSum(out[0...7]))
        if hasPayload {
            out.append(contentsOf: payload)
            out.append(IAP2Packet.zeroSum(payload[0...(payload.count - 1)]))
        }
        return out
    }

    /// 只看缓冲区头部，返回这个包的总长；字节不够或头部不合法返回 nil。
    public static func peekLength(_ buffer: [UInt8]) -> Int? {
        guard buffer.count >= 9 else { return nil }
        let header = Array(buffer.prefix(9))
        guard header[0] == 0xFF, header[1] == 0x5A else { return nil }
        let size = Int(header[2]) << 8 | Int(header[3])
        guard size >= 9, size <= maximumLength, size != 10 else { return nil }
        guard zeroSum(header[...]) == 0 else { return nil }
        return size
    }

    public static func decode(_ raw: [UInt8]) -> IAP2Packet? {
        guard raw.count >= 9, peekLength(raw) == raw.count else { return nil }
        var payload: [UInt8] = []
        if raw.count > 9 {
            guard zeroSum(raw[9...(raw.count - 1)]) == 0 else { return nil }
            payload = Array(raw[9..<(raw.count - 1)])
        }
        return IAP2Packet(flags: raw[4], sequence: raw[5], acknowledgement: raw[6], session: raw[7], payload: payload)
    }
}

/// 一条控制消息（40 40 头）
public struct IAP2Message: Equatable, Sendable {
    /// 控制消息体上限与链路包上限一致，避免消息层比链路层还宽。
    public static let maximumLength = IAP2Packet.maximumLength

    public var identifier: UInt16
    public var body: [UInt8]

    public init(identifier: UInt16, body: [UInt8] = []) {
        self.identifier = identifier
        self.body = body
    }

    public func encode() -> [UInt8] {
        let total = body.count + 6
        guard total <= IAP2Message.maximumLength else { return [] }
        return [
            0x40, 0x40,
            UInt8((total >> 8) & 0xFF), UInt8(total & 0xFF),
            UInt8((identifier >> 8) & 0xFF), UInt8(identifier & 0xFF),
        ] + body
    }

    /// 控制参数：2 字节长度（含 4 字节头）+ 2 字节编号 + 数据。
    public static func parameter(_ identifier: UInt16, _ data: [UInt8]) -> [UInt8] {
        let total = data.count + 4
        // 两字节长度会被静默截断，产出自相矛盾的头；宁可不发。
        guard total <= 0xFFFF, total <= IAP2Message.maximumLength else { return [] }
        return [
            UInt8((total >> 8) & 0xFF), UInt8(total & 0xFF),
            UInt8((identifier >> 8) & 0xFF), UInt8(identifier & 0xFF),
        ] + data
    }
}

/// 链路层状态机。写入由外部注入，收到的字节由 `feed` 推进。
public final class IAP2Link: @unchecked Sendable {
    public enum Phase: String, Sendable {
        case idle, synSent, established, reset, failed
    }

    /// 回调都在 feed/tick 的调用线程上同步触发，回调里再调本对象的方法不会死锁（递归锁）。
    private var _onEvent: (@Sendable (String) -> Void)?
    private var _onMessage: (@Sendable (IAP2Message) -> Void)?
    public var onEvent: (@Sendable (String) -> Void)? {
        get { locked { _onEvent } }
        set { locked { _onEvent = newValue } }
    }
    public var onMessage: (@Sendable (IAP2Message) -> Void)? {
        get { locked { _onMessage } }
        set { locked { _onMessage = newValue } }
    }

    private let write: @Sendable ([UInt8]) -> Void
    private let lock = NSRecursiveLock()

    private var _phase: Phase = .idle
    public var phase: Phase { locked { _phase } }
    public var hasPendingData: Bool { locked { !pendingChunks.isEmpty } }

    private var rxBuffer: [UInt8] = []
    private var messageBuffer: [UInt8] = []

    private var sequence: UInt8 = 0
    private var peerSequence: UInt8 = 0
    private var controlSession: UInt8 = 1
    /// 默认重传间隔与未确认分片上限（背压用，同时保证 ack 跨度判定有意义）。
    public static let defaultRetransmitSeconds: Double = 2.0
    public static let maxPendingChunks = 100
    private var maximumPacket = IAP2Packet.maximumLength
    private var retransmitSeconds: Double = IAP2Link.defaultRetransmitSeconds

    private var synSequence: UInt8?
    /// 已经替对端发过 SYN|ACK 并因此推进过序号：此后不能再把序号倒回 SYN 那个值，
    /// 否则同一个序号会发给两个不同的包，对端按"重复包"丢弃数据。
    /// 连续乱序次数：对端的 ack 语义一旦和我们的假设不符，就成了每包都走 else 的黑洞，
    /// 必须能升级成失败让上层重来，而不是无限吞包。
    private var outOfOrderCount = 0
    private var lastSynAt: Date?
    private var synAttempts = 0
    private var lastSynAck: [UInt8] = []
    private var lastSynAckAt: Date?
    private var pendingChunks: [(sequence: UInt8, chunk: [UInt8], sentAt: Date, attempts: Int)] = []

    private let maxSynAttempts = 3
    private let maxDataAttempts = 6
    private static let offer: [UInt8] = [1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2]

    public init(write: @escaping @Sendable ([UInt8]) -> Void) {
        self.write = write
    }

    private func locked<T>(_ body: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body()
    }

    private func emit(_ text: String) { _onEvent?(text) }

    private func sendBytes(_ bytes: [UInt8]) {
        guard !bytes.isEmpty else {
            emit("要发的包编码为空，已丢弃")
            return
        }
        write(bytes)
    }

    // MARK: 握手

    /// 发 SYN，带上链路参数与控制会话声明。真正的会话从这里开始。
    public func startHandshake(now: Date = Date()) {
        locked {
            // .reset 也必须能重来，否则收到对端 RST 之后这条链路就是死的。
            guard _phase == .idle || _phase == .failed || _phase == .reset else {
                emit("链路已在 \(_phase)，忽略重复握手")
                return
            }
            synAttempts = 0
            outOfOrderCount = 0
            maximumPacket = IAP2Packet.maximumLength
            retransmitSeconds = IAP2Link.defaultRetransmitSeconds
            rxBuffer.removeAll()
            messageBuffer.removeAll()
            pendingChunks.removeAll()
            lastSynAck.removeAll()
            lastSynAckAt = nil
            // 每一轮都用新序号：复用旧序号会让对端把新 SYN 当成重复包丢掉。
            sequence = sequence &+ 1
            synSequence = sequence
            _phase = .synSent
            sendSyn(now: now)
        }
    }

    /// 原地复位：发 RST 通知对端，然后把自己恢复到可以重新握手的起点。
    ///
    /// 注意这里**不能**换对象：链路层的入站接线挂在创建时捕获的实例上，
    /// 换新对象会让后续帧继续喂给旧实例，新实例永远收不到 SYN|ACK。
    public func reset() {
        locked {
            let wasLive = _phase == .established || _phase == .synSent
            _phase = .idle
            rxBuffer.removeAll()
            messageBuffer.removeAll()
            pendingChunks.removeAll()
            lastSynAck.removeAll()
            lastSynAckAt = nil
            synAttempts = 0
            outOfOrderCount = 0
            // 不清掉的话，上一会话的 SYN|ACK 还能通过确认号校验。
            synSequence = nil
            if wasLive {
                let packet = IAP2Packet(
                    flags: IAP2Flags.rst.rawValue,
                    sequence: sequence,
                    acknowledgement: peerSequence,
                    session: 0
                )
                sendBytes(packet.encode())
            }
            emit("链路已复位")
        }
    }

    private func sendSyn(now: Date) {
        // 重传必须复用同一个序号：对端看到的是"同一个 SYN 又来了"，不是三个不同的 SYN。
        guard let synSequence else { return }
        let packet = IAP2Packet(flags: IAP2Flags.syn.rawValue,
                                sequence: synSequence,
                                acknowledgement: 0,
                                session: 0,
                                payload: Self.offer)
        synAttempts += 1
        lastSynAt = now
        sendBytes(packet.encode())
        emit("SYN seq=\(synSequence) 尝试 \(synAttempts)")
    }

    // MARK: 收包

    public func feed(_ bytes: [UInt8]) {
        locked {
            rxBuffer.append(contentsOf: bytes)
            var guardCounter = 0
            while guardCounter < 8192 {
                guardCounter += 1
                guard let size = IAP2Packet.peekLength(rxBuffer) else {
                    // 还不够 9 字节就等；够 9 字节但头部不合法，丢 1 字节重新对齐。
                    if rxBuffer.count >= 9 { rxBuffer.removeFirst() } else { return }
                    continue
                }
                guard rxBuffer.count >= size else { return }
                let raw = Array(rxBuffer.prefix(size))
                let packet = IAP2Packet.decode(raw)
                rxBuffer.removeFirst(size)
                if let packet { accept(packet) }
            }
        }
    }

    private func accept(_ packet: IAP2Packet) {
        if packet.flags & IAP2Flags.rst.rawValue != 0 {
            _phase = .reset
            pendingChunks.removeAll()
            messageBuffer.removeAll()
            emit("收到 RST")
            return
        }
        if packet.flags & IAP2Flags.syn.rawValue != 0 {
            handleSyn(packet)
            return
        }
        // 数据只在线路已建立时处理：残留包不能把消息层喂脏。
        guard _phase == .established else { return }
        if packet.flags & IAP2Flags.ack.rawValue != 0 {
            acknowledgeUpTo(packet.acknowledgement)
        }
        guard !packet.payload.isEmpty, packet.flags & IAP2Flags.eak.rawValue == 0 else { return }
        // 已收过的重复包（本方 ACK 丢失导致对端重传）不是乱序，补一个 ACK 就够；
        // 混进乱序计数会让正常的重传把链路判死。
        if packet.sequence == peerSequence {
            acknowledge()
            return
        }
        let expected = peerSequence &+ 1
        guard packet.sequence == expected else {
            outOfOrderCount += 1
            if outOfOrderCount >= 8 {
                emit("连续 \(outOfOrderCount) 个乱序包，判定链路不可用")
                _phase = .failed
            } else {
                acknowledge()
            }
            return
        }
        outOfOrderCount = 0
        peerSequence = packet.sequence
        if packet.session != controlSession {
            emit("数据出现在未协商的会话 \(packet.session)")
        }
        messageBuffer.append(contentsOf: packet.payload)
        drainMessages()
        acknowledge()
    }

    /// 累计确认：ack 表示"该序号及之前都收到了"，按距离删，而不是等值删。
    private func acknowledgeUpTo(_ ack: UInt8) {
        guard let base = pendingChunks.first?.sequence,
              let last = pendingChunks.last?.sequence else { return }
        // 合法范围只看"已发未确认"的跨度：未确认片数可以超过 127，
        // 用固定的 0x80 魔数判断会把合法 ack 全丢掉，队列永远排不空。
        let span = Int((last &- base) & 0xFF)
        let ahead = Int((ack &- base) & 0xFF)
        guard ahead <= span else { return }
        pendingChunks.removeAll { item in
            Int((item.sequence &- base) & 0xFF) <= ahead
        }
    }

    private func handleSyn(_ packet: IAP2Packet) {
        let isAck = packet.flags & IAP2Flags.ack.rawValue != 0
        let payload = packet.payload
        if isAck {
            // 只有我们自己发过 SYN 才接受 SYN|ACK：迟到的旧包会把链路从
            // idle/reset/failed 直接推成 established，之后 startHandshake 还会被拒。
            guard _phase == .synSent else {
                emit("非握手期收到 SYN|ACK，丢弃")
                return
            }
            guard payload.count >= 10 else {
                emit("SYN|ACK 负载太短：\(payload.count)B")
                return
            }
            // 必须确认的是"我们自己那个 SYN 的序号"。
            if let synSequence, packet.acknowledgement != synSequence {
                emit("SYN|ACK 确认号 \(packet.acknowledgement) 与 SYN 序号 \(synSequence) 不一致，忽略")
                return
            }
            let version = payload[0]
            let window = payload[1]
            let maxSize = Int(payload[2]) << 8 | Int(payload[3])
            let retryMs = Int(payload[4]) << 8 | Int(payload[5])
            let sessions = Array(payload[10...])
            var hasControl = false
            if sessions.count % 3 == 0 {
                for idx in stride(from: 0, to: sessions.count, by: 3)
                where sessions[idx] == 1 && sessions[idx + 1] == 0 && sessions[idx + 2] == 2 {
                    hasControl = true
                }
            }
            guard version == 1, window >= 1, maxSize >= 11, hasControl else {
                _phase = .failed
                emit("链路参数不被接受 version=\(version) window=\(window) max=\(maxSize) 控制会话=\(hasControl)")
                return
            }
            maximumPacket = min(maxSize, IAP2Packet.maximumLength)
            retransmitSeconds = max(Double(retryMs) / 1000.0, 0.1)
            // 序号只允许单调前进：这里回退会让新分片复用还挂在队列里的序号，
            // 对端按重复包丢弃、我们却把它当已确认删掉，消息层会静默丢片。
            if (packet.sequence &- peerSequence) & 0xFF < 0x80 {
                peerSequence = packet.sequence
            }
            outOfOrderCount = 0
            _phase = .established
            emit("链路建立 max=\(maximumPacket) 重传=\(Int(retransmitSeconds * 1000))ms 我方序号=\(sequence) 对端序号=\(peerSequence)")
            acknowledge()
            return
        }
        // 对方用新序号发 SYN：说明它那边重启了，按新会话处理，旧的半条消息必须丢掉。
        if _phase == .established, packet.sequence != peerSequence {
            pendingChunks.removeAll()
            messageBuffer.removeAll()
            rxBuffer.removeAll()
            lastSynAck.removeAll()
            emit("对端换了序号，按新会话复位")
        }
        // 对方主动发 SYN：回 SYN|ACK。已经建过链就原样重发上次那一份，序号不动。
        if _phase == .established, !lastSynAck.isEmpty {
            if let last = lastSynAckAt, Date().timeIntervalSince(last) < 0.05 { return }
            lastSynAckAt = Date()
            sendBytes(lastSynAck)
            emit("对方重发 SYN，原样回 SYN|ACK")
            return
        }
        peerSequence = packet.sequence
        let maxSize = payload.count >= 4 ? min(Int(payload[2]) << 8 | Int(payload[3]), IAP2Packet.maximumLength) : IAP2Packet.maximumLength
        maximumPacket = max(11, maxSize)
        sequence = sequence &+ 1
        let reply = IAP2Packet(flags: IAP2Flags.syn.rawValue | IAP2Flags.ack.rawValue,
                               sequence: sequence,
                               acknowledgement: peerSequence,
                               session: 0,
                               payload: Self.offer)
        lastSynAck = reply.encode()
        lastSynAckAt = Date()
        _phase = .established
        sendBytes(lastSynAck)
        emit("回应了对方的 SYN seq=\(sequence)，链路建立 max=\(maximumPacket)")
    }

    private func acknowledge() {
        let packet = IAP2Packet(flags: IAP2Flags.ack.rawValue,
                                sequence: sequence,
                                acknowledgement: peerSequence,
                                session: 0)
        sendBytes(packet.encode())
    }

    private func drainMessages() {
        while messageBuffer.count >= 6 {
            let total = Int(messageBuffer[2]) << 8 | Int(messageBuffer[3])
            guard messageBuffer[0] == 0x40, messageBuffer[1] == 0x40,
                  total >= 6, total <= IAP2Message.maximumLength else {
                // 错位一个字节而已，丢 1 字节继续找下一个 40 40，不要把后续合法消息一起冲掉。
                messageBuffer.removeFirst()
                continue
            }
            guard messageBuffer.count >= total else { return }
            let identifier = UInt16(messageBuffer[4]) << 8 | UInt16(messageBuffer[5])
            let body = Array(messageBuffer[6..<total])
            messageBuffer.removeFirst(total)
            _onMessage?(IAP2Message(identifier: identifier, body: body))
        }
    }

    // MARK: 发包

    /// 把一条控制消息切片发出去；分片按序编号，等对端 ACK。
    public func send(_ message: IAP2Message, now: Date = Date()) {
        locked {
            guard _phase == .established else {
                emit("链路未建立，消息 0x\(String(message.identifier, radix: 16)) 没发出去")
                return
            }
            let raw = message.encode()
            guard !raw.isEmpty else {
                emit("消息 0x\(String(message.identifier, radix: 16)) 编码为空，已丢弃")
                return
            }
            let chunkLimit = max(1, maximumPacket - IAP2Packet.overhead)
            let chunkCount = (raw.count + chunkLimit - 1) / chunkLimit
            // 背压：未确认片数封顶，否则 outbound 会无界堆积，ack 跨度判定也失去意义。
            guard pendingChunks.count + chunkCount <= IAP2Link.maxPendingChunks else {
                emit("未确认分片 \(pendingChunks.count) 片，背压拒发 0x\(String(message.identifier, radix: 16))")
                return
            }
            var offset = 0
            while offset < raw.count {
                let end = min(offset + chunkLimit, raw.count)
                let chunk = Array(raw[offset..<end])
                offset = end
                sequence = sequence &+ 1
                pendingChunks.append((sequence: sequence, chunk: chunk, sentAt: now, attempts: 1))
                writePacket(chunk: chunk, sequence: sequence)
            }
        }
    }

    private func writePacket(chunk: [UInt8], sequence: UInt8) {
        let packet = IAP2Packet(flags: IAP2Flags.ack.rawValue,
                                sequence: sequence,
                                acknowledgement: peerSequence,
                                session: controlSession,
                                payload: chunk)
        sendBytes(packet.encode())
    }

    // MARK: 定时

    /// 由外部节拍驱动：SYN 超时重发、数据分片超时重发。
    public func tick(now: Date = Date()) {
        locked {
            if _phase == .synSent, let last = lastSynAt, now.timeIntervalSince(last) >= retransmitSeconds {
                if synAttempts >= maxSynAttempts {
                    _phase = .failed
                    emit("SYN 发了 \(synAttempts) 次没有回应")
                    return
                }
                sendSyn(now: now)
                return
            }
            guard _phase == .established else { return }
            // 先算，再改，最后发：回调里可能重入（例如对端 RST 直接清空队列），
            // 边遍历边删或边发都会让下标失效。
            var retransmit: [(sequence: UInt8, chunk: [UInt8])] = []
            var giveUp: [UInt8] = []
            for item in pendingChunks where now.timeIntervalSince(item.sentAt) >= retransmitSeconds {
                if item.attempts >= maxDataAttempts {
                    giveUp.append(item.sequence)
                } else {
                    retransmit.append((item.sequence, item.chunk))
                }
            }
            for item in retransmit {
                if let index = pendingChunks.firstIndex(where: { $0.sequence == item.sequence }) {
                    pendingChunks[index].attempts += 1
                    pendingChunks[index].sentAt = now
                }
            }
            if !giveUp.isEmpty {
                // 一条消息少任何一片，对端都拼不出来，而且对端的重组缓冲会留下永久空洞；
                // 只丢这一片会让后续字节被误判成消息头。所以整条链路判失败，让上层重建。
                emit("分片重发 \(maxDataAttempts) 次未确认（\(giveUp.count) 片），放弃整条链路")
                pendingChunks.removeAll()
                // 先告诉对端再判死，否则它会一直等一个永远不来的分片。
                let rst = IAP2Packet(flags: IAP2Flags.rst.rawValue,
                                     sequence: sequence,
                                     acknowledgement: peerSequence,
                                     session: 0)
                _phase = .failed
                sendBytes(rst.encode())
                return
            }
            for item in retransmit {
                writePacket(chunk: item.chunk, sequence: item.sequence)
            }
        }
    }
}
