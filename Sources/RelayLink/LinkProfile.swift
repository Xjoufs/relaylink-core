import Foundation

// MARK: - 链路控制位
//
// 事实层（SPEC §2.1）：这些位值由协议规定，任何实现都必须一致。
// 一致性不构成相似性——它是互操作的代价。

public struct LinkControl: OptionSet, Sendable, Hashable {
    public let rawValue: UInt8
    public init(rawValue: UInt8) { self.rawValue = rawValue }

    public static let syn = LinkControl(rawValue: 0x80)
    public static let ack = LinkControl(rawValue: 0x40)
    public static let eak = LinkControl(rawValue: 0x20)
    public static let rst = LinkControl(rawValue: 0x10)
    public static let slp = LinkControl(rawValue: 0x08)

    /// 人类可读的位名，仅用于日志。
    public var names: [String] {
        var out: [String] = []
        if contains(.syn) { out.append("SYN") }
        if contains(.ack) { out.append("ACK") }
        if contains(.eak) { out.append("EAK") }
        if contains(.rst) { out.append("RST") }
        if contains(.slp) { out.append("SLP") }
        return out
    }
}

// MARK: - 会话消息号
//
// 事实层：0x1D0x 鉴权握手、0xAA0x 认证交换、0xFFFx 定位服务。
// 命名是表达层，但取值是常量，改不了也不该改。

public enum SessionMessage: UInt16, Sendable, CaseIterable {
    case startIdentification       = 0x1D00
    case identificationInformation = 0x1D01
    case identificationAccepted    = 0x1D02
    case identificationRejected    = 0x1D03

    case certificateRequest        = 0xAA00
    case certificate               = 0xAA01
    case challenge                 = 0xAA02
    case challengeResponse         = 0xAA03
    case authenticationFailed      = 0xAA04
    case authenticationSucceeded   = 0xAA05

    case startLocation             = 0xFFFA
    case locationInformation       = 0xFFFB
    case stopLocation              = 0xFFFC

    /// 消息在链路载荷中的两字节大端表示。
    public var wireBytes: [UInt8] {
        [UInt8(rawValue >> 8), UInt8(rawValue & 0xFF)]
    }

    public init?(wireBytes bytes: [UInt8]) {
        guard bytes.count >= 2 else { return nil }
        self.init(rawValue: UInt16(bytes[0]) << 8 | UInt16(bytes[1]))
    }
}

// MARK: - 链路参数
//
// 全部可调参数集中于此。每一项要么指向 SPEC §2.1 的一行（已确认），
// 要么指向 §3 的待验证清单（`capturePending`）。不存在第三种来源。

public struct LinkProfile: Sendable {

    public struct Detection: Sendable {
        /// 宿主探测未知端点时发送、配件回显的固定串。
        public var probe: [UInt8]
        /// 探测最多重试次数（含首次）。
        public var attempts: Int
        /// 单次探测的等待上限。
        public var timeout: Duration
    }

    public struct Negotiation: Sendable {
        public var version: UInt8
        public var receiveWindow: UInt8
        public var maximumPayload: UInt16
        public var retransmitAfter: Duration
        public var cumulativeAckInterval: Duration
        public var maximumRetransmits: Int
    }

    public struct Layout: Sendable {
        public enum LengthOrigin: Sendable {
            /// 长度字段从 control 字节开始计数（含 control/seq/ack）。
            case controlField
            /// 长度字段只计 payload（是否含校验和由 countsChecksum 决定）。
            case payload
        }

        public var startByte: UInt8
        public var headerBytes: Int
        public var checksumBytes: Int
        public var lengthOrigin: LengthOrigin
        public var countsChecksum: Bool
        public var maximumFrameBytes: Int

        /// 由长度字段的值推出整帧字节数。
        public func totalBytes(forLength value: Int) throws -> Int {
            let body: Int
            switch lengthOrigin {
            case .controlField:
                body = value                           // 长度已含 control/seq/ack
            case .payload:
                body = 3 + value + (countsChecksum ? checksumBytes : 0)
            }
            let total = 3 + body
            guard total >= headerBytes + checksumBytes, total <= maximumFrameBytes else {
                throw FrameDecodeFailure.lengthOutOfRange(total)
            }
            return total
        }

        public func lengthValue(forBodyCount body: Int) -> Int {
            switch lengthOrigin {
            case .controlField: return body          // body = control..checksum
            case .payload:      return body - 3 - (countsChecksum ? checksumBytes : 0)
            }
        }
    }

    public var detection: Detection
    public var negotiation: Negotiation
    public var layout: Layout
}

extension LinkProfile {

    /// 默认档：协议已确认的部分取真值，待抓包确认的部分取保守默认。
    /// 上线前必须用 SPEC §3 的清单逐项校验，通过后固化为 `.verified`。
    public static let capturePending = LinkProfile(
        detection: .init(
            probe: [0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10],
            attempts: 3,
            timeout: .milliseconds(1200)
        ),
        negotiation: .init(
            version: 1,
            receiveWindow: 1,
            maximumPayload: 4096,
            retransmitAfter: .milliseconds(2000),
            cumulativeAckInterval: .milliseconds(22),
            maximumRetransmits: 5
        ),
        layout: .init(
            startByte: 0xFF,
            headerBytes: 6,
            checksumBytes: 2,
            lengthOrigin: .controlField,
            countsChecksum: true,
            maximumFrameBytes: 4096 + 8
        )
    )

    /// 抓包核对通过后由持有人填入，并把 `captures/` 的哈希写进 PROVENANCE。
    public static func verified(
        detection: Detection,
        negotiation: Negotiation,
        layout: Layout
    ) -> LinkProfile {
        LinkProfile(detection: detection, negotiation: negotiation, layout: layout)
    }
}

// MARK: - 平台调用契约
//
// CoreAccessories 是私有框架，没有头文件。这里把"我依赖的调用形态"
// 显式写成数据（connectionType / transportType / protocolID），
// 任何一项对不上就让初始化失败，不做静默降级。

public struct VirtualTransportContract: Sendable {
    public var connectionType: UInt8      // 虚拟连接
    public var transportType: UInt8       // 通用传输
    public var protocolIdentifier: UInt8  // iAP2

    public static let observed = VirtualTransportContract(
        connectionType: 0,
        transportType: 5,
        protocolIdentifier: 4
    )
}
