//
//  RelayLink 端到端模拟器
//
//  目的：在没有 iPhone、没有 MFi 凭据、没有 Xcode 的机器上，把整条链路按真实字节跑一遍。
//  替换掉的只有两端最外面的那一层：
//    · 宿主（iPhone）那一侧 → Host 结构体，自己做帧编解码；
//    · 配件（虚拟 USB 设备）那一侧 → Accessory 结构体，内部用的是库里的 Session/Director。
//  中间的 FrameEncoder / FrameDecoder / CRC16 / Session 状态机 / Director / NMEA 全是库里的真代码。
//
//  没有替换掉的：IdentityVault（需要 Security 框架和真凭据）——用 FixtureSigner 产生 64 字节假签名，
//  只证明"收到 32 字节挑战会回 64 字节"，不证明签名正确；签名编码层（DER↔raw）单独验。
//
import Foundation
import RelayLink

// MARK: - 断言

final class Checker {
    private(set) var failures = 0

    func expect(_ condition: Bool, _ label: String) {
        print(condition ? "  ✅ \(label)" : "  ❌ \(label)")
        if !condition { failures += 1 }
    }

    func expectEqual<T: Equatable>(_ lhs: T, _ rhs: T, _ label: String) {
        if lhs == rhs {
            print("  ✅ \(label)")
        } else {
            print("  ❌ \(label)  期望 \(rhs)  实际 \(lhs)")
            failures += 1
        }
    }
}

final class ByteBox: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [UInt8] = []

    func append(_ bytes: [UInt8]) {
        lock.lock()
        storage += bytes
        lock.unlock()
    }

    func drain() -> [UInt8] {
        lock.lock()
        let copy = storage
        storage = []
        lock.unlock()
        return copy
    }
}

// MARK: - 小工具

func hex(_ bytes: [UInt8]) -> String {
    bytes.map { String(format: "%02X", $0) }.joined(separator: " ")
}

func messageID(of payload: [UInt8]) -> SessionMessage? {
    guard payload.count >= 2 else { return nil }
    return SessionMessage(rawValue: UInt16(payload[0]) << 8 | UInt16(payload[1]))
}

/// 共用的一端：解码器 + 发送序号 + 待确认号。
struct Peer {
    let profile: LinkProfile
    var decoder: FrameDecoder
    var sequence: UInt8 = 0
    var acknowledgement: UInt8 = 0

    init(profile: LinkProfile) {
        self.profile = profile
        self.decoder = FrameDecoder(profile: profile)
    }

    mutating func ingest(_ bytes: [UInt8]) -> [Frame] {
        decoder.ingest(bytes)
        var frames: [Frame] = []
        while true {
            switch decoder.next() {
            case .frame(let frame):
                frames.append(frame)
            case .incomplete:
                return frames
            case .corrupted(let failure):
                print("  ! 帧损坏 \(failure)")
            }
        }
    }

    mutating func encode(_ message: SessionMessage, body: [UInt8] = []) throws -> [UInt8] {
        let frame = Frame(
            control: [.ack],
            sequence: sequence,
            acknowledgement: acknowledgement,
            payload: message.wireBytes + body
        )
        sequence &+= 1
        return try FrameEncoder.encode(frame, profile: profile)
    }
}

// MARK: - 报文体（占位编码，见 SPEC.md §3）

enum Body {
    /// 真实 iAP2 identification 是 1..22 号参数的定长表，字段排布必须靠抓包确认。
    /// 这里用 tag+len+value 的占位 TLV，只保证"配件声明了什么"在模拟里可见。
    static func identification(
        name: String,
        model: String,
        manufacturer: String,
        serial: String,
        sends: [UInt8],
        receives: [UInt8]
    ) -> [UInt8] {
        var out: [UInt8] = []
        func put(_ tag: UInt8, _ value: [UInt8]) {
            out.append(tag)
            out.append(UInt8(clamping: value.count))
            out.append(contentsOf: value)
        }
        put(1, Array(name.utf8))          // 名称
        put(2, Array(model.utf8))         // 型号
        put(3, Array(manufacturer.utf8))  // 厂商
        put(4, Array(serial.utf8))        // 序列号
        put(6, sends)                     // MessagesSentByAccessory
        put(7, receives)                  // MessagesReceivedFromDevice
        put(22, Array("GPS:17/18".utf8))  // LocationInformationComponent 占位
        return out
    }
}

/// 无凭据环境的替身：只满足"32 字节挑战 → 64 字节应答"的形状约束。
enum FixtureSigner {
    static func respond(to challenge: [UInt8]) -> [UInt8] {
        let source = challenge.isEmpty ? [0] : challenge
        return (0..<64).map { index in
            source[index % source.count] &+ UInt8(truncatingIfNeeded: index &* 17)
        }
    }
}

// MARK: - 配件侧

struct Accessory {
    var peer: Peer
    var session = Session()
    var director = Director(mode: .passive)
    var jitter = JitterSource()
    let base = Position(latitude: 31.230_400, longitude: 121.473_700, altitude: 12.0)

    init(profile: LinkProfile) {
        self.peer = Peer(profile: profile)
    }

    /// 宿主字节 → 配件要发回去的字节。
    mutating func onHostBytes(_ bytes: [UInt8]) throws -> [UInt8] {
        var outbound: [UInt8] = []
        for frame in peer.ingest(bytes) {
            peer.acknowledgement = frame.sequence
            guard let message = messageID(of: frame.payload) else {
                print("  ~ 裸帧 seq=\(frame.sequence) \(frame.control.names)")
                continue
            }
            let body = Array(frame.payload.dropFirst(2))
            print("  → 配件收到 \(message)  \(body.count)B")
            outbound += try respond(to: message, body: body)
        }
        return outbound
    }

    private mutating func respond(to message: SessionMessage, body: [UInt8]) throws -> [UInt8] {
        switch message {
        case .startIdentification:
            let payload = Body.identification(
                name: "Relay Link Loopback",
                model: "RL-SIM",
                manufacturer: "Clean Room Bench",
                serial: "RL-SIM-0001",
                sends: [SessionMessage.locationInformation.wireBytes[1]],
                receives: [SessionMessage.startLocation.wireBytes[1],
                           SessionMessage.stopLocation.wireBytes[1]]
            )
            return try peer.encode(.identificationInformation, body: payload)

        case .certificateRequest:
            // 真证书是 PKCS#7 容器；这里回一段形状正确的 DER 占位。
            return try peer.encode(
                .certificate,
                body: [0x30, 0x0A, 0x02, 0x01, 0x01, 0x02, 0x01, 0x01, 0x02, 0x01, 0x01, 0x02, 0x01, 0x01]
            )

        case .challenge:
            let response = FixtureSigner.respond(to: body)
            print("  ~ 挑战 \(body.count)B → 假签名 \(response.count)B（真机走 IdentityVault）")
            return try peer.encode(.challengeResponse, body: response)

        case .identificationAccepted, .identificationRejected,
             .authenticationSucceeded, .authenticationFailed,
             .startLocation, .stopLocation:
            guard let event = Session.event(for: message) else { return [] }
            return try apply(session.handle(event))

        default:
            print("  ~ \(message) 不改变会话状态")
            return []
        }
    }

    mutating func apply(_ effects: [Session.Effect]) throws -> [UInt8] {
        var outbound: [UInt8] = []
        for effect in effects {
            switch effect {
            case .beginPositionFeed:
                director.mode = .injecting(base)
                print("  · 效果 开始合成定位流")
            case .suspendPositionFeed:
                director.mode = .passive
                print("  · 效果 停止合成定位流")
            case .degradeFixQuality:
                director.mode = .degraded
                print("  · 效果 把定位质量降级")
            case .emitVoidSentences:
                let sentences = director.payload(at: Date(), jitter: &jitter)
                print("  · 效果 发空语句 \(sentences.count) 条")
                outbound += try peer.encode(
                    .locationInformation,
                    body: Array(sentences.joined(separator: "\r\n").utf8)
                )
            case .resetLink:
                let rst = Frame(control: [.rst], sequence: peer.sequence, acknowledgement: peer.acknowledgement)
                print("  · 效果 发 RST 摘除配件")
                outbound += try FrameEncoder.encode(rst, profile: peer.profile)
            case .releaseAccessory:
                print("  · 效果 释放虚拟配件句柄")
            case .note(let text):
                print("  · 备注 \(text)")
            }
        }
        return outbound
    }

    /// 本地事件（不是从宿主来的），例如握手完成、用户点了停止注入。
    mutating func local(_ event: Session.Event) throws -> [UInt8] {
        try apply(session.handle(event))
    }

    /// 定位流的一次驱动：一个 0xFFFB 帧，载荷是若干条 NMEA。
    mutating func tick(at date: Date) throws -> [UInt8] {
        guard session.phase == .streaming else { return [] }
        let sentences = director.payload(at: date, jitter: &jitter)
        return try peer.encode(
            .locationInformation,
            body: Array(sentences.joined(separator: "\r\n").utf8)
        )
    }
}

// MARK: - 宿主侧

struct Host {
    var peer: Peer

    init(profile: LinkProfile) {
        self.peer = Peer(profile: profile)
    }

    mutating func emit(_ message: SessionMessage, body: [UInt8] = []) throws -> [UInt8] {
        try peer.encode(message, body: body)
    }

    mutating func receive(_ bytes: [UInt8]) -> [(SessionMessage, [UInt8])] {
        var messages: [(SessionMessage, [UInt8])] = []
        for frame in peer.ingest(bytes) {
            guard let message = messageID(of: frame.payload) else {
                print("  ~ 宿主收到裸帧 \(frame.control.names)")
                continue
            }
            messages.append((message, Array(frame.payload.dropFirst(2))))
        }
        return messages
    }
}

// MARK: - 场景

let check = Checker()
let profile = LinkProfile.capturePending

print("== RelayLink 端到端模拟 ==")
print("链路参数: version=\(profile.negotiation.version) window=\(profile.negotiation.receiveWindow) "
    + "maxPayload=\(profile.negotiation.maximumPayload) retransmit=\(profile.negotiation.retransmitAfter) "
    + "cumAck=\(profile.negotiation.cumulativeAckInterval) maxRetrans=\(profile.negotiation.maximumRetransmits)")
print("")

var host = Host(profile: profile)
var accessory = Accessory(profile: profile)

print("---- 0. 探测握手 ----")
let opened = try accessory.local(.linkOpened)
check.expect(opened.isEmpty, "linkOpened 只改状态不回包")
check.expectEqual(accessory.session.phase, .negotiating, "链路建立后进入 negotiating")

@discardableResult
func exchange(_ title: String, _ bytes: [UInt8]) throws -> [(SessionMessage, [UInt8])] {
    print("\n[宿主] \(title)  发出 \(bytes.count)B")
    let reply = try accessory.onHostBytes(bytes)
    guard !reply.isEmpty else { return [] }
    print("[配件] 回 \(reply.count)B  \(hex(reply))")
    let messages = host.receive(reply)
    for (message, body) in messages {
        print("         ↳ \(message)  \(body.count)B")
    }
    return messages
}

print("\n---- 1. 识别 ----")
let identification = try exchange("StartIdentification 0x1D00", host.emit(.startIdentification))
check.expect(identification.map(\.0) == [.identificationInformation], "配件用 0x1D01 应答")

let accepted = try exchange("IdentificationAccepted 0x1D02", host.emit(.identificationAccepted))
check.expect(accepted.isEmpty, "0x1D02 不产生回包")
check.expectEqual(accessory.session.phase, .authenticating, "收到 0x1D02 后进入 authenticating")

print("\n---- 2. 鉴权 ----")
let challengeBytes = (0..<32).map { UInt8(($0 &* 7 &+ 3) & 0xFF) }
let certificate = try exchange("CertificateRequest 0xAA00", host.emit(.certificateRequest))
check.expect(certificate.map(\.0) == [.certificate], "配件用 0xAA01 回证书")

let response = try exchange("Challenge 0xAA02 (32B)", host.emit(.challenge, body: challengeBytes))
check.expect(response.map(\.0) == [.challengeResponse], "配件用 0xAA03 回应挑战")
check.expectEqual(response.first?.1.count ?? 0, 64, "应答 64 字节 raw R‖S")

let authenticated = try exchange("AuthenticationSucceeded 0xAA05", host.emit(.authenticationSucceeded))
check.expect(authenticated.isEmpty, "0xAA05 不产生回包")
check.expectEqual(accessory.session.phase, .ready, "认证完成，进入 ready")

print("\n---- 3. 定位订阅 ----")
let subscribed = try exchange("StartLocation 0xFFFA", host.emit(.startLocation))
check.expectEqual(accessory.session.phase, .streaming, "进入 streaming（0xFFFA 只建流不回包）")

var locationFrames: [(SessionMessage, [UInt8])] = []
for index in 0..<3 {
    let date = Date(timeIntervalSince1970: 1_764_320_000 + Double(index * 10))
    let bytes = try accessory.tick(at: date)
    let messages = host.receive(bytes)
    locationFrames += messages
    let text = messages.first.map { String(decoding: $0.1, as: UTF8.self) } ?? ""
    print("\n[配件] 0xFFFB #\(index + 1)  \(bytes.count)B")
    for line in text.split(separator: "\r\n") {
        print("         \(line)")
    }
}
check.expectEqual(locationFrames.count, 3, "三个 0xFFFB 帧")
check.expect(locationFrames.allSatisfy { $0.0 == .locationInformation }, "全部是 locationInformation")
let firstText = locationFrames.first.map { String(decoding: $0.1, as: UTF8.self) } ?? ""
check.expect(firstText.contains("$GPGGA,"), "载荷含 GGA 语句")
check.expect(firstText.contains("$GPRMC,"), "载荷含 RMC 语句")

let stopped = try exchange("StopLocation 0xFFFC", host.emit(.stopLocation))
check.expectEqual(accessory.session.phase, .ready, "退订回到 ready")

print("\n---- 4. 撤除阶梯 ----")
let steps: [(String, Session.Event)] = [
    ("dismantleRequested", .dismantleRequested),
    ("dismantleStep → retireSentences", .dismantleStep),
    ("dismantleStep → resetLink", .dismantleStep),
    ("dismantleStep → awaitNativeFix", .dismantleStep),
    ("nativeFixRestored", .nativeFixRestored)
]
var sawRST = false
var sawVoid = false
for (title, event) in steps {
    let stageName = accessory.session.stage.map { String(describing: $0) } ?? "nil"
    print("\n[本地事件] \(title)   当前 stage=\(stageName)")
    let bytes = try accessory.local(event)
    guard !bytes.isEmpty else { continue }
    print("[配件] 发出 \(bytes.count)B  \(hex(bytes))")
    var decoder = FrameDecoder(profile: profile)
    decoder.ingest(bytes)
    while case .frame(let frame) = decoder.next() {
        if frame.control.contains(.rst) { sawRST = true }
        if let message = messageID(of: frame.payload), message == .locationInformation { sawVoid = true }
    }
    for (message, body) in host.receive(bytes) {
        let text = String(decoding: body, as: UTF8.self).replacingOccurrences(of: "\r\n", with: " | ")
        print("         ↳ \(message)  \(body.count)B  \(text)")
    }
}
check.expect(sawVoid, "降级阶段发出空语句（GGA quality=0 / RMC status=V）")
check.expect(sawRST, "重置阶段发出 RST 帧")
check.expectEqual(accessory.session.phase, .dormant, "nativeFixRestored 之后回到 dormant")

print("\n---- 5. 帧编解码往返 ----")
var roundTripOK = true
for length in [0, 1, 2, 7, 63, 255, 1024, 4096] {
    let payload = (0..<length).map { UInt8(($0 &* 31 &+ 5) & 0xFF) }
    let frame = Frame(control: [.ack], sequence: UInt8(length & 0xFF), acknowledgement: 0x11, payload: payload)
    do {
        let bytes = try FrameEncoder.encode(frame, profile: profile)
        var decoder = FrameDecoder(profile: profile)
        decoder.ingest(bytes)
        guard case .frame(let decoded) = decoder.next(), decoded == frame else {
            print("  ! 长度 \(length) 往返失败")
            roundTripOK = false
            continue
        }
        if bytes.count != payload.count + 8 {
            print("  ! 长度 \(length) 开销不是 8 字节（\(bytes.count - payload.count)）")
            roundTripOK = false
        }
    } catch {
        print("  ! 长度 \(length) 编码抛错 \(error)")
        roundTripOK = false
    }
}
check.expect(roundTripOK, "0/1/2/7/63/255/1024/4096 字节载荷全部往返一致且固定 8 字节开销")

print("\n---- 6. NMEA 校验和 ----")
check.expectEqual(NMEA.checksum("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"), "47", "GGA 校验和")
check.expectEqual(NMEA.checksum("GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W"), "6A", "RMC 校验和")

print("\n---- 7. 签名编码往返（不依赖 Security）----")
do {
    let raw = (0..<64).map { UInt8(($0 &* 37 &+ 11) & 0xFF) }
    let der = try ECDSAEncoding.der(fromRaw: raw)
    let back = try ECDSAEncoding.raw(fromDER: der)
    check.expectEqual(back, raw, "raw → DER → raw 无损（\(raw.count)B ↔ \(der.count)B）")
} catch {
    check.expect(false, "签名编码往返抛错 \(error)")
}

print("\n---- 8. actor Channel ----")
let box = ByteBox()
let channel = Channel(profile: profile, wiring: .init(write: { bytes in box.append(bytes) }))
let sentSequence = await channel.send(control: [.ack], payload: SessionMessage.startLocation.wireBytes)
check.expect(sentSequence != nil, "Channel.send 返回序号 \(sentSequence.map(String.init) ?? "nil")")

var channelDecoder = FrameDecoder(profile: profile)
channelDecoder.ingest(box.drain())
if case .frame(let outbound) = channelDecoder.next() {
    check.expectEqual(messageID(of: outbound.payload), .startLocation, "写出去的首帧是 0xFFFA")
    let ack = Frame(control: [.ack], sequence: 0, acknowledgement: outbound.sequence)
    let ackBytes = try FrameEncoder.encode(ack, profile: profile)
    let failures = await channel.ingest(ackBytes)
    check.expect(failures.isEmpty, "回灌 ACK 帧没有解码失败")
    // ingest 看到帧里的 acknowledgement 就顺手销账了（见 Channel.ingest），所以这里直接查在途数。
    let afterIngest = await channel.inFlight
    check.expectEqual(afterIngest, 0, "收到 ACK 帧后在途帧清零")
    let released = await channel.noteAcknowledgement(outbound.sequence)
    check.expectEqual(released, 0, "再销一次是幂等的（返回 0）")
} else {
    check.expect(false, "Channel 没有写出可解码的帧")
}

print("\n---- 9. 探测握手 ----")
var probe = DetectionProbe(profile: profile.detection)
let now = ContinuousClock.now
let probeBytes = probe.outbound(now: now)
check.expectEqual(probeBytes.count, profile.detection.probe.count, "探测包长度 \(probeBytes.count)B")
probe.receive(profile.detection.probe)
check.expectEqual(probe.phase, .established, "回显探测包后 established")

print("")
if check.failures == 0 {
    print("== 全部通过 ==")
} else {
    print("== \(check.failures) 项未通过 ==")
    exit(1)
}
