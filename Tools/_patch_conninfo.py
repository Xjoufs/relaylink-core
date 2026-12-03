import io

h = "Sources/RelayShim/TransportShim.h"
s = io.open(h, encoding="utf-8").read()
if 'RLXSetAccessoryInfoForConnection' not in s:
    anchor = 'FOUNDATION_EXPORT BOOL RLXSetAccessoryInfo(id client, id info, NSString *endpointUUID);'
    assert anchor in s
    s = s.replace(anchor, anchor + '''

/// 连接级别的配件信息写入（对应 setAccessoryInfo:forConnectionWithUUID:；不存在时返回 NO）。
FOUNDATION_EXPORT BOOL RLXSetAccessoryInfoForConnection(id client, id info, NSString *connectionUUID);

/// 往连接的字典属性里合并条目（对应 addToDictionaryProperty:values:forConnectionWithUUID:）。
FOUNDATION_EXPORT BOOL RLXAddConnectionDictionaryProperty(id client, NSString *key, id values, NSString *connectionUUID);

/// 该 selector 在这个类上是否存在，供上层决定走哪条路。
FOUNDATION_EXPORT BOOL RLXResponds(id client, NSString *selectorName);''', 1)
    io.open(h, "w", encoding="utf-8", newline="\n").write(s)
    print("h ok")

m = "Sources/RelayShim/TransportShim.m"
s = io.open(m, encoding="utf-8").read()
if 'RLXSetAccessoryInfoForConnection' not in s:
    s += '''

BOOL RLXResponds(id client, NSString *selectorName)
{
    if (client == nil || selectorName == nil) { return NO; }
    return [client respondsToSelector:NSSelectorFromString(selectorName)];
}

// 连接级配件信息：setAccessoryInfo:forConnectionWithUUID:
BOOL RLXSetAccessoryInfoForConnection(id client, id info, NSString *connectionUUID)
{
    SEL sel = NSSelectorFromString(@"setAccessoryInfo:forConnectionWithUUID:");
    if (client == nil || ![client respondsToSelector:sel]) { return NO; }
    typedef BOOL (*RLXSend2)(id, SEL, id, id);
    return ((RLXSend2)(void (*)(void))objc_msgSend)(client, sel, info, connectionUUID);
}

// 连接级字典属性合并：addToDictionaryProperty:values:forConnectionWithUUID:
BOOL RLXAddConnectionDictionaryProperty(id client, NSString *key, id values, NSString *connectionUUID)
{
    SEL sel = NSSelectorFromString(@"addToDictionaryProperty:values:forConnectionWithUUID:");
    if (client == nil || key == nil || ![client respondsToSelector:sel]) { return NO; }
    typedef BOOL (*RLXSend3)(id, SEL, id, id, id);
    return ((RLXSend3)(void (*)(void))objc_msgSend)(client, sel, key, values, connectionUUID);
}
'''
    io.open(m, "w", encoding="utf-8", newline="\n").write(s)
    print("m ok")

b = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(b, encoding="utf-8").read()
old = """                            let accessoryInfo: NSDictionary = ["""
new = """                            // 连接级的配件信息才是"这是个什么配件"的正本：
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
                            let hasConnSetter = RLXResponds(client, "setAccessoryInfo:forConnectionWithUUID:")
                            onTrace?("has setAccessoryInfo:forConnection=\\(hasConnSetter ? 1 : 0)")
                            if hasConnSetter {
                                let ok = RLXSetAccessoryInfoForConnection(client, connectionInfoDict, handle)
                                onTrace?("setAccessoryInfo(conn) -> \\(ok)")
                                let infoAfter = (RLXAccessoryInfo(client, handle) ?? "nil").prefix(200)
                                onTrace?("conn accessory=\\(infoAfter)")
                            }
                            let accessoryInfo: NSDictionary = ["""
assert s.count(old) == 1
s = s.replace(old, new, 1)
io.open(b, "w", encoding="utf-8", newline="\n").write(s)
print("swift ok")
