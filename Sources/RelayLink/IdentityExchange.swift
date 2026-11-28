import Foundation

// MARK: - 身份交换
//
// 协议里认证那一段是四步：对端要证书 → 你给；对端给挑战 → 你签。
// 这两步由谁来做、私钥在哪，前面 SigningBackend 已经抽象掉了；
// 这一层只管**把协议报文拼对**，不关心签名从哪来。
//
// 单独抽出来的理由：App 壳里那段代码最容易写成"看起来跑通了其实没回签名"——
// 因为认证失败在日志里表现为链路静默断开，而不是一条明确的错误。

public enum IdentityExchangeError: Error, Equatable {
    case missingBackend
    case certificateTooLarge(Int)
    case challengeLength(Int)
}

public enum IdentityExchange {

    public enum Outcome: Equatable {
        /// 组装好的报文：消息号 0xAA01 + 证书链
        case certificate([UInt8])
        /// 组装好的报文：消息号 0xAA03 + 64 字节签名
        case signature([UInt8])
        case authenticated
        case rejected(code: UInt8)
        /// 不是认证类消息，交回原来的处理路径
        case notIdentityRelated
    }

    public static let maximumCertificateBytes = 4096

    /// - Parameters:
    ///   - payload: 一条完整会话消息（大端消息号 + 消息体）
    ///   - backend: 私钥来源；为 nil 时收到认证请求会明确抛错，而不是悄悄不回
    public static func handle(payload: [UInt8], backend: SigningBackend?) async throws -> Outcome {
        guard payload.count >= 2 else { return .notIdentityRelated }
        let message = UInt16(payload[0]) << 8 | UInt16(payload[1])
        let body = Array(payload.dropFirst(2))

        switch message {
        case 0xAA00:
            guard let backend else { throw IdentityExchangeError.missingBackend }
            let chain = try await backend.certificate()
            guard chain.count <= maximumCertificateBytes else {
                throw IdentityExchangeError.certificateTooLarge(chain.count)
            }
            return .certificate(wire(0xAA01, chain))

        case 0xAA02:
            guard let backend else { throw IdentityExchangeError.missingBackend }
            guard body.count == 32 else { throw IdentityExchangeError.challengeLength(body.count) }
            let signature = try await backend.sign(digest: body)
            return .signature(wire(0xAA03, signature))

        case 0xAA04:
            return .rejected(code: body.first ?? 0)

        case 0xAA05:
            return .authenticated

        default:
            return .notIdentityRelated
        }
    }

    private static func wire(_ message: UInt16, _ body: [UInt8]) -> [UInt8] {
        [UInt8(message >> 8), UInt8(message & 0xFF)] + body
    }
}
