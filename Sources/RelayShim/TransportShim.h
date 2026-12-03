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

/// 到配件守护进程的那条 server 连接。为 nil 说明还没起，下面的 launchServer 可以拉起。
FOUNDATION_EXPORT id _Nullable RLXServerConnection(id client);

FOUNDATION_EXPORT void RLXLaunchServer(id client);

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

/// 类上是否存在该实例方法（用于在不同 iOS 版本间挑 selector 形态）。
FOUNDATION_EXPORT BOOL RLXInstanceRespondsTo(id object, NSString *selectorName);

/// 建端点的三种调用形态：4 个参数 / 3 个参数，selector 名由调用方给。
FOUNDATION_EXPORT id RLXCreateEndpointNamed(id client, NSString *selectorName,
                                            unsigned transportType, unsigned protocolIdentifier,
                                            NSString *identifier, id connection);

FOUNDATION_EXPORT id RLXCreateEndpointNamedThree(id client, NSString *selectorName,
                                                 unsigned transportType, unsigned protocolIdentifier,
                                                 NSString *identifier);

/// iOS 27 形态：多出 `andDataOutHandler:` 与 `publishConnection:` 两个参数。
/// selector 名为
///   createEndpointWithTransportType:andProtocol:andIdentifier:andDataOutHandler:forConnectionWithUUID:publishConnection:
/// handler 传 nil 表示"数据由调用方用 processIncomingData: 推进去"。
/// 某条连接下已登记的端点 UUID 列表（端点没建起来时可能是 nil 或空数组）。
FOUNDATION_EXPORT NSArray<NSString *> * _Nullable RLXEndpointUUIDs(id client, NSString *connectionUUID);
FOUNDATION_EXPORT NSString * _Nullable RLXConnectionUUIDForEndpoint(id client, NSString *endpointUUID);
FOUNDATION_EXPORT NSString * _Nullable RLXIdentifierForEndpoint(id client, NSString *endpointUUID);

/// 配件→宿主方向的发送入口（iOS 27 实测 selector，返回 void，末参是 reply block）。
FOUNDATION_EXPORT BOOL RLXSendOutgoingData(id client, NSData *data, NSString *endpointUUID, NSString *connectionUUID);

/// 连接属性 / 配件信息的只读描述（诊断用，拿不到就回 nil）。
FOUNDATION_EXPORT NSString * _Nullable RLXConnectionProperties(id client, NSString *connectionUUID);
FOUNDATION_EXPORT NSString * _Nullable RLXAccessoryInfo(id client, NSString *connectionUUID);

/// 给端点登记配件信息（Name/Model/Manufacturer/SerialNumber/PPID 等），
/// 不登记时 accessoryInfo 全是 <null>，宿主根本不会跟这个配件说话。
FOUNDATION_EXPORT BOOL RLXSetAccessoryInfo(id client, id info, NSString *endpointUUID);

/// 连接级别的配件信息写入（对应 setAccessoryInfo:forConnectionWithUUID:；不存在时返回 NO）。
FOUNDATION_EXPORT BOOL RLXSetAccessoryInfoForConnection(id client, id info, NSString *connectionUUID);

/// 往连接的字典属性里合并条目（对应 addToDictionaryProperty:values:forConnectionWithUUID:）。
FOUNDATION_EXPORT BOOL RLXAddConnectionDictionaryProperty(id client, NSString *key, id values, NSString *connectionUUID);

/// 该 selector 在这个类上是否存在，供上层决定走哪条路。
FOUNDATION_EXPORT BOOL RLXResponds(id client, NSString *selectorName);

/// 端点数据回调的安装与读取（建端点时传的 handler 未必被采纳）。
FOUNDATION_EXPORT void RLXSetEndpointDataOutHandlers(id client, id handlers);
FOUNDATION_EXPORT NSString * _Nullable RLXEndpointDataOutHandlers(id client);

/// 端点属性写入口（多种形态，逐个试）。
FOUNDATION_EXPORT BOOL RLXSetEndpointProperty(id client, NSString *key, id value, NSString *endpointUUID);
FOUNDATION_EXPORT BOOL RLXSetEndpointProperties(id client, id properties, NSString *endpointUUID);
FOUNDATION_EXPORT NSString * _Nullable RLXEndpointProperties(id client, NSString *endpointUUID);

/// 端点维度的配件信息（读回校验用）。
FOUNDATION_EXPORT NSString * _Nullable RLXAccessoryInfoForEndpoint(id client, NSString *endpointUUID);

/// 把连接标记为已发布（系统侧才会看到这个配件）。
FOUNDATION_EXPORT BOOL RLXPublishConnection(id client, NSString *connectionUUID);

/// 框架内部给这条连接分配的 identifier（与我们传进去的 UUID 未必相同）。
/// `createEndpointWithTransportType:...forConnectionWithUUID:` 的末段参数可能吃的是它。
FOUNDATION_EXPORT NSString * _Nullable RLXIdentifierForConnection(id client, NSString *connectionUUID);

FOUNDATION_EXPORT id _Nullable RLXCreateEndpointPublishing(id client,
                                                          unsigned int transportType,
                                                          unsigned int protocolIdentifier,
                                                          NSString *identifier,
                                                          void (^ _Nullable dataOutHandler)(NSString *, NSString *, NSData *),
                                                          NSString *connectionUUID,
                                                          BOOL publishConnection);

/// 某个类里名字包含给定关键字的实例方法名（只用于报错定位）。
FOUNDATION_EXPORT NSArray<NSString *> *RLXInstanceMethodNames(NSString *className, NSArray<NSString *> *needles);

/// 把一个类的全部方法（类方法 + 实例方法）连同 type encoding 摊平成多行文本，
/// 用于在系统升级后一次性看清方法签名到底变成什么样。每行形如 `- foo:bar: @24@0:8@16@24`。
FOUNDATION_EXPORT NSString *RLXClassMethodCensus(NSString *className, NSUInteger methodLimit);

NS_ASSUME_NONNULL_END

#endif
