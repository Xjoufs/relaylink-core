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
// 这里只实现会话内用得到的部分：SYN/SYN|ACK/ACK/RST、单会话、按序接收、超时重发。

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

    public func encode() -> [UInt8] {
        let hasPayload = !payload.isEmpty
        let total = 9 + payload.count + (hasPayload ? 1 : 0)
        guard total <= 4096, !(total == 10) else { return [] }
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

    /// 只看头部，返回这个包的总长；不合格返回 nil。
    public static func headerLength(_ header: ArraySlice<UInt8>) -> Int? {
        guard header.count >= 9 else { return nil }
        let bytes = Array(header.prefix(9))
        guard bytes[0] == 0xFF, bytes[1] == 0x5A else { return nil }
        let size = Int(bytes[2]) << 8 | Int(bytes[3])
        guard size >= 9, size <= 4096, size != 10 else { return nil }
        guard zeroSum(bytes[...]) == 0 else { return nil }
        return size
    }

    public static func decode(_ raw: [UInt8]) -> IAP2Packet? {
        guard raw.count >= 9, headerLength(raw[...]) == raw.count else { return nil }
        var payload: [UInt8] = []
        if raw.count > 9 {
            payload = Array(raw[9..<(raw.count - 1)])
            let check = zeroSum(raw[9...(raw.count - 1)])
            guard check == 0 else { return nil }
        }
        return IAP2Packet(flags: raw[4], sequence: raw[5], acknowledgement: raw[6], session: raw[7], payload: payload)
    }
}

/// 一条控制消息（40 40 头）
public struct IAP2Message: Equatable, Sendable {
    public var identifier: UInt16
    public var body: [UInt8]

    public init(identifier: UInt16, body: [UInt8] = []) {
        self.identifier = identifier
        self.body = body
    }

    public func encode() -> [UInt8] {
        let total = body.count + 6
        guard total <= Int(UInt16.max) else { return [] }
        return [
            0x40, 0x40,
            UInt8((total >> 8) & 0xFF), UInt8(total & 0xFF),
            UInt8((identifier >> 8) & 0xFF), UInt8(identifier & 0xFF),
        ] + body
    }

    /// 控制参数：2 字节长度（含 4 字节头）+ 2 字节编号 + 数据。
    public static func parameter(_ identifier: UInt16, _ data: [UInt8]) -> [UInt8] {
        let total = data.count + 4
        return [
            UInt8((total >> 8) & 0xFF), UInt8(total & 0xFF),
            UInt8((identifier >> 8) & 0xFF), UInt8(identifier & 0xFF),
        ] + data
    }
}

/// 链路层状态机。写入由外部注入，收到的字节由 `feed` 推进。
public final class IAP2Link {
    public enum Phase: String, Sendable {
        case idle, synSent, established, reset, failed
    }

    public private(set) var phase: Phase = .idle
    public var onEvent: (@Sendable (String) -> Void)?
    public var onMessage: (@Sendable (IAP2Message) -> Void)?

    private let write: @Sendable ([UInt8]) -> Void
    private var rxBuffer: [UInt8] = []
    private var messageBuffer: [UInt8] = []

    private var sequence: UInt8 = 0
    private var peerSequence: UInt8 = 0
    private var controlSession: UInt8 = 1
    private var maximumPacket = 4096
    private var retransmitSeconds: Double = 2.0

    private var lastSynAt: Date?
    private var synAttempts = 0
    private var pendingChunks: [(sequence: UInt8, chunk: [UInt8], sentAt: Date, attempts: Int)] = []

    private let maxSynAttempts = 3
    private let maxDataAttempts = 6

    public init(write: @escaping @Sendable ([UInt8]) -> Void) {
        self.write = write
    }

    private func emit(_ text: String) { onEvent?(text) }

    // MARK: 握手

    /// 发 SYN，带上链路参数与控制会话声明。真正的会话从这里开始。
    public func startHandshake(now: Date = Date()) {
        guard phase == .idle || phase == .failed else { return }
        synAttempts = 0
        sendSyn(now: now)
    }

    private func sendSyn(now: Date) {
        // 版本 1、窗口 1、最大包 4096、重传 2000ms、累计应答 22ms、最多重传 5 次、累计应答上限 1，
        // 末尾三字节是请求的控制会话 (1, 0, 2)。
        var offer: [UInt8] = [1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2]
        offer = offer
        sequence = sequence &+ 1
        let packet = IAP2Packet(flags: IAP2Flags.syn.rawValue,
                                sequence: sequence,
                                acknowledgement: 0,
                                session: 0,
                                payload: offer)
        synAttempts += 1
        lastSynAt = now
        phase = .synSent
        write(packet.encode())
        emit("SYN seq=\(sequence) 尝试 \(synAttempts)")
    }

    // MARK: 收包

    public func feed(_ bytes: [UInt8]) {
        rxBuffer.append(contentsOf: bytes)
        while true {
            guard let size = IAP2Packet.headerLength(rxBuffer[...]) else {
                // 头部不完整就等更多字节；头部明显不合法则丢一个字节重新对齐。
                if rxBuffer.count >= 9 { rxBuffer.removeFirst() } else { return }
                continue
            }
            guard rxBuffer.count >= size else { return }
            let raw = Array(rxBuffer.prefix(size))
            rxBuffer.removeFirst(size)
            guard let packet = IAP2Packet.decode(raw) else { continue }
            accept(packet)
        }
    }

    private func accept(_ packet: IAP2Packet) {
        if packet.flags & IAP2Flags.rst.rawValue != 0 {
            phase = .reset
            emit("收到 RST")
            return
        }
        if packet.flags & IAP2Flags.syn.rawValue != 0 {
            handleSyn(packet)
            return
        }
        // 对端确认了我们发出去的某个分片
        if packet.flags & IAP2Flags.ack.rawValue != 0 {
            pendingChunks.removeAll { $0.sequence == packet.acknowledgement }
        }
        guard !packet.payload.isEmpty, packet.flags & IAP2Flags.eak.rawValue == 0 else { return }
        let expected = peerSequence &+ 1
        guard packet.sequence == expected else {
            acknowledge()
            return
        }
        peerSequence = packet.sequence
        if packet.session != controlSession {
            emit("数据出现在未协商的会话 \(packet.session)")
        }
        messageBuffer.append(contentsOf: packet.payload)
        drainMessages()
        acknowledge()
    }

    private func handleSyn(_ packet: IAP2Packet) {
        let isAck = packet.flags & IAP2Flags.ack.rawValue != 0
        let payload = packet.payload
        if isAck, payload.count >= 10 {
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
            guard version == 1, window >= 1, maxSize >= 10, hasControl else {
                phase = .failed
                emit("链路参数不被接受 version=\(version) window=\(window) max=\(maxSize)")
                return
            }
            maximumPacket = min(maxSize, 4096)
            retransmitSeconds = max(Double(retryMs) / 1000.0, 0.1)
            peerSequence = packet.sequence
            phase = .established
            emit("链路建立 max=\(maximumPacket) 重传=\(Int(retransmitSeconds * 1000))ms")
            acknowledge()
            return
        }
        // 对方主动发 SYN：回 SYN|ACK 并沿用它的参数
        if !isAck {
            peerSequence = packet.sequence
            sequence = sequence &+ 1
            var reply: [UInt8] = [1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2]
            reply = reply
            let ackPacket = IAP2Packet(flags: IAP2Flags.syn.rawValue | IAP2Flags.ack.rawValue,
                                       sequence: sequence,
                                       acknowledgement: peerSequence,
                                       session: 0,
                                       payload: reply)
            write(ackPacket.encode())
            if phase != .established {
                phase = .established
                emit("回应了对方的 SYN，链路建立")
            }
        }
    }

    private func acknowledge() {
        let packet = IAP2Packet(flags: IAP2Flags.ack.rawValue,
                                sequence: sequence,
                                acknowledgement: peerSequence,
                                session: 0)
        write(packet.encode())
    }

    private func drainMessages() {
        while messageBuffer.count >= 6 {
            let total = Int(messageBuffer[2]) << 8 | Int(messageBuffer[3])
            guard messageBuffer[0] == 0x40, messageBuffer[1] == 0x40, total >= 6 else {
                messageBuffer.removeAll()
                emit("控制消息头非法，缓冲区已清空")
                return
            }
            guard messageBuffer.count >= total else { return }
            let identifier = UInt16(messageBuffer[4]) << 8 | UInt16(messageBuffer[5])
            let body = Array(messageBuffer[6..<total])
            messageBuffer.removeFirst(total)
            onMessage?(IAP2Message(identifier: identifier, body: body))
        }
    }

    // MARK: 发包

    /// 把一条控制消息切片发出去；分片按序编号，等对端 ACK。
    public func send(_ message: IAP2Message, now: Date = Date()) {
        guard phase == .established else {
            emit("链路未建立，消息 0x\(String(message.identifier, radix: 16)) 没发出去")
            return
        }
        let raw = message.encode()
        guard !raw.isEmpty else { return }
        let chunkLimit = max(1, maximumPacket - 10)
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

    private func writePacket(chunk: [UInt8], sequence: UInt8) {
        let packet = IAP2Packet(flags: IAP2Flags.ack.rawValue,
                                sequence: sequence,
                                acknowledgement: peerSequence,
                                session: controlSession,
                                payload: chunk)
        write(packet.encode())
    }

    // MARK: 定时

    /// 由外部节拍驱动：SYN 超时重发、数据分片超时重发。
    public func tick(now: Date = Date()) {
        if phase == .synSent, let last = lastSynAt, now.timeIntervalSince(last) >= retransmitSeconds {
            if synAttempts >= maxSynAttempts {
                phase = .failed
                emit("SYN 发了 \(synAttempts) 次没有回应")
                return
            }
            sendSyn(now: now)
            return
        }
        guard phase == .established else { return }
        for index in pendingChunks.indices {
            let item = pendingChunks[index]
            guard now.timeIntervalSince(item.sentAt) >= retransmitSeconds else { continue }
            if item.attempts >= maxDataAttempts {
                emit("分片 seq=\(item.sequence) 重发 \(item.attempts) 次未确认")
                pendingChunks.remove(at: index)
                continue
            }
            pendingChunks[index].attempts += 1
            pendingChunks[index].sentAt = now
            writePacket(chunk: item.chunk, sequence: item.sequence)
        }
    }

    public var hasPendingData: Bool { !pendingChunks.isEmpty }
}
