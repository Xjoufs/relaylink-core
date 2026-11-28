import Foundation

// MARK: - DER / BER 树
//
// 表达层选择：先把 ASN.1 解析成树，再由适配器按语义取值。
// 解析器不认识"证书""私钥"这些概念，它只知道 TLV。

public indirect enum DERNode: Sendable, Equatable {
    case constructed(tag: UInt8, children: [DERNode])
    case primitive(tag: UInt8, bytes: [UInt8])

    public var tag: UInt8 {
        switch self {
        case .constructed(let tag, _): return tag
        case .primitive(let tag, _):   return tag
        }
    }

    public var children: [DERNode] {
        if case .constructed(_, let children) = self { return children }
        return []
    }

    public var bytes: [UInt8] {
        if case .primitive(_, let bytes) = self { return bytes }
        return []
    }

    public func child(_ index: Int) -> DERNode? {
        let all = children
        return all.indices.contains(index) ? all[index] : nil
    }

    public func firstChild(tagged tag: UInt8) -> DERNode? {
        children.first { $0.tag == tag }
    }
}

public enum DERTag {
    public static let integer: UInt8 = 0x02
    public static let bitString: UInt8 = 0x03
    public static let octetString: UInt8 = 0x04
    public static let objectIdentifier: UInt8 = 0x06
    public static let sequence: UInt8 = 0x30
    public static let set: UInt8 = 0x31
    public static let contextZeroConstructed: UInt8 = 0xA0
    public static let contextOneConstructed: UInt8 = 0xA1
}

public enum DERError: Error, Equatable {
    case emptyInput
    case truncated(needed: Int, available: Int)
    case malformedLength
    case trailingBytes(Int)
    case missing(expected: String)
}

public enum DERParser {

    /// 解析单棵 TLV，返回节点与其末尾偏移。
    public static func parse(_ bytes: [UInt8],
                             from offset: Int = 0,
                             allowTrailing: Bool = false) throws -> (node: DERNode, end: Int) {
        guard offset < bytes.count else { throw DERError.emptyInput }

        var cursor = offset
        let tag = bytes[cursor]
        cursor += 1

        guard cursor < bytes.count else {
            throw DERError.truncated(needed: cursor + 1, available: bytes.count)
        }
        let lengthByte = bytes[cursor]
        cursor += 1

        let contentLength: Int
        if lengthByte & 0x80 == 0 {
            contentLength = Int(lengthByte)
        } else {
            let width = Int(lengthByte & 0x7F)
            guard width > 0, width <= 4, cursor + width <= bytes.count else {
                throw DERError.malformedLength
            }
            var value = 0
            for _ in 0..<width {
                value = (value << 8) | Int(bytes[cursor])
                cursor += 1
            }
            contentLength = value
        }

        guard contentLength >= 0, cursor + contentLength <= bytes.count else {
            throw DERError.truncated(needed: cursor + contentLength, available: bytes.count)
        }
        let contentEnd = cursor + contentLength
        let isConstructed = tag & 0x20 != 0

        if isConstructed {
            var children: [DERNode] = []
            var childCursor = cursor
            while childCursor < contentEnd {
                let parsed = try parse(bytes, from: childCursor)
                guard parsed.end <= contentEnd else { throw DERError.malformedLength }
                children.append(parsed.node)
                childCursor = parsed.end
            }
            return (.constructed(tag: tag, children: children), contentEnd)
        }

        let content = Array(bytes[cursor..<contentEnd])
        return (.primitive(tag: tag, bytes: content), contentEnd)
    }

    /// 严格解析整个缓冲区，尾随字节视为错误（用于单值输入）。
    public static func parseEntire(_ bytes: [UInt8]) throws -> DERNode {
        let parsed = try parse(bytes)
        guard parsed.end == bytes.count else {
            throw DERError.trailingBytes(bytes.count - parsed.end)
        }
        return parsed.node
    }
}

// MARK: - 证书 / 密钥的形状识别
//
// 不去"猜"某个具体结构的位置，而是按形状找：证书 = 三个孩子的 SEQUENCE，
// 第一个是 TBSCertificate（构造型），第二个是算法标识（构造型），
// 第三个是签名值（BIT STRING）。这样 PKCS#7 容器与裸 DER 都能用。

public enum CertificateShape {

    public static func findCertificate(in node: DERNode) -> DERNode? {
        if let subject = asCertificate(node) { return subject }
        for child in node.children {
            if let found = findCertificate(in: child) { return found }
        }
        return nil
    }

    private static func asCertificate(_ node: DERNode) -> DERNode? {
        guard node.tag == DERTag.sequence else { return nil }
        let parts = node.children
        guard parts.count == 3,
              parts[0].tag == DERTag.sequence,
              parts[1].tag == DERTag.sequence,
              parts[2].tag == DERTag.bitString
        else { return nil }
        return node
    }

    /// TBSCertificate → SubjectPublicKeyInfo → BIT STRING → 0x04‖X‖Y
    public static func subjectPublicKeyPoint(of certificate: DERNode) -> [UInt8]? {
        guard let tbs = certificate.child(0) else { return nil }
        guard let spki = tbs.children.last(where: { $0.tag == DERTag.sequence && $0.children.count == 2 }) else {
            return nil
        }
        guard let bits = spki.child(1), bits.tag == DERTag.bitString else { return nil }
        let raw = bits.bytes
        // BIT STRING 首字节是未使用位数，P-256 公钥固定为 0x00 + 65 字节点
        guard raw.count == 66, raw[0] == 0x00, raw[1] == 0x04 else { return nil }
        return Array(raw[1...])
    }
}

public enum PrivateKeyShape {

    /// PKCS#8 → ECPrivateKey(SEC1)：取出 32 字节私钥标量与可选公钥点。
    public static func scalar(fromPKCS8 node: DERNode) throws -> (scalar: [UInt8], point: [UInt8]?) {
        guard node.tag == DERTag.sequence else { throw DERError.missing(expected: "PKCS#8 SEQUENCE") }
        guard let inner = node.firstChild(tagged: DERTag.octetString) else {
            throw DERError.missing(expected: "PKCS#8 privateKey OCTET STRING")
        }
        let sec1 = try DERParser.parseEntire(inner.bytes)
        guard sec1.tag == DERTag.sequence else { throw DERError.missing(expected: "ECPrivateKey SEQUENCE") }

        guard let scalarNode = sec1.firstChild(tagged: DERTag.octetString) else {
            throw DERError.missing(expected: "ECPrivateKey privateKey OCTET STRING")
        }
        var scalar = scalarNode.bytes
        if scalar.count > 32 { scalar = Array(scalar.suffix(32)) }
        guard scalar.count == 32 else { throw DERError.missing(expected: "P-256 scalar") }

        let pointNode = sec1.firstChild(tagged: DERTag.contextOneConstructed)
        let point: [UInt8]?
        if let bits = pointNode?.firstChild(tagged: DERTag.bitString) {
            let raw = bits.bytes
            point = (raw.count == 66 && raw[0] == 0x00) ? Array(raw[1...]) : nil
        } else {
            point = nil
        }
        return (scalar, point)
    }
}
