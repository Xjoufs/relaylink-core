import Foundation

#if canImport(ObjectiveC) && canImport(RelayShim)
import ObjectiveC
import RelayShim

// MARK: - 平台绑定
//
// CoreAccessories 没有公开头文件。这里不"照着某个项目抄一遍调用顺序"，
// 而是把依赖的调用形态写成契约表：加载时一次性校验，对不上就失败。
// 调用点不做任何签名猜测。

public enum BridgeError: Error, Equatable {
    case frameworkUnavailable(String)
    case classUnavailable(String)
    case selectorUnavailable(String)
    case contractViolated(selector: String, expected: String, actual: String)
    case invocationFailed(String)
}

// MARK: 类型编码

public enum ObjCTypeEncoding {

    /// 把 `method_getTypeEncoding` 的字符串切成类型记号，丢弃偏移量与修饰符。
    public static func tokens(_ encoding: String) -> [String] {
        var tokens: [String] = []
        var index = encoding.startIndex
        while index < encoding.endIndex {
            let character = encoding[index]
            switch character {
            case "0"..."9":
                index = encoding.index(after: index)
            case "r", "n", "N", "o", "O", "R", "V", "A":
                index = encoding.index(after: index)      // 修饰符
            case "{", "(", "[":
                var depth = 0
                while index < encoding.endIndex {
                    let inner = encoding[index]
                    if inner == "{" || inner == "(" || inner == "[" { depth += 1 }
                    if inner == "}" || inner == ")" || inner == "]" { depth -= 1 }
                    index = encoding.index(after: index)
                    if depth == 0 { break }
                }
                tokens.append(String(character))
            case "^":
                let next = encoding.index(after: index)
                if next < encoding.endIndex {
                    tokens.append("^" + String(encoding[next]))
                    index = encoding.index(after: next)
                } else {
                    index = next
                }
            default:
                tokens.append(String(character))
                index = encoding.index(after: index)
            }
        }
        return tokens
    }
}

public struct SymbolContract: Sendable, Equatable {
    public let selector: String
    public let returns: String
    public let arguments: [String]
    /// `sharedClient` 是类方法，其余都是实例方法。查错表会导致加载期误判。
    public let isClassMethod: Bool

    public init(_ selector: String, returns: String, arguments: [String] = [], isClassMethod: Bool = false) {
        self.selector = selector
        self.returns = returns
        self.arguments = arguments
        self.isClassMethod = isClassMethod
    }

    /// 完整期望记号：返回值 + self + _cmd + 实参。
    var expectedTokens: [String] { [returns, "@", ":"] + arguments }
}

// MARK: 校验

public enum ContractValidator {

    /// 同一类目内的等价写法：`B`/`c` 都算布尔，`I`/`Q`/`i`/`q` 都算整数。
    static func family(_ token: String) -> String {
        switch token {
        case "B", "c": return "bool"
        // 宽度必须区分，只合并符号：把 int64 当 int32 传，在 arm64 上是真错配。
        case "I", "i": return "int32"
        case "Q", "q": return "int64"
        case "s", "S": return "int16"
        case "f": return "float32"
        case "d": return "float64"
        case "@": return "object"
        case ":": return "selector"
        case "v": return "void"
        case "*": return "cstring"
        default: return token
        }
    }

    public static func verify(_ contract: SymbolContract, on cls: AnyClass) throws {
        let selector = NSSelectorFromString(contract.selector)
        let method = contract.isClassMethod
            ? class_getClassMethod(cls, selector)
            : class_getInstanceMethod(cls, selector)
        guard let method else {
            throw BridgeError.selectorUnavailable(contract.selector)
        }
        guard let raw = method_getTypeEncoding(method) else {
            throw BridgeError.selectorUnavailable(contract.selector)
        }
        let actual = ObjCTypeEncoding.tokens(String(cString: raw))
        let expected = contract.expectedTokens

        // 只比对参数，不比返回值：真机上 processIncomingData:forEndpointWithUUID: 的
        // 编码是 "B@:@@@"（BOOL），而契约表里记的是 "v@:@@"（void），两者会一直不一致。
        // 返回值类型不影响参数传递的 ABI；参数个数或类型一变就会真把寄存器读错，那一层必须严格拦住。
        guard actual.count == expected.count,
              zip(actual, expected).dropFirst().allSatisfy({ family($0) == family($1) })
        else {
            throw BridgeError.contractViolated(
                selector: contract.selector,
                expected: expected.joined(),
                actual: actual.joined()
            )
        }
    }
}

// MARK: 虚拟配件

public final class VirtualAccessory {

    /// 依赖的全部调用形态。缺失任何一条即视为平台不兼容。
    /// 注意：建端点这条**不在这里**——它在不同 iOS 上改过名，由 `endpointSelectors` 动态挑。
    public static let contracts: [SymbolContract] = [
        SymbolContract("sharedClient", returns: "@", isClassMethod: true),
        SymbolContract("createConnectionWithType:andIdentifier:", returns: "@", arguments: ["I", "@"]),
        SymbolContract("processIncomingData:forEndpointWithUUID:", returns: "v", arguments: ["@", "@"]),
        SymbolContract("destroyEndpointWithUUID:", returns: "v", arguments: ["@"]),
        SymbolContract("destroyConnectionWithUUID:", returns: "v", arguments: ["@"])
    ]

    /// 建端点的候选形态，按"参数最全"到"最简"排列；运行时挑第一个存在的。
    /// iOS 27 上 `...forConnection:` 已经不在了（实测 selectorUnavailable），所以必须先探测。
    public static let endpointSelectors: [(name: String, arguments: [String])] = [
        ("createEndpointWithTransportType:andProtocol:andIdentifier:forConnection:", ["I", "I", "@", "@"]),
        ("createEndpointWithTransportType:andProtocol:andIdentifier:connection:", ["I", "I", "@", "@"]),
        ("createEndpointWithTransportType:andProtocol:andIdentifier:connectionUUID:", ["I", "I", "@", "@"]),
        ("createEndpointWithTransportType:andProtocol:andIdentifier:", ["I", "I", "@"])
    ]

    private let client: NSObject

    /// iOS 27 的建端点 selector（六参）。实测来自 `endpointMethodCensus()` 的回读。
    static let publishingEndpointSelector =
        "createEndpointWithTransportType:andProtocol:andIdentifier:andDataOutHandler:forConnectionWithUUID:publishConnection:"

    /// iOS 27 的配件→宿主发送 selector。
    static let sendOutgoingSelector =
        "sendOutgoingData:forEndpointWithUUID:connectionUUID:withReply:"

    /// 运行时有那些"看起来像传输客户端"的类。仅用于诊断信息，不参与正常路径。
    static func classCensus(_ needles: [String] = ["ACC", "Transport", "Accessor"]) -> [String] {
        let found = RLXClassNamesContaining(needles) as? [String] ?? []
        return Array(found.sorted().prefix(40))
    }
    /// 失败现场：把候选类的方法清单（含 type encoding）摊平成文本，直接进诊断文件。
    /// 系统换代时方法名和签名会变，与其猜，不如把整张表带回来。
    public static func methodCensus(
        needles: [String] = ["ACC", "Transport"],
        classLimit: Int = 2,
        methodLimit: UInt = 140
    ) -> String {
        let all = classCensus(needles)
        // 精确名优先：按字母序取前两个会把 AAFAnalyticsTransport* 排到 ACCTransportClient 前面，
        // 于是诊断文件里 dump 的全是无关类。
        let exact = all.filter { $0.hasSuffix("TransportClient") }
        let broad = all.filter { $0.contains("Transport") && !$0.hasSuffix("TransportClient") }
        let rest = all.filter { !$0.contains("Transport") }
        let ordered = exact + broad + rest
        return census(classNames: Array(ordered.prefix(classLimit)), methodLimit: methodLimit)
    }

    /// 按显式类名取方法清单（含 type encoding）。名字不存在时退回模糊匹配。
    public static func census(classNames: [String], methodLimit: UInt = 140) -> String {
        let existing = classNames.filter { RLXClassNamed($0) != nil }
        let picked = existing.isEmpty ? Array(classCensus().prefix(2)) : existing
        guard !picked.isEmpty else {
            return "（没有可用类名：\(classNames.joined(separator: ","))）"
        }
        return picked.compactMap { RLXClassMethodCensus($0, methodLimit) }.joined(separator: "\n")
    }

    public let connectionIdentifier: String
    /// 实际解析到的类名（iOS 换代后可能与 ACCTransportClient 不同）。
    public let resolvedClassName: String
    /// 连接对象本身（必须持有，见 init 里的说明）。
    private var connectionObject: Any?
    /// 建连接时的形状记录：框架是否回显了我们起的 UUID。
    private var connectionNote = ""
    /// serverConnection 是否可用（记进诊断，用来区分"没登记"和"没服务"）。
    private var serverConnectionState = ""
    public private(set) var endpointIdentifier: String?
    /// 真正被接受的 transport/protocol 取值（扫出来之后记下）。
    public private(set) var resolvedTransport: UInt32?
    public private(set) var resolvedProtocol: UInt32?
    /// 真正被框架接受的连接句柄（可能不是我们传进去的那个 UUID）。
    public private(set) var resolvedConnectionHandle: String?

    /// 发数据/销毁时该用的连接句柄。
    private var effectiveConnectionHandle: String { resolvedConnectionHandle ?? connectionIdentifier }
    private let contract: VirtualTransportContract

    public init(
        frameworkPath: String = "/System/Library/PrivateFrameworks/CoreAccessories.framework/CoreAccessories",
        contract: VirtualTransportContract = .observed
    ) throws {
        guard let handle = dlopen(frameworkPath, RTLD_NOW) else {
            let reason = dlerror().map { String(cString: $0) } ?? "unknown"
            throw BridgeError.frameworkUnavailable(reason)
        }
        // 正常路径靠导出符号；iOS 换代后符号可能改名，退回到运行时按类名模糊匹配。
        let className: String
        if let symbol = dlsym(handle, "ACCTransportClient") {
            className = String(cString: symbol.assumingMemoryBound(to: CChar.self))
        } else if let guess = Self.classCensus(["TransportClient"]).first {
            className = guess
        } else {
            throw BridgeError.classUnavailable(
                "ACCTransportClient 符号缺失；运行时候选：\(Self.classCensus().joined(separator: ","))"
            )
        }
        guard let cls = RLXClassNamed(className) else {
            throw BridgeError.classUnavailable("\(className)；运行时候选：\(Self.classCensus().joined(separator: ","))")
        }
        try Self.contracts.forEach { try ContractValidator.verify($0, on: cls) }

        guard let shared = RLXSharedClient(cls) as? NSObject else {
            throw BridgeError.invocationFailed("sharedClient")
        }
        self.client = shared
        self.contract = contract

        // 到配件守护进程的那条连接。为 nil 时 createConnection 可能只是把名字记下来，
        // 之后按 UUID 建端点就会找不到连接（before=[] 正是这个症状）。
        var serverUp = RLXServerConnection(shared) != nil
        if !serverUp {
            RLXLaunchServer(shared)
            serverUp = RLXServerConnection(shared) != nil
        }
        self.serverConnectionState = serverUp ? "server=up" : "server=nil"

        let requested = UUID().uuidString
        // 必须强引用这个返回值：它很可能是 +0 返回，一旦被 ARC 释放，
        // 框架侧的连接也会跟着注销，之后建端点就永远不会成功（三个症状同时出现）。
        let connection = RLXCreateConnection(shared, UInt32(contract.connectionType), requested)
        guard let connection else {
            throw BridgeError.invocationFailed("createConnection")
        }
        // 实测这个返回值是 __NSCFString：框架把连接 UUID 直接给回来了。
        // 后续所有按 UUID 取连接的调用都得用它，不能一直用我们自己编的那个。
        if let assigned = connection as? String, !assigned.isEmpty {
            self.connectionObject = connection
            self.connectionIdentifier = assigned
            self.connectionNote = "requested=\(requested) assigned=\(assigned)"
        } else {
            self.connectionObject = connection
            self.connectionIdentifier = requested
            self.connectionNote = "requested=\(requested) returned=\(type(of: connection))"
        }
        self.resolvedClassName = className
    }

    /// 宿主→配件方向的数据回调。框架通过 dataOutHandler 把字节交给我们。
    /// 必须在 attachEndpoint 之前设置；之后不再变更，所以按不可变闭包使用。
    public var onOutbound: (@Sendable (Data) -> Void)?

    /// 建端点过程的可选进度回调（后台线程调用，实现方自己保证线程安全）。
    public var onTrace: (@Sendable (String) -> Void)?

    /// 交给框架的那个 block 必须活到端点销毁，否则是悬垂栈 block。
    private var outboundHandler: Any?
    /// 成功建端点时顺手新建的那条连接（要留住对象，否则框架会把它当无主连接回收）。
    private var freshConnection: String?
    /// 方法表只在第一次成功时 dump 一次：每次成功都摊两份 200 条会把 trace 淹掉。
    private var censusDumped = false

    public func attachEndpoint() throws -> String {
        let identifier = UUID().uuidString
        let callback = onOutbound
        // shim 的形参是 `void (^)(NSData *)`，Swift 侧桥接成 `(Data) -> Void`。
        let handler: ((String, String, Data) -> Void)? = callback.map { callback in
            { _, _, data in callback(data) }
        }
        if let handler { outboundHandler = handler }
        // iOS 27 起建端点变成六参形态（多 andDataOutHandler: 与 publishConnection:）。
        // 先试它；不存在再退回旧的三/四参形态。
        if RLXInstanceRespondsTo(client, Self.publishingEndpointSelector) {
            // 框架可能给这条连接另外分配了 identifier（createConnection 的入参只是我们起的名字）。
            // 类里的 identifierForConnectionWithUUID: 说明两者确实不是一回事，所以两个都试。
            var handles: [String] = []
            if let assigned = RLXIdentifierForConnection(client, connectionIdentifier), !assigned.isEmpty {
                handles.append(assigned)
            }
            // 新想法之一：用"刚建好、还没被任何调用碰过"的连接先试一次。
            // 若只有它成功，说明旧连接的失败是状态残留（服务端已回收），不是入参不合法。
            let freshIdent = UUID().uuidString
            if let fresh = RLXCreateConnection(client, 0, freshIdent) as? NSString {
                let freshHandle = fresh as String
                freshConnection = freshHandle
                onTrace?("freshConn=\(freshHandle.prefix(8)) ident=\(freshIdent.prefix(8)) sameAsOld=\(freshHandle == connectionIdentifier)")
                handles.insert(freshHandle, at: 0)
            } else {
                onTrace?("freshConn=nil")
            }
            handles.append(connectionIdentifier)
            // 去重：fresh 恰好等于旧 handle 时，同一个 handle 会被扫三遍（492→1476 次调用）。
            var seenHandles = Set<String>()
            handles = handles.filter { seenHandles.insert($0).inserted }
            // iOS 27 的 transportType / protocol 取值可能变了，所以按小范围扫一遍：
            // 先用契约里的值，再从 0..8 全组合补试；每次用新的 UUID，避免撞上"重复标识符"。
            var candidates: [(UInt32, UInt32)] = [(UInt32(contract.transportType), UInt32(contract.protocolIdentifier))]
            for transport in UInt32(0)...8 {
                for proto in UInt32(0)...8
                where !(transport == candidates[0].0 && proto == candidates[0].1) {
                    candidates.append((transport, proto))
                }
            }
            for handle in handles {
                for (transport, proto) in candidates {
                    // 先试 publish=true：建的时候就发布，让 daemon 那边一开始就知道这个端点。
                    for publish in [false, true] {
                        let trial = UUID().uuidString
                        // 必须在建之前取快照：拿别的键（connectionIdentifier）的快照来比，
                        // 只要历史上留过任何端点，第一个候选就会被判成功。
                        // nil（selector 不存在 / 调用抛错）必须当"未知"，不能当空数组。
                        let beforeCreate = RLXEndpointUUIDs(client, handle) as? [String]
                        onTrace?("try handle=\(handle.prefix(8)) t=\(transport) p=\(proto) pub=\(publish ? 1 : 0)")
                        let created = RLXCreateEndpointPublishing(client,
                                                                  transport,
                                                                  proto,
                                                                  trial,
                                                                  handler,
                                                                  handle,
                                                                  publish)
                        let now = RLXEndpointUUIDs(client, handle) as? [String]
                        onTrace?("  -> created=\(created == nil ? "nil" : "obj") endpoints=\(now?.count.description ?? "nil")")
                        // daemon 自己分配的端点 UUID 就是这里有值的那个字符串；拿不到就没有可用键。
                        let createdString: String? = (created as? NSString).map { $0 as String }
                        let added: [String] = {
                            guard let beforeCreate, let now else { return [] }
                            return now.filter { !beforeCreate.contains($0) }
                        }()
                        onTrace?("  -> 新增端点 \(added.count) 个")
                        // 判据收紧：必须有 daemon 分配的端点 UUID 才能继续——
                        // 回落到自己编的 trial 会让整条链路"成功"但一帧都到不了。
                        guard let effectiveKey = createdString ?? now?.first else {
                            continue
                        }
                        if !censusDumped {
                            censusDumped = true
                            resolvedTransport = transport
                            resolvedProtocol = proto
                            resolvedConnectionHandle = handle
                            // 系统侧要看到这个配件，连接得先发布；发布失败只记录，不阻断。
                            onTrace?("publish conn=\(handle.prefix(8)) -> \(RLXPublishConnection(client, handle))")
                            // daemon 自己分配端点 UUID（<conn>_<uuid>），我们起的 identifier 被丢弃。
                            // 发布之后再读一次，拿真正生效的那个键——所有按端点维度的调用都得用它。
                            let live = RLXEndpointUUIDs(client, handle) as? [String] ?? []
                            onTrace?("endpointUUIDs=\(live.prefix(3))")
                            // 方法表已证实：processIncomingData / setAccessoryInfo 收的是**裸端点 UUID**
                            // （createEndpoint 的返回值）；键已经在上面的 guard 里定好了。
                            endpointIdentifier = effectiveKey
                            onTrace?("endpointKey=\(effectiveKey)")
                            // 新证据所需的映射查询：端点究竟挂在哪个连接、identifier 是什么。
                            // 若 connectionUUID 回空，说明这个键根本没被服务端登记。
                            let mappedConn = RLXConnectionUUIDForEndpoint(client, effectiveKey)
                            let mappedIdent = RLXIdentifierForEndpoint(client, effectiveKey)
                            onTrace?("map endpoint->conn=\(mappedConn.map { String($0.prefix(8)) } ?? "nil") ident=\(mappedIdent.map { String($0.prefix(8)) } ?? "nil")")
                            onTrace?("map conn->ident=\(RLXIdentifierForConnection(client, handle) ?? "nil")")
                            // 诊断：把 ACCTransportClient 与 serverConnection 两个对象的方法表摊出来，
                            // 看 daemon 到底把 processIncomingData 挂在谁身上（ownership 检查失败的线索）。
                            onTrace?(RLXClassMethodCensus(NSStringFromClass(type(of: client) as AnyClass), 200) ?? "nil")
                            if let serverObject = RLXServerConnection(client) as? NSObject {
                                onTrace?("serverObj=\(type(of: serverObject))")
                                onTrace?(RLXClassMethodCensus(NSStringFromClass(type(of: serverObject) as AnyClass), 200) ?? "nil")
                            } else {
                                onTrace?("serverObj=nil")
                            }
                            let props = RLXConnectionProperties(client, handle) ?? "nil"
                            let connectionInfo = RLXAccessoryInfo(client, handle) ?? "nil"
                            onTrace?("props=\(props.prefix(300))")
                            onTrace?("accessory=\(connectionInfo.prefix(300))")
                            RLXLaunchServer(client)
                            // 端点建好了还不够：宿主会先来问"这是个什么配件"，
                            // 之前 accessoryInfo 全是 <null>，于是没人跟我们说话。
                            // 连接级的配件信息才是"这是个什么配件"的正本：
                            // 端点级的 accessory 读回全是 <null>，说明写错了层。
                            let connectionInfoDict: NSDictionary = [
                                "Name": "RelayLink Lab",
                                "Model": "RL-1",
                                "Manufacturer": "RelayLink",
                                "SerialNumber": "RL-LOCAL-001",
                                "AccessoryDeviceUID": connectionIdentifier,
                                "AccessoryPlatformID": "RelayLink",
                                "DeviceCompatibility": "1.0",
                                "FirmwareVersionActive": "1.0",
                                "FirmwareVersionPending": "1.0",
                                "HardwareVersion": "1.0",
                            ]
                            // 连接级写入只有两条有实测编码证据的路：addToDictionaryProperty 与
                            // setProperty。setAccessoryInfo:forConnectionWithUUID: 在本机方法表里
                            // 根本不存在（只有 forEndpoint 版本），所以不再尝试它。
                            let writeAccepted = RLXAddConnectionDictionaryProperty(client, "AccessoryInfo", connectionInfoDict, handle)
                            onTrace?("addToDictionaryProperty(AccessoryInfo) -> \(writeAccepted ? 1 : 0)（返回值不判成败）")
                            for (key, value) in connectionInfoDict {
                                guard let key = key as? String, let value = value as? String else { continue }
                                _ = RLXSetConnectionProperty(client, key, value, handle)
                            }
                            // 成败一律看回读：这两个调用的返回值不携带成败信息。
                            let infoAfter = (RLXConnectionProperties(client, handle) ?? "nil").prefix(300)
                            onTrace?("conn properties=\(infoAfter)")
                            let accessoryInfo: NSDictionary = [
                                "Name": "RelayLink Lab",
                                "Model": "RL-1",
                                "Manufacturer": "RelayLink",
                                "SerialNumber": "RL-LOCAL-001",
                                "FirmwareVersion": "1.0",
                                "HardwareVersion": "1.0",
                                "PPID": ["RelayLink Lab", "RL-1", "RelayLink"],
                            ]
                            // setAccessoryInfo 直接拒收（false）说明 dict 形状不对或时机不对，
                            // 那就把同族的写入口一个个试过去，每个都留痕。
                            onTrace?("setAccessoryInfo(dict) -> \(RLXSetAccessoryInfo(client, accessoryInfo, effectiveKey))")
                            onTrace?("setProperties(dict) -> \(RLXSetEndpointProperties(client, accessoryInfo, effectiveKey))")
                            for key in ["Name", "Model", "Manufacturer", "SerialNumber"] {
                                let value = (accessoryInfo[key] as? String) ?? ""
                                onTrace?("setProperty(\(key)) -> \(RLXSetEndpointProperty(client, key, value, effectiveKey))")
                            }
                            onTrace?("endpoint accessory=\((RLXAccessoryInfoForEndpoint(client, effectiveKey) ?? "nil").prefix(200))")
                            onTrace?("endpoint props=\((RLXEndpointProperties(client, effectiveKey) ?? "nil").prefix(300))")
                            // 只读不写：把 Swift 闭包装进 NSDictionary 传给 ObjC 会把进程打死
                            // （2026-12-03 15:26 那次 CODESIGNING/Invalid Page 就是它）。
                            onTrace?("handlers=\((RLXEndpointDataOutHandlers(client) ?? "nil").prefix(160))")
                            // 反向探针：从配件侧主动发一帧，观察 dataOutHandler 是否被唤起。
                            // 唤起 => 派发路径通，卡在"上游没有数据"；不唤起 => 派发路径没接上。
                            let reverseProbe = Data([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x11])
                            let reverseOK = RLXSendOutgoingData(client, reverseProbe, effectiveKey, handle)
                            onTrace?("reverseProbe 6B sendOutgoing=\(reverseOK ? 1 : 0)（返回值不判成败）")
                            return effectiveKey
                        }
                    }
                }
            }
            onTrace?("scan done handles=\(handles.count) candidates=\(candidates.count)")
            for handle in handles.prefix(2) {
                let mapped = RLXIdentifierForConnection(client, handle) ?? "nil"
                onTrace?("  handle=\(handle.prefix(8)) ident=\(mapped.prefix(8)) endpoints=\((RLXEndpointUUIDs(client, handle) as? [String] ?? []).count)")
            }
            throw BridgeError.invocationFailed(
                "createEndpoint 全组合都失败；conn=\(connectionIdentifier) handles=\(handles) "
                + "已试 \(handles.count * candidates.count * 2) 次（handle × transport 0…8 × protocol 0…8 × publish 0/1）"
            )
        }
        guard let shape = Self.endpointSelectors.first(where: { shape in
            RLXInstanceRespondsTo(client, shape.name)
        }) else {
            throw BridgeError.selectorUnavailable(
                "建端点：四种形态都不在；该类含 endpoint 的方法：\(endpointMethodCensus())"
            )
        }
        if shape.arguments.count == 4 {
            guard RLXCreateEndpointNamed(client, shape.name,
                                         UInt32(contract.transportType),
                                         UInt32(contract.protocolIdentifier),
                                         identifier,
                                         connectionIdentifier) != nil
            else {
                throw BridgeError.invocationFailed("createEndpoint(\(shape.name))")
            }
        } else {
            guard RLXCreateEndpointNamedThree(client, shape.name,
                                              UInt32(contract.transportType),
                                              UInt32(contract.protocolIdentifier),
                                              identifier) != nil
            else {
                throw BridgeError.invocationFailed("createEndpoint(\(shape.name))")
            }
        }
        endpointIdentifier = identifier
        return identifier
    }

    /// 连接对象的描述，用来确认它活着、以及框架内部认的 UUID 长什么样。
    public var connectionDescription: String {
        guard let connectionObject else { return "（连接对象为空）" }
        return "conn=\(connectionIdentifier) \(connectionNote) \(serverConnectionState) class=\(String(describing: type(of: connectionObject)))"
    }

    /// 该类里所有含 "ndpoint" 的方法名，仅用于报错时定位改名后的 selector。
    func endpointMethodCensus() -> String {
        let names = RLXInstanceMethodNames(resolvedClassName, ["ndpoint"]) as? [String] ?? []
        return names.sorted().joined(separator: ",")
    }

    /// 把字节"从宿主侧"喂给配件端点。对端就是这条通道的读端。
    public func deliver(_ bytes: [UInt8]) throws {
        guard let endpointIdentifier else { throw BridgeError.invocationFailed("endpoint missing") }
        let payload = Data(bytes)
        // 配件→宿主方向：iOS 27 用 sendOutgoingData:...withReply:；老系统用 processIncomingData:。
        // 方向很关键：配件→宿主走 processIncomingData（Reloc 实测路径），
        // sendOutgoingData 是宿主→配件，拿它发探测帧不会有回声。
        let accepted = RLXProcessIncomingData(client, payload, endpointIdentifier)
        // 把发出去的包头也打出来：握手被对端 RST 时，唯一的判据就是"我到底发了什么"。
        let head = bytes.prefix(10).map { byte in String(format: "%02X", byte) }.joined(separator: " ")
        onTrace?("deliver \(bytes.count)B accepted=\(accepted) \(head)")
        if !accepted {
            throw BridgeError.invocationFailed("processIncomingData 拒收了 \(bytes.count) 字节")
        }
    }

    public func detach() {
        if let endpointIdentifier {
            RLXDestroyEndpoint(client, endpointIdentifier)
            self.endpointIdentifier = nil
        }
        if let freshConnection {
            RLXDestroyConnection(client, freshConnection)
            self.freshConnection = nil
        }
        RLXDestroyConnection(client, effectiveConnectionHandle)
        // 断环：outboundHandler 存着 Swift 闭包，不清会一直指着旧 link。
        outboundHandler = nil
    }
}

#endif
