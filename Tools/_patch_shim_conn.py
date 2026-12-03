import io

m = "Sources/RelayShim/TransportShim.m"
h = "Sources/RelayShim/TransportShim.h"
s = io.open(m, encoding="utf-8").read()

# 1) 删掉 RLXResponds（与 RLXInstanceRespondsTo 重复）
old = """BOOL RLXResponds(id client, NSString *selectorName)
{
    if (client == nil || selectorName == nil) { return NO; }
    return [client respondsToSelector:NSSelectorFromString(selectorName)];
}
"""
assert s.count(old) == 1
s = s.replace(old, "", 1)

# 2) 删掉不存在的 selector 包装
old = """// 连接级配件信息：setAccessoryInfo:forConnectionWithUUID:
BOOL RLXSetAccessoryInfoForConnection(id client, id info, NSString *connectionUUID)
{
    SEL sel = NSSelectorFromString(@"setAccessoryInfo:forConnectionWithUUID:");
    if (client == nil || ![client respondsToSelector:sel]) { return NO; }
    typedef BOOL (*RLXSend2)(id, SEL, id, id);
    return ((RLXSend2)(void (*)(void))objc_msgSend)(client, sel, info, connectionUUID);
}

"""
assert s.count(old) == 1
s = s.replace(old, "", 1)

# 3) 两个连接级写入加 @try 并把类型校验补齐；再补一个 setProperty:value:forConnectionWithUUID:
old = """// 连接级字典属性合并：addToDictionaryProperty:values:forConnectionWithUUID:
BOOL RLXAddConnectionDictionaryProperty(id client, NSString *key, id values, NSString *connectionUUID)
{
    SEL sel = NSSelectorFromString(@"addToDictionaryProperty:values:forConnectionWithUUID:");
    if (client == nil || key == nil || ![client respondsToSelector:sel]) { return NO; }
    typedef BOOL (*RLXSend3)(id, SEL, id, id, id);
    return ((RLXSend3)(void (*)(void))objc_msgSend)(client, sel, key, values, connectionUUID);
}"""
new = """// 连接级字典属性合并：addToDictionaryProperty:values:forConnectionWithUUID:
// 返回值不携带成败信息（同一调用里服务端会同时记录成功与找不到），成败一律看回读。
BOOL RLXAddConnectionDictionaryProperty(id client, NSString *key, id values, NSString *connectionUUID)
{
    SEL sel = NSSelectorFromString(@"addToDictionaryProperty:values:forConnectionWithUUID:");
    if (client == nil || key.length == 0 || connectionUUID.length == 0) { return NO; }
    if (![values isKindOfClass:[NSDictionary class]]) { return NO; }
    if (![client respondsToSelector:sel]) { return NO; }
    typedef BOOL (*RLXSend3)(id, SEL, id, id, id);
    @try {
        return ((RLXSend3)(void (*)(void))objc_msgSend)(client, sel, key, values, connectionUUID);
    } @catch (NSException *exception) {
        // 框架内部异常不能越过 ObjC 边界：Swift 侧捕不到，会直接把进程带走。
        NSLog(@"[RelayShim] addToDictionaryProperty 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

// 连接级单键写入：setProperty:value:forConnectionWithUUID:
// 同样不判成败，只用来把 Key/Value 塞进连接属性。
BOOL RLXSetConnectionProperty(id client, NSString *key, id value, NSString *connectionUUID)
{
    SEL sel = NSSelectorFromString(@"setProperty:value:forConnectionWithUUID:");
    if (client == nil || key.length == 0 || value == nil || connectionUUID.length == 0) { return NO; }
    if (![client respondsToSelector:sel]) { return NO; }
    typedef BOOL (*RLXSend3)(id, SEL, id, id, id);
    @try {
        return ((RLXSend3)(void (*)(void))objc_msgSend)(client, sel, key, value, connectionUUID);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] setProperty:value:forConnection 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}"""
assert s.count(old) == 1
s = s.replace(old, new, 1)
io.open(m, "w", encoding="utf-8", newline="\n").write(s)

t = io.open(h, encoding="utf-8").read()
old = "FOUNDATION_EXPORT BOOL RLXSetAccessoryInfoForConnection(id client, id info, NSString *connectionUUID);"
assert t.count(old) == 1
t = t.replace(old, "FOUNDATION_EXPORT BOOL RLXSetConnectionProperty(id client, NSString *key, id value, NSString *connectionUUID);", 1)
old2 = "FOUNDATION_EXPORT BOOL RLXResponds(id client, NSString *selectorName);"
assert t.count(old2) == 1
t = t.replace(old2, "", 1)
io.open(h, "w", encoding="utf-8", newline="\n").write(t)
print("shim ok")
