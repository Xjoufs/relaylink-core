#if canImport(Network)
import Foundation
import Network

/// 走局域网的签名通道：手机直接连中继板（ESP32-S3）的 8765 端口。
///
/// 用裸 TCP 而不是 HTTP，有两个原因：一是这份协议本来就只有一问一答两种操作，
/// 套一层 HTTP 只是多几百字节的解析；二是 App Transport Security 只管
/// URLSession / WebKit，管不到 BSD 套接字，所以连局域网 IP 不需要任何 Info.plist 例外。
///
/// 这条通道对上只暴露 `exchange(_:) -> [UInt8]`，与 `SignatureChannel` 的契约一致，
/// 因此换成 BLE、串口、云端中转时，`RelaySigningBackend` 一个字都不用改。
public struct TCPSignatureChannel: SignatureChannel {

    /// 中继板在热点模式下的默认地址，见固件的 `WIFI: 热点 IP` 一行。
    public static let benchEndpoint = TCPSignatureChannel(host: "192.168.4.1", port: 8765)

    public let host: String
    public let port: UInt16
    /// 单次请求的总预算。芯片一次签名约 430 ms，加上排空与重试，留到 4 秒。
    public let timeout: TimeInterval
    /// 走公网时打开：直接连 IP 拿不到证书的主机名，得靠 `serverName` 补上 SNI。
    public let useTLS: Bool
    public let serverName: String?

    public init(host: String, port: UInt16, timeout: TimeInterval = 4,
                useTLS: Bool = false, serverName: String? = nil) {
        self.host = host
        self.port = port
        self.timeout = timeout
        self.useTLS = useTLS
        self.serverName = serverName
    }

    public func exchange(_ request: [UInt8]) async throws -> [UInt8] {
        guard let endpointPort = NWEndpoint.Port(rawValue: port) else {
            throw SigningBackendError.transport("端口 \(port) 不合法")
        }
        let connection = NWConnection(
            host: NWEndpoint.Host(host),
            port: endpointPort,
            using: parameters()
        )
        defer { connection.cancel() }

        try await waitUntilReady(connection)
        try await transmit(connection, Data(request))

        let header = try await receive(connection, exactly: SignatureRelayCodec.responseHeaderBytes)
        guard header.count == SignatureRelayCodec.responseHeaderBytes else {
            throw SigningBackendError.transport("应答头只有 \(header.count) 字节")
        }
        let declared = (Int(header[1]) << 8) | Int(header[2])
        guard declared <= SignatureRelayCodec.maximumPayload else {
            throw SigningBackendError.malformedResponse(reason: "应答长度 \(declared) 超过上限")
        }
        var body: [UInt8] = []
        if declared > 0 {
            body = try await receive(connection, exactly: declared)
            guard body.count == declared else {
                throw SigningBackendError.transport("应答体只收到 \(body.count)/\(declared) 字节")
            }
        }
        return [header[0]] + [header[1], header[2]] + body
    }

    // MARK: - 连接

    private func parameters() -> NWParameters {
        guard useTLS else { return .tcp }
        let tls = NWProtocolTLS.Options()
        #if canImport(Security)
        if let serverName, !serverName.isEmpty {
            sec_protocol_options_set_tls_server_name(tls.securityProtocolOptions, serverName)
        }
        #endif
        return NWParameters(tls: tls, tcp: NWProtocolTCP.Options())
    }

    private func waitUntilReady(_ connection: NWConnection) async throws {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            let gate = ContinuationGate(continuation)
            connection.stateUpdateHandler = { state in
                switch state {
                case .ready:
                    gate.finish(.success(()))
                case .failed(let error):
                    gate.finish(.failure(SigningBackendError.transport("连接失败：\(error)")))
                case .cancelled:
                    gate.finish(.failure(SigningBackendError.transport("连接被取消")))
                case .waiting(let error):
                    // 板子还没起来时 NWConnection 会停在 waiting，这里直接判失败，
                    // 让上层按退避策略重试，而不是静默挂到超时。
                    gate.finish(.failure(SigningBackendError.transport("连接等待：\(error)")))
                default:
                    break
                }
            }
            connection.start(queue: .global(qos: .userInitiated))
            gate.armTimeout(seconds: timeout, error: SigningBackendError.transport("连接超时"))
        }
    }

    private func transmit(_ connection: NWConnection, _ data: Data) async throws {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            let gate = ContinuationGate(continuation)
            connection.send(content: data, completion: .contentProcessed { error in
                if let error {
                    gate.finish(.failure(SigningBackendError.transport("发送失败：\(error)")))
                } else {
                    gate.finish(.success(()))
                }
            })
            gate.armTimeout(seconds: timeout, error: SigningBackendError.transport("发送超时"))
        }
    }

    private func receive(_ connection: NWConnection, exactly count: Int) async throws -> [UInt8] {
        var collected: [UInt8] = []
        while collected.count < count {
            let chunk = try await receiveSome(connection, atMost: count - collected.count)
            if chunk.isEmpty { break }
            collected.append(contentsOf: chunk)
        }
        return collected
    }

    private func receiveSome(_ connection: NWConnection, atMost limit: Int) async throws -> [UInt8] {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<[UInt8], Error>) in
            let gate = ContinuationGate(continuation)
            connection.receive(minimumIncompleteLength: 1, maximumLength: limit) { data, _, isComplete, error in
                if let error {
                    gate.finish(.failure(SigningBackendError.transport("接收失败：\(error)")))
                } else if let data, !data.isEmpty {
                    gate.finish(.success([UInt8](data)))
                } else if isComplete {
                    gate.finish(.success([]))
                } else {
                    gate.finish(.failure(SigningBackendError.transport("接收中断")))
                }
            }
            gate.armTimeout(seconds: timeout, error: SigningBackendError.transport("接收超时"))
        }
    }
}

/// 把「只完成一次」和「超时」这两件事收在一处。
/// Network.framework 的回调可能在另一个线程上来，而 continuation 重复 resume 会直接崩溃，
/// 所以这里用一把锁保证只有一个赢家。
private final class ContinuationGate<Success>: @unchecked Sendable {

    private let lock = NSLock()
    private var continuation: CheckedContinuation<Success, Error>?
    private var finished = false
    private var timer: DispatchSourceTimer?

    init(_ continuation: CheckedContinuation<Success, Error>) {
        self.continuation = continuation
    }

    func armTimeout(seconds: TimeInterval, error: Error) {
        let timer = DispatchSource.makeTimerSource(queue: .global(qos: .userInitiated))
        timer.schedule(deadline: .now() + seconds)
        timer.setEventHandler { [weak self] in
            self?.finish(.failure(error))
        }
        lock.lock()
        self.timer = timer
        lock.unlock()
        timer.resume()
    }

    func finish(_ result: Result<Success, Error>) {
        lock.lock()
        guard !finished, let continuation else {
            lock.unlock()
            return
        }
        finished = true
        self.continuation = nil
        let timer = self.timer
        self.timer = nil
        lock.unlock()

        timer?.cancel()
        continuation.resume(with: result)
    }
}
#endif
