import XCTest
@testable import RelayLink

/// 这一组测试的对象是"设备进程 ↔ 芯片"这条链路的**线格式**，
/// 不是芯片行为本身——芯片得用真板子验，见 firmware/ 与 Tools/coprocessor-bench.py。
final class SigningBackendTests: XCTestCase {

    struct StubChannel: SignatureChannel {
        let respond: @Sendable ([UInt8]) throws -> [UInt8]
        func exchange(_ request: [UInt8]) async throws -> [UInt8] { try respond(request) }
    }

    private let certificate = [UInt8](repeating: 0xC3, count: 1234)
    private let signature = [UInt8](repeating: 0x7E, count: 64)

    // MARK: 线格式

    func testRequestHeaderIsFixedSize() throws {
        let request = try SignatureRelayCodec.encodeRequest(
            op: .sign, payload: [UInt8](repeating: 0xAB, count: 32)
        )
        XCTAssertEqual(request.count, SignatureRelayCodec.headerBytes + 32)
        XCTAssertEqual(Array(request[0..<2]), [0x52, 0x4C])
        XCTAssertEqual(request[2], SignatureRelayOp.sign.rawValue)
        XCTAssertEqual(request[3], 0x00)
        XCTAssertEqual(request[4], 0x20)
    }

    func testCertificateRequestHasNoPayload() throws {
        let request = try SignatureRelayCodec.encodeRequest(op: .certificate)
        XCTAssertEqual(request, [0x52, 0x4C, 0x01, 0x00, 0x00])
    }

    func testResponseParsingRejectsTruncatedPayload() {
        // 声明 32 字节，实际只给了 4 字节。
        let bytes: [UInt8] = [0x00, 0x00, 0x20, 0xAA, 0xBB, 0xCC, 0xDD]
        XCTAssertThrowsError(try SignatureRelayCodec.parseResponse(bytes)) { error in
            guard case SigningBackendError.malformedResponse = error else {
                return XCTFail("期望 malformedResponse，实际 \(error)")
            }
        }
    }

    func testResponseParsingRejectsShortHeader() {
        XCTAssertThrowsError(try SignatureRelayCodec.parseResponse([0x00, 0x02]))
    }

    func testResponseRoundTrip() throws {
        let encoded = SignatureRelayCodec.encodeResponse(status: 0, payload: signature)
        let (status, payload) = try SignatureRelayCodec.parseResponse(encoded)
        XCTAssertEqual(status, 0)
        XCTAssertEqual(payload, signature)
    }

    // MARK: 后端行为

    func testCertificateServedFromChannel() async throws {
        let backend = RelaySigningBackend(channel: StubChannel { _ in
            SignatureRelayCodec.encodeResponse(status: 0, payload: self.certificate)
        })
        let chain = try await backend.certificate()
        XCTAssertEqual(chain, certificate)
    }

    func testCachedCertificateSkipsChannel() async throws {
        // 通道一旦被调用就炸，能过说明走的是缓存。
        let backend = RelaySigningBackend(
            channel: StubChannel { _ in throw SigningBackendError.transport("不该被调用") },
            cachedCertificate: certificate
        )
        let chain = try await backend.certificate()
        XCTAssertEqual(chain, certificate)
    }

    func testSignRejectsWrongDigestLengthBeforeTouchingChannel() async {
        let backend = RelaySigningBackend(channel: StubChannel { _ in
            XCTFail("摘要长度不对时不该发包")
            return []
        })
        do {
            _ = try await backend.sign(digest: [0x01, 0x02])
            XCTFail("应当抛错")
        } catch {
            XCTAssertEqual(error as? SigningBackendError, .wrongDigestLength(2))
        }
    }

    func testSignPassesDigestThrough() async throws {
        let digest = (0..<32).map { UInt8($0) }
        let backend = RelaySigningBackend(channel: StubChannel { request in
            XCTAssertEqual(request[2], SignatureRelayOp.sign.rawValue)
            XCTAssertEqual(Array(request[SignatureRelayCodec.headerBytes...]), digest)
            return SignatureRelayCodec.encodeResponse(status: 0, payload: self.signature)
        })
        let produced = try await backend.sign(digest: digest)
        XCTAssertEqual(produced, signature)
    }

    func testSignPropagatesChipRejection() async {
        let failure = Array("challenge rejected by coprocessor".utf8)
        let backend = RelaySigningBackend(channel: StubChannel { _ in
            SignatureRelayCodec.encodeResponse(status: 0x04, payload: failure)
        })
        do {
            _ = try await backend.sign(digest: [UInt8](repeating: 0, count: 32))
            XCTFail("应当抛错")
        } catch {
            guard case let SigningBackendError.unexpectedStatus(code, detail) = error else {
                return XCTFail("期望 unexpectedStatus，实际 \(error)")
            }
            XCTAssertEqual(code, 0x04)
            XCTAssertTrue(detail.contains("challenge rejected"))
        }
    }

    func testSignRejectsNonStandardSignatureLength() async {
        let backend = RelaySigningBackend(channel: StubChannel { _ in
            // 芯片若回 DER 而不是 raw R‖S，就是 70 字节上下——必须当场拦下。
            SignatureRelayCodec.encodeResponse(status: 0, payload: [UInt8](repeating: 0, count: 70))
        })
        do {
            _ = try await backend.sign(digest: [UInt8](repeating: 0, count: 32))
            XCTFail("应当抛错")
        } catch {
            guard case SigningBackendError.malformedResponse = error else {
                return XCTFail("期望 malformedResponse，实际 \(error)")
            }
        }
    }
}
