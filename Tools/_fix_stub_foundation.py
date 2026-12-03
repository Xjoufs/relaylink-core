import io

p = "Tools/shim-stubs/Foundation/Foundation.h"
s = io.open(p, encoding="utf-8").read()
if "NSDictionary" not in s:
    anchor = "@interface NSData : NSObject"
    add = """@interface NSDictionary<__covariant KeyType, __covariant ObjectType> : NSObject <NSFastEnumeration>
+ (instancetype)dictionary;
- (ObjectType)objectForKey:(KeyType)key;
- (NSUInteger)count;
@end

@interface NSException : NSObject
@property (readonly, copy) NSString *name;
@property (readonly, copy) NSString *reason;
@end

void NSLog(NSString *format, ...);

"""
    assert s.count(anchor) == 1
    s = s.replace(anchor, add + anchor, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("stub ok")
