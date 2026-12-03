import io

# 1) 参数解析加进 IAP2Payload
p = "Sources/RelayLink/IAP2Payload.swift"
s = io.open(p, encoding="utf-8").read()
old = """    /// 0xFFFB 定位信息的负载：每条语句一个编号 0 的文本参数。"""
new = """    /// 反向解析：把消息体拆成参数表。长度字段包含它自己的 4 字节头。
    public static func parse(_ body: [UInt8]) -> [(identifier: UInt16, data: [UInt8])] {
        var result: [(identifier: UInt16, data: [UInt8])] = []
        var offset = 0
        while offset + 4 <= body.count {
            let total = Int(body[offset]) << 8 | Int(body[offset + 1])
            let identifier = UInt16(body[offset + 2]) << 8 | UInt16(body[offset + 3])
            guard total >= 4, offset + total <= body.count else { return result }
            result.append((identifier, Array(body[(offset + 4)..<(offset + total)])))
            offset += total
        }
        return result
    }

    /// 取编号 0 的第一个参数（挑战、证书、签名都装在这里）。
    public static func firstParameter(_ body: [UInt8], identifier: UInt16 = 0) -> [UInt8]? {
        parse(body).first { $0.identifier == identifier }?.data
    }

    /// 0xFFFB 定位信息的负载：每条语句一个编号 0 的文本参数。"""
assert s.count(old) == 1
s = s.replace(old, new, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)

# 2) 证书与签名要包成参数；挑战要从参数里解
p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

old = """                    let chain = try await backend.certificate()
                    self.send(SessionMessage.certificate.rawValue, body: chain)
                    self.note("回证书 \\(chain.count)B")"""
new = """                    let chain = try await backend.certificate()
                    // 证书/签名也是参数：编号 0 + 数据，裸字节宿主认不出来。
                    self.send(SessionMessage.certificate.rawValue, body: IAP2Payload.parameter(0, chain))
                    self.note("回证书 \\(chain.count)B")"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

old = """            guard message.body.count == 32 else {
                note("挑战长度不对：\\(message.body.count)")
                send(SessionMessage.authenticationFailed.rawValue, body: [0x03])
                return
            }"""
new = """            let challenge = IAP2Payload.firstParameter(message.body) ?? message.body
            guard challenge.count == 32 else {
                note("挑战长度不对：\\(challenge.count)")
                send(SessionMessage.authenticationFailed.rawValue, body: [0x03])
                return
            }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

old = """                    let signature = try await backend.sign(digest: message.body)
                    self.send(SessionMessage.challengeResponse.rawValue, body: signature)
                    self.note("回签名 \\(signature.count)B")"""
new = """                    let signature = try await backend.sign(digest: challenge)
                    self.send(SessionMessage.challengeResponse.rawValue, body: IAP2Payload.parameter(0, signature))
                    self.note("回签名 \\(signature.count)B")"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 0xAA03 实际叫 challengeResponse，签名走它；发送处也统一成参数（上面已改）
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("auth params ok")
