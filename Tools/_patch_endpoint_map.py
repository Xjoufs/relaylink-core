import io, re, sys

H = 'Sources/RelayShim/TransportShim.h'
M = 'Sources/RelayShim/TransportShim.m'
B = 'Sources/RelayLink/AccessoryBridge.swift'

# 1) shim 补两个映射查询：端点 -> 连接 / 端点 -> identifier
h = io.open(H, encoding='utf-8').read()
if 'RLXConnectionUUIDForEndpoint' not in h:
    anchor = 'FOUNDATION_EXPORT NSArray<NSString *> * _Nullable RLXEndpointUUIDs(id client, NSString *connectionUUID);'
    add = anchor + '''
FOUNDATION_EXPORT NSString * _Nullable RLXConnectionUUIDForEndpoint(id client, NSString *endpointUUID);
FOUNDATION_EXPORT NSString * _Nullable RLXIdentifierForEndpoint(id client, NSString *endpointUUID);'''
    assert anchor in h
    h = h.replace(anchor, add, 1)
    io.open(H, 'w', encoding='utf-8', newline='\n').write(h)
    print('h ok')

m = io.open(M, encoding='utf-8').read()
if 'RLXConnectionUUIDForEndpoint' not in m:
    # 追加在文件末尾，内部用 respondsToSelector 避免版本差异直接崩
    m += '''

// 端点 -> 连接 UUID（对应 connectionUUIDForEndpointWithUUID:）
NSString * _Nullable RLXConnectionUUIDForEndpoint(id client, NSString *endpointUUID)
{
    SEL sel = NSSelectorFromString(@"connectionUUIDForEndpointWithUUID:");
    if (client == nil || endpointUUID == nil || ![client respondsToSelector:sel]) { return nil; }
    id (^call)(id, SEL, id) = (id (^)(id, SEL, id))objc_msgSend;
    id result = call(client, sel, endpointUUID);
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;
}

// 端点 -> identifier（对应 identifierForEndpointWithUUID:）
NSString * _Nullable RLXIdentifierForEndpoint(id client, NSString *endpointUUID)
{
    SEL sel = NSSelectorFromString(@"identifierForEndpointWithUUID:");
    if (client == nil || endpointUUID == nil || ![client respondsToSelector:sel]) { return nil; }
    id (^call)(id, SEL, id) = (id (^)(id, SEL, id))objc_msgSend;
    id result = call(client, sel, endpointUUID);
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;
}
'''
    io.open(M, 'w', encoding='utf-8', newline='\n').write(m)
    print('m ok')

# 2) Swift 侧：建端点成功后立刻把映射关系摊出来；并对失败路径加"新建连接再立刻建端点"
s = io.open(B, encoding='utf-8').read()

old = '''                            endpointIdentifier = effectiveKey
                            onTrace?("endpointKey=\\(effectiveKey)")'''
new = '''                            endpointIdentifier = effectiveKey
                            onTrace?("endpointKey=\\(effectiveKey)")
                            // 新证据所需的映射查询：端点究竟挂在哪个连接、identifier 是什么。
                            // 若 connectionUUID 回空，说明这个键根本没被服务端登记。
                            let mappedConn = RLXConnectionUUIDForEndpoint(client, effectiveKey) ?? "nil"
                            let mappedIdent = RLXIdentifierForEndpoint(client, effectiveKey) ?? "nil"
                            onTrace?("map endpoint->conn=\\(mappedConn.prefix(8)) ident=\\(mappedIdent)")
                            onTrace?("map conn->ident=\\(RLXIdentifierForConnection(client, handle) ?? "nil")")'''
assert old in s, 'anchor1 missing'
s = s.replace(old, new, 1)

io.open(B, 'w', encoding='utf-8', newline='\n').write(s)
print('swift ok')
