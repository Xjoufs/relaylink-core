import io

p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()

old = """                            let hasConnSetter = RLXResponds(client, "setAccessoryInfo:forConnectionWithUUID:")
                            onTrace?("has setAccessoryInfo:forConnection=\\(hasConnSetter ? 1 : 0)")
                            if hasConnSetter {
                                let ok = RLXSetAccessoryInfoForConnection(client, connectionInfoDict, handle)
                                onTrace?("setAccessoryInfo(conn) -> \\(ok)")
                                let infoAfter = (RLXAccessoryInfo(client, handle) ?? "nil").prefix(200)
                                onTrace?("conn accessory=\\(infoAfter)")
                            }"""
new = """                            // 连接级写入只有两条有实测编码证据的路：addToDictionaryProperty 与
                            // setProperty。setAccessoryInfo:forConnectionWithUUID: 在本机方法表里
                            // 根本不存在（只有 forEndpoint 版本），所以不再尝试它。
                            let added = RLXAddConnectionDictionaryProperty(client, "AccessoryInfo", connectionInfoDict, handle)
                            onTrace?("addToDictionaryProperty(AccessoryInfo) -> \\(added ? 1 : 0)")
                            for (key, value) in connectionInfoDict {
                                guard let key = key as? String, let value = value as? String else { continue }
                                _ = RLXSetConnectionProperty(client, key, value, handle)
                            }
                            // 成败一律看回读：这两个调用的返回值不携带成败信息。
                            let infoAfter = (RLXConnectionProperties(client, handle) ?? "nil").prefix(300)
                            onTrace?("conn properties=\\(infoAfter)")"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

# 反向探针：sendOutgoingData 的返回值不可信，标清楚
s = s.replace("""                            let reverseOK = RLXSendOutgoingData(client, reverseProbe, effectiveKey, handle)
                            onTrace?("reverseProbe 6B sendOutgoing=\\(reverseOK ? 1 : 0)")""",
"""                            let reverseOK = RLXSendOutgoingData(client, reverseProbe, effectiveKey, handle)
                            onTrace?("reverseProbe 6B sendOutgoing=\\(reverseOK ? 1 : 0)（返回值不判成败）")""", 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("accessory ok")
