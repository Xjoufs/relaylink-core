import XCTest
@testable import RelayLink

final class AckLedgerTests: XCTestCase {

    private func ledger(window: Int = 1) -> AckLedger {
        AckLedger(windowSize: window, retransmitAfter: .milliseconds(2000), maximumRetransmits: 3)
    }

    func testWindowIsEnforced() {
        var book = ledger(window: 1)
        let now = ContinuousClock.Instant.now
        XCTAssertTrue(book.record(Frame(control: .ack, sequence: 0, acknowledgement: 0), at: now))
        XCTAssertFalse(book.record(Frame(control: .ack, sequence: 1, acknowledgement: 0), at: now))
    }

    func testCumulativeAcknowledgementClearsPrefix() {
        var book = ledger(window: 8)
        let now = ContinuousClock.Instant.now
        for sequence in UInt8(0)...UInt8(4) {
            XCTAssertTrue(book.record(Frame(control: .ack, sequence: sequence, acknowledgement: 0), at: now))
        }
        XCTAssertEqual(book.inFlightCount, 5)
        XCTAssertEqual(book.acknowledge(through: 2), 3)
        XCTAssertEqual(book.inFlightCount, 2)
    }

    /// 序号按 256 回绕，跨零点的确认不能被误判。
    func testWrappedAcknowledgement() {
        var book = ledger(window: 8)
        let now = ContinuousClock.Instant.now
        for sequence in [UInt8(254), 255, 0, 1] {
            XCTAssertTrue(book.record(Frame(control: .ack, sequence: sequence, acknowledgement: 0), at: now))
        }
        XCTAssertEqual(book.acknowledge(through: 0), 3)   // 254, 255, 0
        XCTAssertEqual(book.inFlightCount, 1)
    }

    func testSweepRetransmitsThenGivesUp() {
        var book = ledger(window: 4)
        let start = ContinuousClock.Instant.now
        XCTAssertTrue(book.record(Frame(control: .ack, sequence: 3, acknowledgement: 0), at: start))

        var sweep = book.sweep(at: start + .milliseconds(500))
        XCTAssertTrue(sweep.isEmpty)

        sweep = book.sweep(at: start + .milliseconds(2500))
        XCTAssertEqual(sweep.retransmit.map(\.sequence), [3])       // 第 2 次发送
        XCTAssertTrue(sweep.exhausted.isEmpty)

        sweep = book.sweep(at: start + .seconds(30))
        XCTAssertEqual(sweep.retransmit.map(\.sequence), [3])       // 第 3 次发送，用尽
        XCTAssertTrue(sweep.exhausted.isEmpty)

        sweep = book.sweep(at: start + .seconds(60))
        XCTAssertEqual(sweep.exhausted.map(\.sequence), [3], "超过重试上限必须判链路死")
        XCTAssertEqual(book.inFlightCount, 0)
    }

    func testProbeGivesUpAfterAttempts() {
        var probe = DetectionProbe(profile: .init(probe: [0xAA, 0xBB], attempts: 2, timeout: .milliseconds(100)))
        let start = ContinuousClock.Instant.now

        XCTAssertEqual(probe.outbound(now: start), [0xAA, 0xBB])
        XCTAssertEqual(probe.phase, .awaitingEcho)

        XCTAssertEqual(probe.outbound(now: start + .milliseconds(50)), [])
        XCTAssertEqual(probe.outbound(now: start + .milliseconds(150)), [0xAA, 0xBB])
        XCTAssertEqual(probe.outbound(now: start + .milliseconds(400)), [])
        XCTAssertEqual(probe.phase, .gaveUp)
    }

    func testProbeEstablishesOnEcho() {
        var probe = DetectionProbe(profile: .init(probe: [0xAA, 0xBB], attempts: 3, timeout: .milliseconds(100)))
        let now = ContinuousClock.Instant.now
        _ = probe.outbound(now: now)
        probe.receive([0xAA, 0xBB, 0xCC])
        XCTAssertEqual(probe.phase, .established)
    }
}

final class SignatureEncodingTests: XCTestCase {

    func testRawToDERAndBack() throws {
        var raw = [UInt8](repeating: 0, count: 64)
        raw[31] = 0x7F                       // r 的最高字节置位，DER 必须插入 0x00 前导
        raw[63] = 0x01                       // s 很小，回来时要左侧补零

        let der = try ECDSAEncoding.der(fromRaw: raw)
        let restored = try ECDSAEncoding.raw(fromDER: der)
        XCTAssertEqual(restored, raw)
    }

    func testMalformedDERIsRejected() {
        XCTAssertThrowsError(try ECDSAEncoding.raw(fromDER: [0x30, 0x00]))
        XCTAssertThrowsError(try ECDSAEncoding.raw(fromDER: []))
    }

    func testShortRawIsRejected() {
        XCTAssertThrowsError(try ECDSAEncoding.der(fromRaw: [1, 2, 3]))
    }
}

final class DERTests: XCTestCase {

    func testParsesNestedStructure() throws {
        // SEQUENCE { INTEGER 1, OCTET STRING [0xDE, 0xAD] }
        let bytes: [UInt8] = [0x30, 0x07, 0x02, 0x01, 0x01, 0x04, 0x02, 0xDE, 0xAD]
        let node = try DERParser.parseEntire(bytes)
        XCTAssertEqual(node.tag, DERTag.sequence)
        XCTAssertEqual(node.children.count, 2)
        XCTAssertEqual(node.children[1].bytes, [0xDE, 0xAD])
    }

    func testLongFormLength() throws {
        // SEQUENCE, 长度 0x0100，内容全 0
        var bytes: [UInt8] = [0x30, 0x82, 0x02, 0x58]
        bytes.append(contentsOf: [UInt8](repeating: 0, count: 0x258))
        let node = try DERParser.parseEntire(bytes)
        // 内容全是 0x00：每个 0x00 被解成"标签 0、长度 0"的两字节空 TLV。
        XCTAssertEqual(node.children.count, 0x258 / 2)
    }

    func testTruncatedInputThrows() {
        let bytes: [UInt8] = [0x30, 0x10, 0x02, 0x01]
        XCTAssertThrowsError(try DERParser.parse(bytes))
    }
}
