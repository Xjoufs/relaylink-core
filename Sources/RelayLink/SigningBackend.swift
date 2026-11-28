import Foundation

// MARK: - 签名后端
//
// 这一层存在的理由：**私钥在哪**决定了系统能跑到什么程度。
//
//   1. 私钥在文件里（.p7b + .pk8）        → FileSigningBackend，Apple 平台可用
//   2. 私钥在 MFi 协处理器里（不可导出）    → RelaySigningBackend + 一块中继板
//   3. 私钥不存在（只有协议验证需求）        → 模拟器里的 FixtureSigner
//
// 第 2 种才是合法配件的真实形态：芯片按设计不允许导出私钥，只对
// "你喂进来的 32 字节摘要" 做签名。所以这一层不是"存个密钥"，
// 而是一条**从设备进程到芯片**的通路。
//
// 之所以是"中继"而不是直连：虚拟配件跑在设备进程内部，
// 那条到芯片的物理线并不存在。只能借 WiFi/BLE 出去，再回到 I²C。

public enum SigningBackendError: Error, Equatable {
    case wrongDigestLength(Int)
    case emptyCertificate
    case malformedResponse(reason: String)
    case unexpectedStatus(UInt8, detail: String)
    case transport(String)
}

public protocol SigningBackend: Sendable {
    /// 配件身份链。PKCS#7 容器或单张 DER，原样交给对端。
    func certificate() async throws -> [UInt8]
    /// 对 32 字节摘要签名，返回 64 字节 raw R‖S。
    func sign(digest: [UInt8]) async throws -> [UInt8]
}

// MARK: - 中继线协议
//
// 请求  : "RL" | op(1) | len(2, 大端) | payload
// 应答  : status(1) | len(2, 大端) | payload
//
// 定长头是为了让中继板那边可以用一个固定大小的缓冲区收包，
// 不用实现完整的流式解析——ESP32 上少一层状态机就少一处错。

public enum SignatureRelayOp: UInt8 {
    case certificate = 0x01
    case sign = 0x02
}

public enum SignatureRelayCodec {

    public static let magic: [UInt8] = [0x52, 0x4C]   // "RL"
    public static let headerBytes = 5                 // magic(2) + op(1) + len(2)
    public static let responseHeaderBytes = 3         // status(1) + len(2)
    public static let maximumPayload = 4096

    public static func encodeRequest(op: SignatureRelayOp, payload: [UInt8] = []) throws -> [UInt8] {
        guard payload.count <= maximumPayload else {
            throw SigningBackendError.malformedResponse(reason: "payload \(payload.count) 超过上限")
        }
        var out = magic
        out.append(op.rawValue)
        out.append(UInt8((payload.count >> 8) & 0xFF))
        out.append(UInt8(payload.count & 0xFF))
        out.append(contentsOf: payload)
        return out
    }

    /// 返回 (status, payload)。status 非 0 由调用方决定怎么报。
    public static func parseResponse(_ bytes: [UInt8]) throws -> (status: UInt8, payload: [UInt8]) {
        guard bytes.count >= responseHeaderBytes else {
            throw SigningBackendError.malformedResponse(reason: "应答只有 \(bytes.count) 字节")
        }
        let length = Int(bytes[1]) << 8 | Int(bytes[2])
        guard bytes.count >= responseHeaderBytes + length else {
            throw SigningBackendError.malformedResponse(
                reason: "声明 \(length) 字节，实际 \(bytes.count - responseHeaderBytes)"
            )
        }
        let payload = Array(bytes[responseHeaderBytes ..< responseHeaderBytes + length])
        return (bytes[0], payload)
    }

    public static func encodeResponse(status: UInt8, payload: [UInt8]) -> [UInt8] {
        var out: [UInt8] = [status]
        out.append(UInt8((payload.count >> 8) & 0xFF))
        out.append(UInt8(payload.count & 0xFF))
        out.append(contentsOf: payload)
        return out
    }
}

// MARK: - 通道

/// 一次请求换一次应答。实现可以是 TCP、BLE、串口，也可以测试里的内存桩。
public protocol SignatureChannel: Sendable {
    func exchange(_ request: [UInt8]) async throws -> [UInt8]
}

// MARK: - 走中继的签名后端

public struct RelaySigningBackend: SigningBackend {

    private let channel: SignatureChannel
    /// 证书很少变，缓存一次省掉每次重连都要重读 1–2 KB。
    private let cachedCertificate: [UInt8]?

    public init(channel: SignatureChannel, cachedCertificate: [UInt8]? = nil) {
        self.channel = channel
        self.cachedCertificate = cachedCertificate
    }

    public func certificate() async throws -> [UInt8] {
        if let cachedCertificate, !cachedCertificate.isEmpty { return cachedCertificate }
        let request = try SignatureRelayCodec.encodeRequest(op: .certificate)
        let (status, payload) = try SignatureRelayCodec.parseResponse(try await channel.exchange(request))
        try Self.requireSuccess(status, payload, context: "certificate")
        guard !payload.isEmpty else { throw SigningBackendError.emptyCertificate }
        return payload
    }

    public func sign(digest: [UInt8]) async throws -> [UInt8] {
        guard digest.count == 32 else { throw SigningBackendError.wrongDigestLength(digest.count) }
        let request = try SignatureRelayCodec.encodeRequest(op: .sign, payload: digest)
        let (status, payload) = try SignatureRelayCodec.parseResponse(try await channel.exchange(request))
        try Self.requireSuccess(status, payload, context: "sign")
        guard payload.count == 64 else {
            throw SigningBackendError.malformedResponse(reason: "签名 \(payload.count) 字节，应为 64")
        }
        return payload
    }

    private static func requireSuccess(_ status: UInt8, _ payload: [UInt8], context: String) throws {
        guard status == 0 else {
            // 中继板把芯片的失败原因塞在 payload 里，原样带上去，别吞。
            let detail = String(decoding: payload, as: UTF8.self)
            throw SigningBackendError.unexpectedStatus(status, detail: "\(context): \(detail)")
        }
    }
}

// MARK: - 走文件的签名后端

#if canImport(Security)

public struct FileSigningBackend: SigningBackend {

    private let vault: IdentityVault
    private let chain: [UInt8]

    public init(certificateChainP7B: [UInt8], privateKeyPKCS8: [UInt8]) throws {
        self.chain = certificateChainP7B
        self.vault = try IdentityVault(certificateChainP7B: certificateChainP7B,
                                       privateKeyPKCS8: privateKeyPKCS8)
    }

    public func certificate() async throws -> [UInt8] { chain }

    public func sign(digest: [UInt8]) async throws -> [UInt8] {
        try vault.respond(toChallenge: digest)
    }
}

#endif
