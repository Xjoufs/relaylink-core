import io

# 1) 桩补 NSMutableDictionary（必须在 NSDictionary 之后声明）
p = "Tools/shim-stubs/Foundation/Foundation.h"
s = io.open(p, encoding="utf-8").read()
anchor = """@interface NSException : NSObject"""
add = """@interface NSMutableDictionary<__covariant KeyType, __covariant ObjectType>
    : NSDictionary<KeyType, ObjectType>
+ (instancetype)dictionary;
- (void)setObject:(ObjectType)object forKey:(KeyType)key;
- (void)removeAllObjects;
@end

@interface NSException : NSObject"""
assert s.count(anchor) == 1
s = s.replace(anchor, add, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)

# 2) 把 dispatch_once 换成 @synchronized 惰性初始化：桩里没有 libdispatch，
#    而且这在 ObjC 里等价且更简单。
q = "Sources/RelayShim/TransportShim.m"
t = io.open(q, encoding="utf-8").read()
old = """    static NSMutableDictionary<NSString *, id> *store = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ store = [NSMutableDictionary dictionary]; });
    return store;"""
new = """    static NSMutableDictionary<NSString *, id> *store = nil;
    @synchronized ([NSMutableDictionary class]) {
        if (store == nil) {
            store = [NSMutableDictionary dictionary];
        }
    }
    return store;"""
assert t.count(old) == 1
t = t.replace(old, new, 1)
io.open(q, "w", encoding="utf-8", newline="\n").write(t)
print("stub + store fixed")
