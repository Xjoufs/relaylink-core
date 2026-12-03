import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 补状态位
old = """    private var probeSentAt: Date?
    private var probeAttempts = 0"""
new = """    private var probeSentAt: Date?
    private var probeAttempts = 0
    /// 握手轮次与下次重试时刻：失败不能每拍都重来，否则就是无限 SYN。
    private var handshakeRounds = 0
    private var retryHandshakeAt: Date?
    /// 每次 start 一代；陈旧回调靠它识别自己已过期（跨线程，所以用加锁的小盒子）。
    private var generation = 0
    private let generationToken = GenerationToken()
    private var locationTicks = 0"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 2) tick 里的协商与断链处理
old = """        if !synced.value {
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
        }
        link?.tick(now: now)
        emitLocationTick()"""
new = """        if !synced.value {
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
        } else if let link {
            switch link.phase {
            case .idle:
                AccessoryHandle.trace("同步完成，发起链路协商")
                link.startHandshake(now: now)
            case .failed, .reset:
                // 失败/RST 之后要退避重来，而且轮次有上限：否则每拍都发 SYN，永远停不下来。
                let due = retryHandshakeAt.map { now >= $0 } ?? true
                if due {
                    if handshakeRounds >= 5 {
                        if handshakeRounds == 5 {
                            handshakeRounds += 1
                            note("链路协商连续失败，已停止重试；请点停止再重来")
                        }
                    } else {
                        handshakeRounds += 1
                        retryHandshakeAt = now.addingTimeInterval(2.0)
                        AccessoryHandle.trace("链路 \\(link.phase.rawValue)，第 \\(handshakeRounds) 轮重来")
                        link.startHandshake(now: now)
                    }
                }
            case .synSent, .established:
                break
            }
            if link.phase == .established, session.phase == .dormant {
                // 链路真正建立才算打开会话：这一步以前漏了，状态机永远停在 dormant。
                applySession(event: .linkOpened)
            }
        }
        link?.tick(now: now)
        emitLocationTick()"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 3) 失败要回 0xAA04，不能让宿主干等
old = """                } catch {
                    self.note("取证书失败：\\(error)")
                }"""
new = """                } catch {
                    self.note("取证书失败：\\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x01])
                }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

old = """                } catch {
                    self.note("签名失败：\\(error)")
                }"""
new = """                } catch {
                    self.note("签名失败：\\(error)")
                    self.send(SessionMessage.authenticationFailed.rawValue, body: [0x02])
                }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

old = """            guard message.body.count == 32 else {
                note("挑战长度不对：\\(message.body.count)")
                return
            }"""
new = """            guard message.body.count == 32 else {
                note("挑战长度不对：\\(message.body.count)")
                send(SessionMessage.authenticationFailed.rawValue, body: [0x03])
                return
            }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 4) 定位流不清屏：只记次数，不每帧写盘
old = """    private func send(_ identifier: UInt16, body: [UInt8]) {
        guard let link else { return }
        note("发送 0x\\(String(format: "%04X", identifier)) \\(body.count)B")
        link.send(IAP2Message(identifier: identifier, body: body))
    }"""
new = """    private func send(_ identifier: UInt16, body: [UInt8]) {
        guard let link else {
            note("链路对象不在，0x\\(String(format: "%04X", identifier)) 丢弃")
            return
        }
        // 定位流每 300ms 一条，不能每条都写盘。
        if identifier == SessionMessage.locationInformation.rawValue {
            locationTicks += 1
            if locationTicks % 20 == 1 {
                note("定位流已发 \\(locationTicks) 帧（\\(body.count)B/帧）")
            }
        } else {
            note("发送 0x\\(String(format: "%04X", identifier)) \\(body.count)B")
        }
        link.send(IAP2Message(identifier: identifier, body: body))
    }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 5) stop 清代际与轮次
old = """        synced.clear()
        probeSentAt = nil
        probeAttempts = 0"""
new = """        synced.clear()
        probeSentAt = nil
        probeAttempts = 0
        handshakeRounds = 0
        retryHandshakeAt = nil
        locationTicks = 0
        generation += 1
        generationToken.value = generation"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 6) start 里记录代际
old = """        attached = true
        do {"""
new = """        attached = true
        generation += 1
        generationToken.value = generation
        do {"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 7) onOutbound 绑定代际：陈旧闭包不许影响新会话
old = """            accessory.onOutbound = { payload in
                let bytes = [UInt8](payload)"""
new = """            let myGeneration = generation
            let token = generationToken
            accessory.onOutbound = { payload in
                guard token.value == myGeneration else { return }
                let bytes = [UInt8](payload)"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 8) 加 GenerationToken 类型
old = """/// 跨线程的一比特信号：框架回调里置位，主 actor 的节拍里读。"""
new = """/// 跨线程代际号：回调先比一次，避免旧连接的回调污染新会话。
final class GenerationToken: @unchecked Sendable {
    private let lock = NSLock()
    private var storage = 0
    var value: Int {
        get {
            lock.lock(); defer { lock.unlock() }
            return storage
        }
        set {
            lock.lock(); defer { lock.unlock() }
            storage = newValue
        }
    }
}

/// 跨线程的一比特信号：框架回调里置位，主 actor 的节拍里读。"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app ok")
