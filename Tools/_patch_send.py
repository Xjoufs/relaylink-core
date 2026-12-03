import io

p = "Sources/RelayShim/TransportShim.m"
s = io.open(p, encoding="utf-8").read()

old = """    id (^call)(id, SEL, id) = (id (^)(id, SEL, id))objc_msgSend;
    id result = nil;
    @try { result = call(client, sel, endpointUUID); } @catch (NSException *e) { return nil; }
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;"""

new = """    // 与文件内既有写法一致：先 cast 到具体函数指针再调，不要用 block 类型 cast（ARC 会拒）。
    typedef id (*RLXOneArgSend)(id, SEL, id);
    id result = ((RLXOneArgSend)(void (*)(void))objc_msgSend)(client, sel, endpointUUID);
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;"""

n = s.count(old)
s = s.replace(old, new)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("replaced", n, "remaining @try", s.count("@try"))
