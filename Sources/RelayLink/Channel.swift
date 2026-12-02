import Foundation

// MARK: - 确认账本
//
// 表达层选择：把"哪些帧还在飞、谁超时了"做成一个纯值类型。
// 时间是参数而不是全局状态，因此测试不需要等待，也不需要假时钟协议。

public struct AckLedger: Sendable {

    public struct Entry: Sendable, Equatable {
        public let frame: Frame
        public let firstSentAt: ContinuousClock.Instant
        /// 最近一次发出（或重传）的时刻。超时计时看它，而不是首次发送时刻——
        /// 否则每次 sweep 都会因为"距首次发送已超时"而立刻再发一轮。
        public var lastSentAt: ContinuousClock.Instant
        public var attempts: Int
    }

    public struct Sweep: Sendable, Equatable {
        /// 超时、但重试次数未用尽的帧，按首次发送顺序排列。
        public var retransmit: [Frame] = []
        /// 重试次数已用尽的帧。非空意味着链路应被判死。
        public var exhausted: [Frame] = []
        public var isEmpty: Bool { retransmit.isEmpty && exhausted.isEmpty }
    }

    private var entries: [UInt8: Entry] = [:]
    /// 插入顺序，保证 sweep 输出稳定可断言。
    private var arrival: [UInt8] = []

    public let windowSize: Int
    public let retransmitAfter: Duration
    public let maximumRetransmits: Int

    public init(windowSize: Int, retransmitAfter: Duration, maximumRetransmits: Int) {
        self.windowSize = windowSize
        self.retransmitAfter = retransmitAfter
        self.maximumRetransmits = maximumRetransmits
    }

    public var inFlightCount: Int { entries.count }
    public var hasCapacity: Bool { entries.count < windowSize }

    /// 登记一次发送。窗口已满返回 false，调用方应当等待确认而不是硬塞。
    public mutating func record(_ frame: Frame, at instant: ContinuousClock.Instant) -> Bool {
        guard entries.count < windowSize else { return false }
        if entries[frame.sequence] == nil {
            arrival.append(frame.sequence)
        }
        entries[frame.sequence] = Entry(frame: frame,
                                        firstSentAt: instant,
                                        lastSentAt: instant,
                                        attempts: 1)
        return true
    }

    /// 累积确认：把序号"不晚于" ack 的全部条目移除，返回移除数量。
    /// 序号空间按 256 回绕，用模差判断先后，不能直接比较大小。
    @discardableResult
    public mutating func acknowledge(through ack: UInt8) -> Int {
        // 序号只有 8 位：窗口外的 ack 无法与"回绕"区分。只有落在
        // [最早在途 - 1, 最早在途 + 窗口] 之内的 ack 才可信，其余整笔忽略。
        // 例：在途 {130,131} 收到 ack=0，模差 126，若照算会把两帧误删。
        if let base = arrival.first {
            let ahead = Int((ack &- base) & 0xFF)
            guard ahead < 0x80, ahead <= windowSize else { return 0 }
        }
        var removed = 0
        for sequence in arrival where Self.isCovered(sequence, through: ack) {
            if entries.removeValue(forKey: sequence) != nil { removed += 1 }
        }
        arrival.removeAll { entries[$0] == nil }
        return removed
    }

    /// 纯函数式的超时扫描。
    public mutating func sweep(at instant: ContinuousClock.Instant) -> Sweep {
        var result = Sweep()
        for sequence in arrival {
            guard var entry = entries[sequence] else { continue }
            guard instant - entry.lastSentAt >= retransmitAfter else { continue }
            if entry.attempts >= maximumRetransmits {
                result.exhausted.append(entry.frame)
            } else {
                entry.attempts += 1
                entry.lastSentAt = instant
                entries[sequence] = entry
                result.retransmit.append(entry.frame)
            }
        }
        if !result.exhausted.isEmpty {
            for frame in result.exhausted {
                entries.removeValue(forKey: frame.sequence)
            }
            arrival.removeAll { entries[$0] == nil }
        }
        return result
    }

    /// 模 256 的"已确认"判断：从 ack 数到 sequence 的步长小于半圈即视为已覆盖。
    /// 相等时步长为 0，也必须算已确认。
    static func isCovered(_ sequence: UInt8, through ack: UInt8) -> Bool {
        Int((ack &- sequence) & 0xFF) < 0x80
    }
}

// MARK: - 探测
//
// 链路层的"这里有没有配件"：发固定串，等回显。做成值类型，
// 让上层可以用任意时钟驱动，不必把 sleep 写进协议代码。

public struct DetectionProbe: Sendable {
    public enum Phase: Sendable, Equatable {
        case awaitingProbe      // 需要发送探测串
        case awaitingEcho       // 已发送，等回显
        case established
        case gaveUp
    }

    public private(set) var phase: Phase = .awaitingProbe
    public private(set) var attempt: Int = 0
    private var sentAt: ContinuousClock.Instant?

    private let profile: LinkProfile.Detection

    public init(profile: LinkProfile.Detection) {
        self.profile = profile
    }

    /// 立刻应当发送的字节；已在等待回显时返回空。
    public mutating func outbound(now: ContinuousClock.Instant) -> [UInt8] {
        switch phase {
        case .awaitingProbe:
            guard attempt < profile.attempts else {
                phase = .gaveUp
                return []
            }
            attempt += 1
            sentAt = now
            phase = .awaitingEcho
            return profile.probe
        case .awaitingEcho:
            guard let sentAt, now - sentAt >= profile.timeout else { return [] }
            // 超时：回到待发送，attempt 已经在上一轮累加过。
            self.sentAt = nil
            phase = .awaitingProbe
            return outbound(now: now)
        case .established, .gaveUp:
            return []
        }
    }

    /// 收到对端字节。只有完整回显才算通过。
    public mutating func receive(_ bytes: [UInt8]) {
        guard phase == .awaitingEcho else { return }
        if bytes.starts(with: profile.probe) {
            phase = .established
        }
    }
}

// MARK: - 通道
//
// actor 只做 I/O 编排与状态持有；判断逻辑全部在 AckLedger / FrameDecoder 里。

public actor Channel {

    public struct Wiring: Sendable {
        /// 把字节写到"线上"。由平台绑定层提供。
        public var write: @Sendable ([UInt8]) async -> Void
        public init(write: @escaping @Sendable ([UInt8]) async -> Void) { self.write = write }
    }

    private let profile: LinkProfile
    private var decoder: FrameDecoder
    private var ledger: AckLedger
    private var probe: DetectionProbe
    private let wiring: Wiring
    private var nextSequence: UInt8 = 0

    /// 入站帧流，由 `ingest` 驱动。
    public nonisolated let inbound: AsyncStream<Frame>
    private let inboundContinuation: AsyncStream<Frame>.Continuation

    public init(profile: LinkProfile, wiring: Wiring) {
        self.profile = profile
        self.decoder = FrameDecoder(profile: profile)
        self.ledger = AckLedger(windowSize: Int(profile.negotiation.receiveWindow),
                                retransmitAfter: profile.negotiation.retransmitAfter,
                                maximumRetransmits: profile.negotiation.maximumRetransmits)
        self.probe = DetectionProbe(profile: profile.detection)
        self.wiring = wiring

        var continuation: AsyncStream<Frame>.Continuation!
        self.inbound = AsyncStream { continuation = $0 }
        self.inboundContinuation = continuation
    }

    // MARK: 入站

    /// 把线上收到的字节喂进来，返回本次发现的所有异常（用于日志与重连判定）。
    @discardableResult
    public func ingest(_ bytes: [UInt8]) -> [FrameDecodeFailure] {
        probe.receive(bytes)
        decoder.ingest(bytes)

        var failures: [FrameDecodeFailure] = []
        loop: while true {
            switch decoder.next() {
            case .frame(let frame):
                ledger.acknowledge(through: frame.acknowledgement)
                inboundContinuation.yield(frame)
            case .incomplete:
                break loop
            case .corrupted(let failure):
                failures.append(failure)
            }
        }
        return failures
    }

    /// 非隔离：只 finish 掉 continuation，不读写任何隔离状态。
    /// 这样 `stop()` 这类同步路径才能直接调用它，不必把自己变成 async。
    public nonisolated func close() {
        inboundContinuation.finish()
    }

    // MARK: 出站

    /// 业务帧入队并写出。窗口满时返回 false，调用方应等待确认。
    @discardableResult
    public func submit(_ frame: Frame) async -> Bool {
        guard ledger.record(frame, at: .now) else { return false }
        await write(frame)
        return true
    }

    /// 自己分配序号并发送。
    ///
    /// 序号只在**成功入队之后**才前进。原实现先自增再判断，被窗口拒掉的那些帧
    /// 会把序号吃掉，线上于是出现空洞，接收端永远等不回来——窗口大小是 1 时，
    /// 只要连续调用两次 send 就会踩到。
    @discardableResult
    public func send(control: LinkControl, payload: [UInt8] = []) async -> UInt8? {
        let sequence = nextSequence
        let frame = Frame(control: control, sequence: sequence, acknowledgement: 0, payload: payload)
        guard ledger.record(frame, at: .now) else { return nil }
        nextSequence = sequence &+ 1
        await write(frame)
        return sequence
    }

    private func write(_ frame: Frame) async {
        await wiring.write(Self.bytes(of: frame, profile: profile))
    }

    private static func bytes(of frame: Frame, profile: LinkProfile) -> [UInt8] {
        (try? FrameEncoder.encode(frame, profile: profile)) ?? []
    }

    @discardableResult
    public func noteAcknowledgement(_ ack: UInt8) -> Int {
        ledger.acknowledge(through: ack)
    }

    public func sweep(at instant: ContinuousClock.Instant = .now) async -> AckLedger.Sweep {
        let result = ledger.sweep(at: instant)
        for frame in result.retransmit {
            await wiring.write(Self.bytes(of: frame, profile: profile))
        }
        return result
    }

    public var inFlight: Int { ledger.inFlightCount }
    public var bufferedBytes: Int { decoder.bufferedByteCount }
    public var discardedBytes: Int { decoder.discardedByteCount }

    // MARK: 探测

    public func advanceDetection(now: ContinuousClock.Instant = .now) async -> DetectionProbe.Phase {
        let outbound = probe.outbound(now: now)
        if !outbound.isEmpty {
            await wiring.write(outbound)
        }
        return probe.phase
    }
}
