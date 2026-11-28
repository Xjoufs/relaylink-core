import Foundation

// MARK: - 帧

public struct Frame: Equatable, Sendable {
    public var control: LinkControl
    public var sequence: UInt8
    public var acknowledgement: UInt8
    public var payload: [UInt8]

    public init(control: LinkControl, sequence: UInt8, acknowledgement: UInt8, payload: [UInt8] = []) {
        self.control = control
        self.sequence = sequence
        self.acknowledgement = acknowledgement
        self.payload = payload
    }
}

public enum FrameDecodeFailure: Error, Equatable {
    case badStartByte(UInt8)
    case lengthOutOfRange(Int)
    case checksumMismatch(expected: UInt16, actual: UInt16)
    case payloadTooLarge(Int)
}

// MARK: - CRC16-CCITT
//
// 事实层：多项式 0x1021、初值 0xFFFF（SPEC §3 第 2 项待抓包复核）。
// 用查表还是逐位算只是实现选择，这里逐位算，代码短、可读性强。

public enum CRC16 {
    public static func ccitt(_ bytes: ArraySlice<UInt8>) -> UInt16 {
        var register: UInt16 = 0xFFFF
        for byte in bytes {
            register ^= UInt16(byte) << 8
            for _ in 0..<8 {
                register = (register & 0x8000) != 0
                    ? (register << 1) ^ 0x1021
                    : (register << 1)
            }
        }
        return register
    }

    public static func ccitt(_ bytes: [UInt8]) -> UInt16 {
        ccitt(bytes[...])
    }
}

// MARK: - 编码

public enum FrameEncoder {
    public static func encode(_ frame: Frame, profile: LinkProfile) throws -> [UInt8] {
        guard frame.payload.count <= Int(profile.negotiation.maximumPayload) else {
            throw FrameDecodeFailure.payloadTooLarge(frame.payload.count)
        }

        // 被校验覆盖的区段：control + seq + ack + payload
        var body: [UInt8] = [frame.control.rawValue, frame.sequence, frame.acknowledgement]
        body.append(contentsOf: frame.payload)

        let lengthValue = profile.layout.lengthValue(forBodyCount: body.count + profile.layout.checksumBytes)
        guard lengthValue >= 0, lengthValue <= 0xFFFF else {
            throw FrameDecodeFailure.lengthOutOfRange(lengthValue)
        }

        let crc = CRC16.ccitt(body)

        var out: [UInt8] = [profile.layout.startByte,
                            UInt8((lengthValue >> 8) & 0xFF),
                            UInt8(lengthValue & 0xFF)]
        out.append(contentsOf: body)
        out.append(UInt8((crc >> 8) & 0xFF))
        out.append(UInt8(crc & 0xFF))
        return out
    }
}

// MARK: - 解码
//
// 设计（表达层）：解码器是一个有内部缓冲的结构体，`next()` 用拉取语义。
// 半帧天然存活在 buffer 里，不需要任何"跨超时保留头部"的特殊路径。

public enum FrameDecodeOutcome: Sendable, Equatable {
    case frame(Frame)
    case incomplete
    case corrupted(FrameDecodeFailure)
}

public struct FrameDecoder: Sendable {
    private var buffer: [UInt8] = []
    private var discarded: Int = 0
    private let profile: LinkProfile

    public init(profile: LinkProfile) {
        self.profile = profile
        self.buffer.reserveCapacity(profile.layout.maximumFrameBytes)
    }

    /// 已收未消费的字节数，用于日志与背压判断。
    public var bufferedByteCount: Int { buffer.count }

    /// 被丢弃的字节累计数（用于发现"对端在说别的协议"）。
    public var discardedByteCount: Int { discarded }

    public mutating func ingest(_ chunk: [UInt8]) {
        buffer.append(contentsOf: chunk)
    }

    public mutating func next() -> FrameDecodeOutcome {
        guard let head = buffer.first else { return .incomplete }

        guard head == profile.layout.startByte else {
            // 对齐失败：逐字节丢弃直到下一个起始字节，交由上层决定是否重连。
            var index = buffer.startIndex
            while index < buffer.endIndex, buffer[index] != profile.layout.startByte {
                index += 1
            }
            let dropped = buffer.distance(from: buffer.startIndex, to: index)
            buffer.removeFirst(dropped)
            discarded += dropped
            return .corrupted(.badStartByte(head))
        }

        guard buffer.count >= 3 else { return .incomplete }
        let lengthValue = Int(buffer[1]) << 8 | Int(buffer[2])
        guard buffer.count >= profile.layout.headerBytes else { return .incomplete }

        let total: Int
        do {
            total = try profile.layout.totalBytes(forLength: lengthValue)
        } catch {
            buffer.removeFirst()
            discarded += 1
            return .corrupted(.lengthOutOfRange(lengthValue))
        }

        guard buffer.count >= total else { return .incomplete }

        let controlByte = buffer[3]
        let sequence = buffer[4]
        let acknowledgement = buffer[5]
        let checksumWidth = profile.layout.checksumBytes
        let bodyEnd = total - checksumWidth
        let body = Array(buffer[3..<bodyEnd])

        var received: UInt16 = 0
        for offset in 0..<checksumWidth {
            received = (received << 8) | UInt16(buffer[bodyEnd + offset])
        }
        let computed = CRC16.ccitt(body)
        guard received == computed else {
            // 校验失败说明边界判断错了，丢一字节重新对齐，不做整缓冲清空。
            buffer.removeFirst()
            discarded += 1
            return .corrupted(.checksumMismatch(expected: computed, actual: received))
        }

        let headerWidth = profile.layout.headerBytes
        let payload = Array(buffer[headerWidth..<bodyEnd])
        let frame = Frame(control: LinkControl(rawValue: controlByte),
                          sequence: sequence,
                          acknowledgement: acknowledgement,
                          payload: payload)
        buffer.removeFirst(total)
        return .frame(frame)
    }
}
