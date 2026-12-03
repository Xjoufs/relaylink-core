import io

p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()

old = """                        let endpointKey = now.first ?? trial
                        if created != nil || !endpointKey.isEmpty {"""
new = """                        // 关键修正：`created != nil || !endpointKey.isEmpty` 恒成立（trial 永远非空），
                        // 于是第一次失败就被当成成功，整个扫描从没真正跑过。
                        // 判据改成"要么返回对象，要么枚举里真出现了端点"。
                        let endpointKey = now.first ?? trial
                        if created != nil || !now.isEmpty {"""
if s.count(old) == 1:
    s = s.replace(old, new, 1)
    print("accept-condition patched")
else:
    print("accept-condition ALREADY", s.count(old))

old2 = """            throw BridgeError.invocationFailed(
                "createEndpoint 全组合都失败"""
new2 = """            onTrace?("scan done before=\\(before.count) handles=\\(handles.count) candidates=\\(candidates.count)")
            for handle in handles.prefix(2) {
                let mapped = RLXIdentifierForConnection(client, handle) ?? "nil"
                onTrace?("  handle=\\(handle.prefix(8)) ident=\\(mapped.prefix(8)) endpoints=\\((RLXEndpointUUIDs(client, handle) as? [String] ?? []).count)")
            }
            throw BridgeError.invocationFailed(
                "createEndpoint 全组合都失败"""
if s.count(old2) == 1:
    s = s.replace(old2, new2, 1)
    print("throw-anchor patched")
else:
    print("throw-anchor MISS", s.count(old2))

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
