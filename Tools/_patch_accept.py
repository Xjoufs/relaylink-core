import io

p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()

old = """                        let endpointKey = now.first ?? trial
                        if created != nil || !endpointKey.isEmpty {"""
new = """                        // 关键修正：`created != nil || !endpointKey.isEmpty` 恒成立（trial 永远非空），
                        // 于是第一次失败就被当成成功、整个扫描从没真正跑过（171 次 try 全部 created=nil 的由来）。
                        // 判据改成"要么返回对象，要么枚举里真出现了端点"。
                        let endpointKey = now.first ?? trial
                        if created != nil || !now.isEmpty {"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 失败路径上也把映射查一遍：为什么这个连接上没有端点。
old2 = """            throw BridgeError.invocationFailed("""
new2 = """            onTrace?("scan done, before=\\(before.count) handles=\\(handles.count) candidates=\\(candidates.count)")
            for handle in handles.prefix(2) {
                let mapped = RLXIdentifierForConnection(client, handle) ?? "nil"
                onTrace?("  handle=\\(handle.prefix(8)) ident=\\(mapped.prefix(8)) endpoints=\\((RLXEndpointUUIDs(client, handle) as? [String] ?? []).count)")
            }
            throw BridgeError.invocationFailed("""
assert s.count(old2) == 1
s = s.replace(old2, new2, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
