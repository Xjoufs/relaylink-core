import io

p = "Sources/RelayShim/TransportShim.m"
s = io.open(p, encoding="utf-8").read()

old1 = """    id (^call)(id, SEL, id) = (id (^)(id, SEL, id))objc_msgSend;
    id result = call(client, sel, endpointUUID);
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;"""

new1 = """    id (^call)(id, SEL, id) = (id (^)(id, SEL, id))objc_msgSend;
    id result = nil;
    @try { result = call(client, sel, endpointUUID); } @catch (NSException *e) { return nil; }
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;"""

n = s.count(old1)
s = s.replace(old1, new1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("replaced", n, "try-blocks", s.count("@try"))
