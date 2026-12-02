import Foundation

#if canImport(Security)
import Security
#endif

// MARK: - 认证
//
// 事实层：挑战 32 字节（SHA-256 预哈希），应答 64 字节 raw R‖S。
// 平台层：SecKey 只认特定编码，所以这里做一次显式的形状转换，
// 转换失败就抛错，绝不"猜一个能过的"。

public enum IdentityError: Error, Equatable {
    case challengeLength(Int)
    case certificateUnreadable
    case privateKeyUnreadable
    case keyImportFailed(Int32)
    case algorithmUnsupported
    case signatureEncodingInvalid
    case keyDoesNotMatchCertificate
}

#if canImport(Security)

public struct IdentityVault {

    public let commonNameHint: String?
    private let privateKey: SecKey

    /// - Parameters:
    ///   - certificateChainP7B: PKCS#7 证书容器，或单张 DER 证书
    ///   - privateKeyPKCS8: PKCS#8 EC 私钥
    public init(certificateChainP7B: [UInt8], privateKeyPKCS8: [UInt8]) throws {
        guard let chainRoot = try? DERParser.parseEntire(certificateChainP7B),
              let certificate = CertificateShape.findCertificate(in: chainRoot),
              let point = CertificateShape.subjectPublicKeyPoint(of: certificate)
        else {
            throw IdentityError.certificateUnreadable
        }

        guard let keyRoot = try? DERParser.parseEntire(privateKeyPKCS8),
              let material = try? PrivateKeyShape.scalar(fromPKCS8: keyRoot)
        else {
            throw IdentityError.privateKeyUnreadable
        }

        // Apple 的 EC 私钥输入格式：0x04 ‖ X ‖ Y ‖ K（各 32 字节）。
        // 关键：证书里的公钥点必须独立保存并**参与校验**，不能被私钥自带的点顶替——
        // 否则 SEC1 一旦内嵌了公钥，就会变成"私钥跟自己配对"，证书是真是假完全没验。
        let certificatePoint = point
        if let keyPoint = material.point, keyPoint != certificatePoint {
            throw IdentityError.keyDoesNotMatchCertificate
        }
        let publicPoint = certificatePoint
        guard publicPoint.count == 65 else { throw IdentityError.privateKeyUnreadable }
        var keyData = publicPoint
        keyData.append(contentsOf: material.scalar)

        let attributes: [CFString: Any] = [
            kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom,
            kSecAttrKeyClass: kSecAttrKeyClassPrivate,
            kSecAttrKeySizeInBits: 256
        ]
        var error: Unmanaged<CFError>?
        guard let key = SecKeyCreateWithData(Data(keyData) as CFData, attributes as CFDictionary, &error) else {
            throw IdentityError.keyImportFailed(-1)
        }

        // 私钥与证书必须是同一对：拿一段固定摘要做一次自签自验。
        let probe = Array(repeating: UInt8(0x5A), count: 32)
        let signatureAlgorithm = SecKeyAlgorithm.ecdsaSignatureDigestX962SHA256
        guard SecKeyIsAlgorithmSupported(key, .sign, signatureAlgorithm),
              let signature = SecKeyCreateSignature(key, signatureAlgorithm, Data(probe) as CFData, &error) as Data?
        else {
            throw IdentityError.algorithmUnsupported
        }
        guard let publicKey = SecKeyCreateWithData(Data(publicPoint) as CFData, [
            kSecAttrKeyType: kSecAttrKeyTypeECSECPrimeRandom,
            kSecAttrKeyClass: kSecAttrKeyClassPublic,
            kSecAttrKeySizeInBits: 256
        ] as CFDictionary, &error) else {
            throw IdentityError.certificateUnreadable
        }
        let verified = SecKeyVerifySignature(publicKey,
                                             signatureAlgorithm,
                                             Data(probe) as CFData,
                                             signature as CFData,
                                             &error)
        guard verified else { throw IdentityError.keyDoesNotMatchCertificate }

        self.privateKey = key
        self.commonNameHint = nil
    }

    /// 应答挑战。输入必须是 32 字节，输出固定 64 字节。
    public func respond(toChallenge challenge: [UInt8]) throws -> [UInt8] {
        guard challenge.count == 32 else { throw IdentityError.challengeLength(challenge.count) }

        let algorithm = SecKeyAlgorithm.ecdsaSignatureDigestX962SHA256
        guard SecKeyIsAlgorithmSupported(privateKey, .sign, algorithm) else {
            throw IdentityError.algorithmUnsupported
        }
        var error: Unmanaged<CFError>?
        guard let der = SecKeyCreateSignature(privateKey, algorithm, Data(challenge) as CFData, &error) as Data? else {
            throw IdentityError.signatureEncodingInvalid
        }
        return try ECDSAEncoding.raw(fromDER: Array(der))
    }
}

#endif

// MARK: - 签名编码
//
// SecKey 输出 DER（SEQUENCE { INTEGER r, INTEGER s }），协议要 raw R‖S。

public enum ECDSAEncoding {

    public static func raw(fromDER der: [UInt8]) throws -> [UInt8] {
        guard let root = try? DERParser.parseEntire(der),
              root.tag == DERTag.sequence,
              root.children.count == 2
        else {
            throw IdentityError.signatureEncodingInvalid
        }
        let r = trimLeadingZeros(root.children[0].bytes)
        let s = trimLeadingZeros(root.children[1].bytes)
        guard r.count <= 32, s.count <= 32 else { throw IdentityError.signatureEncodingInvalid }
        return pad(r) + pad(s)
    }

    /// 反过来：raw R‖S → DER。用于测试与抓包比对。
    public static func der(fromRaw raw: [UInt8]) throws -> [UInt8] {
        guard raw.count == 64 else { throw IdentityError.signatureEncodingInvalid }
        let r = encodeInteger(Array(raw[0..<32]))
        let s = encodeInteger(Array(raw[32..<64]))
        let body = r + s
        return [DERTag.sequence] + encodeLength(body.count) + body
    }

    private static func trimLeadingZeros(_ bytes: [UInt8]) -> [UInt8] {
        var slice = bytes[...]
        while slice.count > 1, slice.first == 0x00 { slice = slice.dropFirst() }
        return Array(slice)
    }

    private static func pad(_ bytes: [UInt8]) -> [UInt8] {
        Array(repeating: 0, count: max(0, 32 - bytes.count)) + bytes
    }

    private static func encodeInteger(_ magnitude: [UInt8]) -> [UInt8] {
        var value = trimLeadingZeros(magnitude)
        if let first = value.first, first & 0x80 != 0 { value.insert(0x00, at: 0) }
        return [DERTag.integer] + encodeLength(value.count) + value
    }

    private static func encodeLength(_ length: Int) -> [UInt8] {
        if length < 0x80 { return [UInt8(length)] }
        if length <= 0xFF { return [0x81, UInt8(length)] }
        return [0x82, UInt8((length >> 8) & 0xFF), UInt8(length & 0xFF)]
    }
}
