import XCTest
@testable import RelayLink

/// 认证那两问两答的报文拼装。签名本身由 SigningBackend 负责，这里只钉"拼对了没有"。
final class IdentityExchangeTests: XCTestCase {

    struct FixedBackend: SigningBackend {
        let chain: [UInt8]
        let signature: [UInt8]
        func certificate() async throws -> [UInt8] { chain }
        func sign(digest: [UInt8]) async throws -> [UInt8] { signature }
    }

    private let chain = [UInt8](repeating: 0x33, count: 700)
    private let signature = [UInt8](repeating: 0x44, count: 64)

    private var backend: FixedBackend { FixedBackend(chain: chain, signature: signature) }

    func testCertificateRequestIsAnsweredWithAA01() async throws {
        let outcome = try await IdentityExchange.handle(payload: [0xAA, 0x00], backend: backend)
        guard case let .certificate(bytes) = outcome else {
            return XCTFail("期望 certificate，实际 \(outcome)")
        }
        XCTAssertEqual(Array(bytes.prefix(2)), [0xAA, 0x01])
        XCTAssertEqual(Array(bytes.dropFirst(2)), chain)
    }

    func testChallengeIsSignedIntoAA03() async throws {
        let challenge = (0..<32).map { UInt8($0) }
        let outcome = try await IdentityExchange.handle(
            payload: [0xAA, 0x02] + challenge, backend: backend
        )
        guard case let .signature(bytes) = outcome else {
            return XCTFail("期望 signature，实际 \(outcome)")
        }
        XCTAssertEqual(Array(bytes.prefix(2)), [0xAA, 0x03])
        XCTAssertEqual(Array(bytes.dropFirst(2)), signature)
        XCTAssertEqual(bytes.count, 66, "应答必须正好是 2 字节消息号 + 64 字节签名")
    }

    func testChallengeOfWrongLengthIsReportedNotGuessed() async {
        // 31 字节：宁可报错，也不要补零后签出去——补出来的签名一定被拒，
        // 而且会把"协议实现错"伪装成"凭据不对"。
        do {
            _ = try await IdentityExchange.handle(
                payload: [0xAA, 0x02] + [UInt8](repeating: 0, count: 31), backend: backend
            )
            XCTFail("应当抛错")
        } catch {
            XCTAssertEqual(error as? IdentityExchangeError, .challengeLength(31))
        }
    }

    func testMissingBackendSurfacesInsteadOfSilence() async {
        do {
            _ = try await IdentityExchange.handle(payload: [0xAA, 0x02] + [UInt8](repeating: 0, count: 32),
                                                  backend: nil)
            XCTFail("应当抛错")
        } catch {
            XCTAssertEqual(error as? IdentityExchangeError, .missingBackend)
        }
    }

    func testOversizedCertificateIsRejected() async {
        let big = FixedBackend(chain: [UInt8](repeating: 0, count: 5000), signature: signature)
        do {
            _ = try await IdentityExchange.handle(payload: [0xAA, 0x00], backend: big)
            XCTFail("应当抛错")
        } catch {
            XCTAssertEqual(error as? IdentityExchangeError, .certificateTooLarge(5000))
        }
    }

    func testRejectionCarriesCode() async throws {
        let outcome = try await IdentityExchange.handle(payload: [0xAA, 0x04, 0x07], backend: backend)
        XCTAssertEqual(outcome, .rejected(code: 0x07))
    }

    func testAcceptance() async throws {
        let outcome = try await IdentityExchange.handle(payload: [0xAA, 0x05], backend: backend)
        XCTAssertEqual(outcome, .authenticated)
    }

    func testOtherMessagesPassThrough() async throws {
        for payload: [UInt8] in [[0xFF, 0xFA], [0x1D, 0x00], [0x00], []] {
            let outcome = try await IdentityExchange.handle(payload: payload, backend: backend)
            XCTAssertEqual(outcome, .notIdentityRelated, "\(payload) 不该被当成认证消息")
        }
    }
}
