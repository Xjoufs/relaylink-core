// 仅供 Docker 里的 clang 做 -fsyntax-only 用的桩，不参与任何构建。
#ifndef STUB_FOUNDATION_H
#define STUB_FOUNDATION_H

#ifdef __cplusplus
extern "C" {
#endif

#define FOUNDATION_EXPORT extern
#define NS_ASSUME_NONNULL_BEGIN _Pragma("clang assume_nonnull begin")
#define NS_ASSUME_NONNULL_END _Pragma("clang assume_nonnull end")

typedef signed char BOOL;
#define YES ((BOOL)1)
#define NO ((BOOL)0)

typedef unsigned long NSUInteger;
typedef long NSInteger;

typedef struct objc_class *Class;
typedef struct objc_selector *SEL;
typedef struct objc_object *id;

#define Nil ((id)0)
#define nil ((id)0)

@class NSString;
@class NSData;
@class NSObject;

@interface NSObject
- (NSString *)description;
- (id)copy;
+ (BOOL)respondsToSelector:(SEL)selector;
- (BOOL)respondsToSelector:(SEL)selector;
+ (Class)class;
- (Class)class;
- (BOOL)isKindOfClass:(Class)aClass;
@end

// 只声明 TransportShim.m 真正用到的成员，够 clang 过语法就行。
@interface NSString : NSObject
@property (readonly) NSUInteger length;
- (BOOL)containsString:(NSString *)other;
+ (instancetype)string;
+ (instancetype)stringWithUTF8String:(const char *)bytes;
+ (instancetype)stringWithFormat:(NSString *)format, ...;
@end

@interface NSMutableString : NSString
+ (instancetype)string;
- (void)appendFormat:(NSString *)format, ...;
- (void)appendString:(NSString *)other;
@end

typedef struct {
    unsigned long state;
    id __unsafe_unretained *itemsPtr;
    unsigned long *mutationsPtr;
    unsigned long extra[5];
} NSFastEnumerationState;

@protocol NSFastEnumeration
- (NSUInteger)countByEnumeratingWithState:(NSFastEnumerationState *)state
                                  objects:(id __unsafe_unretained *)buffer
                                    count:(NSUInteger)len;
@end

@interface NSArray<__covariant ObjectType> : NSObject <NSFastEnumeration>
+ (instancetype)array;
@end

@interface NSSet<__covariant ObjectType> : NSObject <NSFastEnumeration>
- (NSArray<ObjectType> *)allObjects;
@end

@interface NSMutableArray<ObjectType> : NSArray<ObjectType>
+ (instancetype)array;
- (void)addObject:(ObjectType)object;
@end

@interface NSDictionary<__covariant KeyType, __covariant ObjectType> : NSObject <NSFastEnumeration>
+ (instancetype)dictionary;
- (ObjectType)objectForKey:(KeyType)key;
- (NSUInteger)count;
@end

@interface NSMutableDictionary<__covariant KeyType, __covariant ObjectType>
    : NSDictionary<KeyType, ObjectType>
+ (instancetype)dictionary;
- (void)setObject:(ObjectType)object forKey:(KeyType)key;
- (void)removeObjectForKey:(KeyType)key;
- (void)removeAllObjects;
@end

@interface NSException : NSObject
@property (readonly, copy) NSString *name;
@property (readonly, copy) NSString *reason;
@end

void NSLog(NSString *format, ...);

@interface NSData : NSObject
+ (instancetype)dataWithBytes:(const void *)bytes length:(NSUInteger)length;
@end

Class NSClassFromString(NSString *name);
SEL NSSelectorFromString(NSString *aSelectorName);

#ifdef __cplusplus
}
#endif

#endif
