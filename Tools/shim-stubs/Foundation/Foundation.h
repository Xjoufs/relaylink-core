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

typedef struct objc_class *Class;
typedef struct objc_selector *SEL;
typedef struct objc_object *id;

#define Nil ((id)0)
#define nil ((id)0)

@class NSString;
@class NSData;
@class NSObject;

@interface NSObject
+ (BOOL)respondsToSelector:(SEL)selector;
- (BOOL)respondsToSelector:(SEL)selector;
@end

// 只声明 TransportShim.m 真正用到的成员，够 clang 过语法就行。
@interface NSString : NSObject
@property (readonly) unsigned long length;
- (BOOL)containsString:(NSString *)other;
+ (instancetype)stringWithUTF8String:(const char *)bytes;
@end

@interface NSArray<__covariant ObjectType> : NSObject
+ (instancetype)array;
@end

@interface NSMutableArray<ObjectType> : NSArray<ObjectType>
- (void)addObject:(ObjectType)object;
@end

Class NSClassFromString(NSString *name);
SEL NSSelectorFromString(NSString *aSelectorName);

#ifdef __cplusplus
}
#endif

#endif
