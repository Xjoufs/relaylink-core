import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

old = """    /// 探测（链路同步）阶段的进度。EE 10 是同步包，收到任一侧的同步包就可以开始协商。
    private var probeSentAt: Date?
    private var probeAttempts = 0
    private var handshakeStarted = false"""
new = """    /// 探测（链路同步）阶段的进度。EE 10 是同步包，收到任一侧的同步包就可以开始协商。
    private var probeSentAt: Date?
    private var probeAttempts = 0
    /// 回调在框架线程上触发，节拍在主 actor 上跑，用一个加锁的布尔传信。
    private let synced = SyncFlag()"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

old2 = """                if bytes.count >= 6, Array(bytes.prefix(5)) == [0xFF, 0x55, 0x02, 0x00, 0xEE], bytes[5] == 0x11 {
                    AccessoryHandle.trace("回链路同步 EE 10")
                    handle.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])
                }
                link.feed(bytes)"""
new2 = """                if bytes.count >= 6, Array(bytes.prefix(5)) == [0xFF, 0x55, 0x02, 0x00, 0xEE] {
                    if bytes[5] == 0x11 {
                        AccessoryHandle.trace("回链路同步 EE 10")
                        handle.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])
                    }
                    // 任何一侧的同步包都说明链路通了，可以进入协商。
                    synced.set()
                }
                link.feed(bytes)"""
assert s.count(old2) == 1
s = s.replace(old2, new2, 1)
# 闭包要捕获 synced
s = s.replace("""            let link = IAP2Link { bytes in handle.deliver(bytes) }""",
              """            let synced = self.synced
            let link = IAP2Link { bytes in handle.deliver(bytes) }""", 1)

old3 = """        if !handshakeStarted {
            let due = probeSentAt.map { now.timeIntervalSince($0) >= 1.2 } ?? true
            if due, probeAttempts < 3, let handle {
                probeAttempts += 1
                probeSentAt = now
                AccessoryHandle.trace("发同步探测 \\(probeAttempts)/3")
                handle.deliver(Self.probeBytes)
            }
        }"""
new3 = """        if !synced.value {
            let due = probeSentAt.map { now.timeIntervalSince($0) >= 1.2 } ?? true
            if due, probeAttempts < 3, let handle {
                probeAttempts += 1
                probeSentAt = now
                AccessoryHandle.trace("发同步探测 \\(probeAttempts)/3")
                handle.deliver(Self.probeBytes)
            }
        } else if link?.phase == .idle || link?.phase == .failed {
            // 同步通了才谈链路参数：探测只说明对面在，SYN 才建立会话。
            AccessoryHandle.trace("同步完成，发起链路协商")
            link?.startHandshake(now: now)
        }"""
assert s.count(old3) == 1
s = s.replace(old3, new3, 1)

old4 = """        handshakeStarted = false
        probeSentAt = nil"""
new4 = """        synced.clear()
        probeSentAt = nil"""
assert s.count(old4) == 1
s = s.replace(old4, new4, 1)

# 追加班尾补上 SyncFlag 类型
s = s.replace("""final class AccessoryHandle: @unchecked Sendable {""",
"""/// 跨线程的一比特信号：框架回调里置位，主 actor 的节拍里读。
final class SyncFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var flag = false
    var value: Bool {
        lock.lock(); defer { lock.unlock() }
        return flag
    }
    func set() {
        lock.lock(); defer { lock.unlock() }
        flag = true
    }
    func clear() {
        lock.lock(); defer { lock.unlock() }
        flag = false
    }
}

final class AccessoryHandle: @unchecked Sendable {""", 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
