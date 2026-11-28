import XCTest
@testable import RelayLink

final class FrameTests: XCTestCase {

    private let profile = LinkProfile.capturePending

    func testRoundTripPreservesFields() throws {
        let original = Frame(control: [.syn, .ack], sequence: 7, acknowledgement: 3, payload: [0xFF, 0xFB, 0x01])
        let encoded = try FrameEncoder.encode(original, profile: profile)

        var decoder = FrameDecoder(profile: profile)
        decoder.ingest(encoded)

        guard case .frame(let decoded) = decoder.next() else {
            return XCTFail("应当解出一帧")
        }
        XCTAssertEqual(decoded, original)
        XCTAssertEqual(decoder.bufferedByteCount, 0)
    }

    /// 半帧必须天然存活在缓冲里：这是"拉取式解码器"相对"回调式"的核心好处。
    func testPartialFeedSurvivesUntilComplete() throws {
        let encoded = try FrameEncoder.encode(
            Frame(control: .ack, sequence: 1, acknowledgement: 0, payload: [1, 2, 3, 4, 5]),
            profile: profile
        )

        var decoder = FrameDecoder(profile: profile)
        for byte in encoded.dropLast(2) {
            decoder.ingest([byte])
            XCTAssertEqual(decoder.next(), .incomplete)
        }
        decoder.ingest(Array(encoded.suffix(2)))
        guard case .frame = decoder.next() else {
            return XCTFail("补齐后应当成帧")
        }
    }

    func testCorruptedChecksumIsReportedAndStreamResynchronises() throws {
        let good = try FrameEncoder.encode(
            Frame(control: .ack, sequence: 2, acknowledgement: 0, payload: [9, 9]),
            profile: profile
        )
        var broken = good
        broken[broken.count - 1] ^= 0xFF

        var decoder = FrameDecoder(profile: profile)
        decoder.ingest(broken + good)

        guard case .corrupted(.checksumMismatch) = decoder.next() else {
            return XCTFail("应当报校验失败")
        }

        // 丢一字节后需要重新找起始字节，中间可能夹着若干 badStartByte。
        var frames = 0
        for _ in 0..<32 {
            switch decoder.next() {
            case .frame:      frames += 1
            case .incomplete: break
            case .corrupted:  continue
            }
            if frames > 0 { break }
        }
        XCTAssertEqual(frames, 1, "应当重新对齐并解出后面那一帧")
    }

    func testGarbageBeforeFrameIsCounted() throws {
        let good = try FrameEncoder.encode(
            Frame(control: .ack, sequence: 0, acknowledgement: 0, payload: []),
            profile: profile
        )
        var decoder = FrameDecoder(profile: profile)
        decoder.ingest([0x00, 0x01, 0x02] + good)

        guard case .corrupted(.badStartByte) = decoder.next() else {
            return XCTFail("应当报起始字节错")
        }
        guard case .frame = decoder.next() else {
            return XCTFail("应当跳过噪声成帧")
        }
        XCTAssertEqual(decoder.discardedByteCount, 3)
    }

    func testPayloadOverLimitIsRejected() {
        let oversized = Frame(control: .ack, sequence: 0, acknowledgement: 0,
                              payload: Array(repeating: 0, count: Int(profile.negotiation.maximumPayload) + 1))
        XCTAssertThrowsError(try FrameEncoder.encode(oversized, profile: profile))
    }

    /// 金标向量：空载荷帧。改任何一处编解码数学都会让它失败。
    func testGoldenVectorEmptyPayload() throws {
        let bytes = try FrameEncoder.encode(
            Frame(control: [.ack], sequence: 1, acknowledgement: 0, payload: []),
            profile: profile
        )
        XCTAssertEqual(bytes, [0xFF, 0x00, 0x05, 0x40, 0x01, 0x00, 0xE2, 0x00])
        XCTAssertEqual(CRC16.ccitt([0x40, 0x01, 0x00]), 0xE200)
    }
}
