#ifndef RelayLinkTransportShim_h
#define RelayLinkTransportShim_h

#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

// CoreAccessories 适配层。
//
// 为什么不用 NSInvocation：它在 Swift 里是 NS_SWIFT_UNAVAILABLE，拿不到。
// 所以把动态调用整体挪到 ObjC，Swift 侧只看得见这几个具名函数——参数与返回值
// 的类型在这里写死，签名一旦对不上由 Swift 侧的契约表在加载时拦掉。

/// 按类名取类对象。加载私有框架之后调用。
FOUNDATION_EXPORT Class _Nullable RLXClassNamed(NSString *className);

FOUNDATION_EXPORT id _Nullable RLXSharedClient(Class cls);

FOUNDATION_EXPORT id _Nullable RLXCreateConnection(id client,
                                                   unsigned int transportType,
                                                   NSString *identifier);

FOUNDATION_EXPORT id _Nullable RLXCreateEndpoint(id client,
                                                 unsigned int transportType,
                                                 unsigned int protocolIdentifier,
                                                 NSString *identifier,
                                                 NSString *connectionIdentifier);

FOUNDATION_EXPORT BOOL RLXProcessIncomingData(id client,
                                              NSData *data,
                                              NSString *endpointIdentifier);

FOUNDATION_EXPORT void RLXDestroyEndpoint(id client, NSString *endpointIdentifier);

FOUNDATION_EXPORT void RLXDestroyConnection(id client, NSString *connectionIdentifier);

/// 把运行时里名字包含给定关键字之一的类名列出来。iOS 版本变动时用它定位私有类的新名字。
FOUNDATION_EXPORT NSArray<NSString *> *RLXClassNamesContaining(NSArray<NSString *> *needles);

NS_ASSUME_NONNULL_END

#endif
