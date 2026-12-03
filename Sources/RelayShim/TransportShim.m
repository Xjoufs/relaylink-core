#import "TransportShim.h"

// 框架可能只做 assign 式保存：block 必须由我们一直强持有到端点销毁。
static NSMutableDictionary<NSString *, id> *RLXHandlerStore(void)
{
    static NSMutableDictionary<NSString *, id> *store = nil;
    @synchronized ([NSMutableDictionary class]) {
        if (store == nil) {
            store = [NSMutableDictionary dictionary];
        }
    }
    return store;
}


#import <objc/message.h>
#import <objc/runtime.h>
#import <stdlib.h>

// cast 到具体函数指针再调用，而不是直接 objc_msgSend(...)：
// 后者在 ARC 下对返回类型推断不可靠，且变参调用会走错 ABI。

typedef id _Nullable (*RLXZeroArg)(id, SEL);
typedef id _Nullable (*RLXTwoArg)(id, SEL, unsigned int, NSString *);
typedef id _Nullable (*RLXFourArg)(id, SEL, unsigned int, unsigned int, NSString *, NSString *);
typedef BOOL (*RLXBoolTwoArg)(id, SEL, NSData *, NSString *);
typedef void (*RLXVoidOneArg)(id, SEL, NSString *);

Class _Nullable RLXClassNamed(NSString *className) {
    @try {
        return NSClassFromString(className);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXClassNamed 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

id _Nullable RLXSharedClient(Class cls) {
    @try {
        if (cls == Nil) { return nil; }
        SEL selector = NSSelectorFromString(@"sharedClient");
        if (![(id)cls respondsToSelector:selector]) { return nil; }
        return ((RLXZeroArg)(void (*)(void))objc_msgSend)((id)cls, selector);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXSharedClient 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

id _Nullable RLXServerConnection(id client) {
    @try {
        SEL selector = NSSelectorFromString(@"serverConnection");
        if (![client respondsToSelector:selector]) { return nil; }
        return ((RLXZeroArg)(void (*)(void))objc_msgSend)(client, selector);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXServerConnection 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

void RLXLaunchServer(id client) {
    @try {
        SEL selector = NSSelectorFromString(@"launchServer");
        if (![client respondsToSelector:selector]) { return; }
        ((void (*)(id, SEL))(void (*)(void))objc_msgSend)(client, selector);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXLaunchServer 抛了 %@: %@", exception.name, exception.reason);
    }
}

id _Nullable RLXCreateConnection(id client, unsigned int transportType, NSString *identifier) {
    @try {    SEL selector = NSSelectorFromString(@"createConnectionWithType:andIdentifier:");
    if (![client respondsToSelector:selector]) { return nil; }
    return ((RLXTwoArg)(void (*)(void))objc_msgSend)(client, selector, transportType, identifier);

    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXCreateConnection 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

id _Nullable RLXCreateEndpoint(id client,
                               unsigned int transportType,
                               unsigned int protocolIdentifier,
                               NSString *identifier,
                               NSString *connectionIdentifier) {
    @try {
    SEL selector = NSSelectorFromString(@"createEndpointWithTransportType:andProtocol:andIdentifier:forConnection:");
    if (![client respondsToSelector:selector]) { return nil; }
    return ((RLXFourArg)(void (*)(void))objc_msgSend)(client,
                                                      selector,
                                                      transportType,
                                                      protocolIdentifier,
                                                      identifier,
                                                      connectionIdentifier);

    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXCreateEndpoint 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

BOOL RLXProcessIncomingData(id client, NSData *data, NSString *endpointIdentifier) {
    @try {
        SEL selector = NSSelectorFromString(@"processIncomingData:forEndpointWithUUID:");
        if (![client respondsToSelector:selector]) { return NO; }
        // 返回值是真的 BOOL（真机编码 B32@0:8@16@24），照实透传：
        // 恒返回 YES 会让上游把"送达失败"记成 accepted=true。
        return ((RLXBoolTwoArg)(void (*)(void))objc_msgSend)(client, selector, data, endpointIdentifier);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXProcessIncomingData 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

void RLXDestroyEndpoint(id client, NSString *endpointIdentifier) {
    @try {
        SEL selector = NSSelectorFromString(@"destroyEndpointWithUUID:");
        if (![client respondsToSelector:selector]) { return; }
        ((RLXVoidOneArg)(void (*)(void))objc_msgSend)(client, selector, endpointIdentifier);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXDestroyEndpoint 抛了 %@: %@", exception.name, exception.reason);
    }
}

void RLXDestroyConnection(id client, NSString *connectionIdentifier) {
    @try {
        SEL selector = NSSelectorFromString(@"destroyConnectionWithUUID:");
        if ([client respondsToSelector:selector]) {
            ((RLXVoidOneArg)(void (*)(void))objc_msgSend)(client, selector, connectionIdentifier);
        }
        if (connectionIdentifier != nil) {
            @synchronized (RLXHandlerStore()) {
                [RLXHandlerStore() removeObjectForKey:connectionIdentifier];
            }
        }
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXDestroyConnection 抛了 %@: %@", exception.name, exception.reason);
    }
}

NSArray<NSString *> *RLXClassNamesContaining(NSArray<NSString *> *needles) {
    @try {
        unsigned int count = 0;
        Class *classes = objc_copyClassList(&count);
        NSMutableArray<NSString *> *out = [NSMutableArray array];
        if (classes == NULL) { return out; }
        for (unsigned int i = 0; i < count; i++) {
            const char *raw = class_getName(classes[i]);
            if (raw == NULL) { continue; }
            NSString *name = [NSString stringWithUTF8String:raw];
            if (name == nil) { continue; }
            for (NSString *needle in needles) {
                if (needle.length > 0 && [name containsString:needle]) {
                    [out addObject:name];
                    break;
                }
            }
        }
        free(classes);
        return out;
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXClassNamesContaining 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}
BOOL RLXInstanceRespondsTo(id object, NSString *selectorName) {
    @try {
        if (object == nil || selectorName.length == 0) { return NO; }
        return [object respondsToSelector:NSSelectorFromString(selectorName)];
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXInstanceRespondsTo 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

id RLXCreateEndpointNamed(id client, NSString *selectorName,
                          unsigned transportType, unsigned protocolIdentifier,
                          NSString *identifier, id connection) {
    @try {
    SEL selector = NSSelectorFromString(selectorName);
    if (![client respondsToSelector:selector]) { return nil; }
    return ((id (*)(id, SEL, unsigned, unsigned, id, id))(void (*)(void))objc_msgSend)(
        client, selector, transportType, protocolIdentifier, identifier, connection);

    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXCreateEndpointNamed 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

id RLXCreateEndpointNamedThree(id client, NSString *selectorName,
                               unsigned transportType, unsigned protocolIdentifier,
                               NSString *identifier) {
    @try {
    SEL selector = NSSelectorFromString(selectorName);
    if (![client respondsToSelector:selector]) { return nil; }
    return ((id (*)(id, SEL, unsigned, unsigned, id))(void (*)(void))objc_msgSend)(
        client, selector, transportType, protocolIdentifier, identifier);

    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXCreateEndpointNamedThree 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

NSArray<NSString *> *RLXInstanceMethodNames(NSString *className, NSArray<NSString *> *needles) {
    @try {    NSMutableArray<NSString *> *out = [NSMutableArray array];
    Class cls = NSClassFromString(className);
    if (cls == Nil) { return out; }
    unsigned int count = 0;
    Method *methods = class_copyMethodList(cls, &count);
    if (methods == NULL) { return out; }
    for (unsigned int i = 0; i < count; i++) {
        const char *raw = sel_getName(method_getName(methods[i]));
        if (raw == NULL) { continue; }
        NSString *name = [NSString stringWithUTF8String:raw];
        if (name == nil) { continue; }
        for (NSString *needle in needles) {
            if (needle.length > 0 && [name containsString:needle]) {
                [out addObject:name];
                break;
            }
        }
    }
    free(methods);
    return out;

    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXInstanceMethodNames 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

NSString *RLXClassMethodCensus(NSString *className, NSUInteger methodLimit) {
    @try {
        Class cls = NSClassFromString(className);
        if (cls == Nil) {
            return [NSString stringWithFormat:@"(类 %@ 不存在)", className];
        }
        NSMutableString *out = [NSMutableString string];
        [out appendFormat:@"### %@\n", className];
        NSUInteger budget = methodLimit;
        // 先类方法，再实例方法；两条路径都可能藏着建端点的入口。
        Class carriers[2] = { object_getClass(cls), cls };
        const char *marks[2] = { "+", "-" };
        for (int pass = 0; pass < 2; pass++) {
            unsigned int count = 0;
            Method *methods = class_copyMethodList(carriers[pass], &count);
            if (methods == NULL) { continue; }
            for (unsigned int i = 0; i < count && budget > 0; i++, budget--) {
                const char *rawName = sel_getName(method_getName(methods[i]));
                const char *rawTypes = method_getTypeEncoding(methods[i]);
                NSString *name = rawName ? [NSString stringWithUTF8String:rawName] : @"?";
                NSString *types = rawTypes ? [NSString stringWithUTF8String:rawTypes] : @"?";
                [out appendFormat:@"%s %@ %@\n", marks[pass], name, types];
            }
            free(methods);
        }
        return out;
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXClassMethodCensus 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}
id _Nullable RLXCreateEndpointPublishing(id client,
                                         unsigned int transportType,
                                         unsigned int protocolIdentifier,
                                         NSString *identifier,
                                         void (^ _Nullable dataOutHandler)(NSString *, NSString *, NSData *),
                                         NSString *connectionUUID,
                                         BOOL publishConnection) {
    @try {
    SEL selector = NSSelectorFromString(
        @"createEndpointWithTransportType:andProtocol:andIdentifier:andDataOutHandler:forConnectionWithUUID:publishConnection:");
    if (![client respondsToSelector:selector]) { return nil; }
    // 实测 encoding：@52@0:8i16i20@24@?32@40B48
    //   返回 id；两个 int；identifier:NSString；dataOutHandler:block；connectionUUID:NSString；publish:BOOL
    // 注意 dataOutHandler 是 code block，传 nil 很可能被直接拒绝（返回 nil 而不是抛错），
    // 所以调用方没给的时候兜一个空实现。
    if (dataOutHandler == nil) {
        static void (^noop)(NSString *, NSString *, NSData *) = ^(NSString *connection, NSString *endpoint, NSData *payload) {
            (void)connection; (void)endpoint; (void)payload;
        };
        dataOutHandler = noop;
    }
    // 关键：block 必须 heap 化。Swift 传进来的闭包桥接成 block 后可能还是栈上的，
    // 框架若只存指针，函数返回后就是悬垂指针 —— 表现为 handlers 为空、宿主永远不回数据。
    void (^handler)(NSString *, NSString *, NSData *) = [dataOutHandler copy];
    // 关键之二：copy 出来的堆 block 只有局部强引用的话，本函数返回就被 ARC 释放，
    // 而框架按 assign 语义保存指针 —— 第一次回调就是野指针。所以按连接号常驻登记。
    if (handler != nil) {
        NSString *storeKey = connectionUUID ?: @"?";
        @synchronized (RLXHandlerStore()) {
            [RLXHandlerStore() setObject:handler forKey:storeKey];
        }
    }
    return ((id (*)(id, SEL, int, int, id, id, id, BOOL))(void (*)(void))objc_msgSend)(
        client, selector, (int)transportType, (int)protocolIdentifier, identifier, handler, connectionUUID, publishConnection);

    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXCreateEndpointPublishing 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}
NSArray<NSString *> * _Nullable RLXEndpointUUIDs(id client, NSString *connectionUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"endpointUUIDsForConnectionWithUUID:");
        if (![client respondsToSelector:selector]) { return nil; }
        id value = ((id (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, connectionUUID);
        if (value == nil) { return nil; }
        // 实测这里回的是 NSSet 而不是 NSArray：直接按 NSArray 桥接会在 objectAtIndex: 上崩掉。
        if ([value isKindOfClass:[NSSet class]]) {
            return (NSArray<NSString *> *)[(NSSet *)value allObjects];
        }
        if ([value isKindOfClass:[NSArray class]]) {
            return (NSArray<NSString *> *)value;
        }
        return nil;
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXEndpointUUIDs 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}
BOOL RLXSendOutgoingData(id client, NSData *data, NSString *endpointUUID, NSString *connectionUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"sendOutgoingData:forEndpointWithUUID:connectionUUID:withReply:");
        if (![client respondsToSelector:selector]) { return NO; }
        // 实测 encoding：v48@0:8@16@24@32@?40 —— 返回 void，末参是 reply block；传 nil 表示不需要回执。
        ((void (*)(id, SEL, id, id, id, id))(void (*)(void))objc_msgSend)(
            client, selector, data, endpointUUID, connectionUUID, nil);
        return YES;
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXSendOutgoingData 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

void RLXSetEndpointDataOutHandlers(id client, id handlers) {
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
        ((void (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, handlers);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXSetEndpointDataOutHandlers 抛了 %@: %@", exception.name, exception.reason);
    }
}

NSString * _Nullable RLXEndpointDataOutHandlers(id client) {
    @try {
        SEL selector = NSSelectorFromString(@"endpointDataOutHandlers");
        if (![client respondsToSelector:selector]) { return nil; }
        id value = ((id (*)(id, SEL))(void (*)(void))objc_msgSend)(client, selector);
        return value == nil ? nil : [value description];
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXEndpointDataOutHandlers 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

BOOL RLXSetEndpointProperty(id client, NSString *key, id value, NSString *endpointUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"setProperty:value:forEndpointWithUUID:");
        if (![client respondsToSelector:selector]) { return NO; }
        return ((BOOL (*)(id, SEL, id, id, id))(void (*)(void))objc_msgSend)(client, selector, key, value, endpointUUID);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXSetEndpointProperty 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

BOOL RLXSetEndpointProperties(id client, id properties, NSString *endpointUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"setProperties:forEndpointWithUUID:");
        if (![client respondsToSelector:selector]) { return NO; }
        return ((BOOL (*)(id, SEL, id, id))(void (*)(void))objc_msgSend)(client, selector, properties, endpointUUID);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXSetEndpointProperties 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

NSString * _Nullable RLXEndpointProperties(id client, NSString *endpointUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"propertiesForEndpointWithUUID:");
        if (![client respondsToSelector:selector]) { return nil; }
        id value = ((id (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, endpointUUID);
        return value == nil ? nil : [value description];
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXEndpointProperties 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

NSString * _Nullable RLXAccessoryInfoForEndpoint(id client, NSString *endpointUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"accessoryInfoForEndpointWithUUID:");
        if (![client respondsToSelector:selector]) { return nil; }
        id value = ((id (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, endpointUUID);
        return value == nil ? nil : [value description];
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXAccessoryInfoForEndpoint 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

BOOL RLXSetAccessoryInfo(id client, id info, NSString *endpointUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"setAccessoryInfo:forEndpointWithUUID:");
        if (![client respondsToSelector:selector]) { return NO; }
        return ((BOOL (*)(id, SEL, id, id))(void (*)(void))objc_msgSend)(client, selector, info, endpointUUID);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXSetAccessoryInfo 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

NSString * _Nullable RLXConnectionProperties(id client, NSString *connectionUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"propertiesForConnectionWithUUID:");
        if (![client respondsToSelector:selector]) { return nil; }
        id value = ((id (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, connectionUUID);
        return value == nil ? nil : [value description];
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXConnectionProperties 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

NSString * _Nullable RLXAccessoryInfo(id client, NSString *connectionUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"accessoryInfoForConnectionWithUUID:");
        if (![client respondsToSelector:selector]) { return nil; }
        id value = ((id (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, connectionUUID);
        return value == nil ? nil : [value description];
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXAccessoryInfo 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}

BOOL RLXPublishConnection(id client, NSString *connectionUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"publishConnectionWithUUID:");
        if (![client respondsToSelector:selector]) { return NO; }
        return ((BOOL (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, connectionUUID);
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXPublishConnection 抛了 %@: %@", exception.name, exception.reason);
        return NO;
    }
}

NSString * _Nullable RLXIdentifierForConnection(id client, NSString *connectionUUID) {
    @try {
        SEL selector = NSSelectorFromString(@"identifierForConnectionWithUUID:");
        if (![client respondsToSelector:selector]) { return nil; }
        // 实测 encoding：@24@0:8@16 —— 一个入参、返回对象。
        id identifier = ((id (*)(id, SEL, id))(void (*)(void))objc_msgSend)(client, selector, connectionUUID);
        return [identifier isKindOfClass:[NSString class]] ? (NSString *)identifier : nil;
    } @catch (NSException *exception) {
        NSLog(@"[RelayShim] RLXIdentifierForConnection 抛了 %@: %@", exception.name, exception.reason);
        return nil;
    }
}


// 端点 -> 连接 UUID（对应 connectionUUIDForEndpointWithUUID:）
NSString * _Nullable RLXConnectionUUIDForEndpoint(id client, NSString *endpointUUID)
{
    SEL sel = NSSelectorFromString(@"connectionUUIDForEndpointWithUUID:");
    if (client == nil || endpointUUID == nil || ![client respondsToSelector:sel]) { return nil; }
    // 与文件内既有写法一致：先 cast 到具体函数指针再调，不要用 block 类型 cast（ARC 会拒）。
    typedef id (*RLXOneArgSend)(id, SEL, id);
    id result = ((RLXOneArgSend)(void (*)(void))objc_msgSend)(client, sel, endpointUUID);
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;
}

// 端点 -> identifier（对应 identifierForEndpointWithUUID:）
NSString * _Nullable RLXIdentifierForEndpoint(id client, NSString *endpointUUID)
{
    SEL sel = NSSelectorFromString(@"identifierForEndpointWithUUID:");
    if (client == nil || endpointUUID == nil || ![client respondsToSelector:sel]) { return nil; }
    // 与文件内既有写法一致：先 cast 到具体函数指针再调，不要用 block 类型 cast（ARC 会拒）。
    typedef id (*RLXOneArgSend)(id, SEL, id);
    id result = ((RLXOneArgSend)(void (*)(void))objc_msgSend)(client, sel, endpointUUID);
    return [result isKindOfClass:[NSString class]] ? (NSString *)result : nil;
}



// 连接级字典属性合并：addToDictionaryProperty:values:forConnectionWithUUID:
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
}
