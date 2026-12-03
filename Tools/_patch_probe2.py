import io

p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()

# A) 建端点前先开一条全新连接，插到句柄列表最前面：
#    用来排除"连接放置太久、服务端已回收"这条残留假设（也顺带测创建即用是否幂等）。
old_a = """            handles.append(connectionIdentifier)"""
new_a = """            // 新想法之一：用"刚建好、还没被任何调用碰过"的连接先试一次。
            // 若只有它成功，说明旧连接的失败是状态残留（服务端已回收），不是入参不合法。
            let freshIdent = UUID().uuidString
            if let fresh = RLXCreateConnection(client, 0, freshIdent) as? NSString {
                let freshHandle = fresh as String
                onTrace?("freshConn=\\(freshHandle.prefix(8)) ident=\\(freshIdent.prefix(8)) sameAsOld=\\(freshHandle == connectionIdentifier)")
                handles.insert(freshHandle, at: 0)
            } else {
                onTrace?("freshConn=nil")
            }
            handles.append(connectionIdentifier)"""
assert s.count(old_a) == 1
s = s.replace(old_a, new_a, 1)

# B) 反向探针：主动经"宿主方向"发一帧，看 dataOutHandler 是否被唤起。
#    这是第 5 条（回调注册但从不触发）的判据：能唤起=派发路径通、卡在上游无数据。
old_b = """                            onTrace?("handlers=\\((RLXEndpointDataOutHandlers(client) ?? "nil").prefix(160))")
                            return effectiveKey"""
new_b = """                            onTrace?("handlers=\\((RLXEndpointDataOutHandlers(client) ?? "nil").prefix(160))")
                            // 反向探针：从配件侧主动发一帧，观察 dataOutHandler 是否被唤起。
                            // 唤起 => 派发路径通，卡在"上游没有数据"；不唤起 => 派发路径没接上。
                            let reverseProbe = Data([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x11])
                            let reverseOK = RLXSendOutgoingData(client, reverseProbe, effectiveKey, handle)
                            onTrace?("reverseProbe 6B sendOutgoing=\\(reverseOK ? 1 : 0)")
                            return effectiveKey"""
assert s.count(old_b) == 1
s = s.replace(old_b, new_b, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok", s.count("reverseProbe"), s.count("freshConn"))
