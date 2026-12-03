import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, why):
    global s
    assert s.count(old) == 1, why
    s = s.replace(old, new, 1)

# 1) 收到真正的 iAP2 帧（FF 5A）就直接当同步完成：不再发 6 字节探测串。
sub("""                if bytes.count >= 6, Array(bytes.prefix(5)) == [0xFF, 0x55, 0x02, 0x00, 0xEE] {
                    if bytes[5] == 0x11 {
                        AccessoryHandle.trace("回链路同步 EE 10")
                        handle.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])
                    }
                    // 任何一侧的同步包都说明链路通了，可以进入协商。
                    synced.set()
                }""",
    """                // 只要收到合法 iAP2 帧，说明对端已经在跟我们说话了，同步阶段直接结束。
                if bytes.count >= 2, bytes[0] == 0xFF, bytes[1] == 0x5A {
                    if !synced.value { AccessoryHandle.trace("收到 iAP2 帧，同步完成") }
                    synced.set()
                }""", "inbound sync")

# 2) tick 在有句柄后立刻握手，不再等同步探测。
sub("""        let now = Date()
        if !synced.value {
            let due = probeSentAt.map { now.timeIntervalSince($0) >= 1.2 } ?? true
            // 探测是链路同步的唯一入口，失败没有替代路径，所以一直发到有回应为止。
            if due, probeAttempts < 30, let handle {
                probeAttempts += 1
                probeSentAt = now
                if probeAttempts <= 3 || probeAttempts % 10 == 0 {
                    AccessoryHandle.trace("发同步探测 \\(probeAttempts)")
                }
                handle.deliver(Self.probeBytes)
            }
        } else if let link {""",
    """        let now = Date()
        // 不再发 6 字节同步探测：对端的 iAP2 解析器会把这种裸字节当噪声，
        // 正确做法是我们自己先发 SYN 协商链路参数。
        if let link {""", "tick probe")

# 3) 删掉不再使用的探测常量与状态
sub("""    private static let probeBytes: [UInt8] = [0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10]
    private static let syncRequest: [UInt8] = [0xFF, 0x55, 0x02, 0x00, 0xEE, 0x11]
""", "", "probe consts")
sub("""    /// 探测（链路同步）阶段的进度。EE 10 是同步包，收到任一侧的同步包就可以开始协商。
    private var probeSentAt: Date?
    private var probeAttempts = 0
""", "", "probe state")
sub("""        probeSentAt = nil
        probeAttempts = 0
""", "", "probe reset")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("probe removed")
