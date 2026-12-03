import io

p = "Sources/RelayShim/TransportShim.m"
s = io.open(p, encoding="utf-8").read()

old = """void RLXSetEndpointDataOutHandlers(id client, id handlers) {
    @try {
        SEL selector = NSSelectorFromString(@"setEndpointDataOutHandlers:");
        if (![client respondsToSelector:selector]) { return; }
        ((void (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, handlers);"""

new = """void RLXSetEndpointDataOutHandlers(id client, id handlers) {
    @try {
        // 框架若是 assign 式保存，登记完这个 block 的生命周期就归我们了：
        // 必须在本地强持有到进程结束，否则第一次回调就是野指针。
        @synchronized (RLXHandlerStore()) {
            [RLXHandlerStore() removeAllObjects];
            if (handlers != nil) {
                [RLXHandlerStore() setObject:handlers forKey:@"handlers"];
            }
        }
        SEL selector = NSSelectorFromString(@"setEndpointDataOutHandlers:");
        if (![client respondsToSelector:selector]) { return; }
        ((void (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, handlers);"""

assert s.count(old) == 1
s = s.replace(old, new, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("handler retained")
