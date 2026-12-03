# iOS 27.2.1 上"虚拟配件"通道的实测结论

日期：2026-12-03
设备：iPhone17,2（iPhone 16 Pro Max）／iPhone OS 27.2.1 (24B156)
App：`com.xjoufs.azazel`，Ad Hoc 签名，Team `P3VKDRWCK6`，profile `Azazel AdHoc`
框架：`/System/Library/PrivateFrameworks/CoreAccessories.framework`，类 `ACCTransportClient`

## 一句话结论

>`ACCTransportClient` 的"虚拟配件"端点在本进程内**能建、能发布、回调也能装上**，
>但 **daemon（accessoryd）侧不接受任何登记写入**，宿主因此从不与该端点通信。
>表现：探测帧发得出去，回声一条也收不到。

## 证据表（同一次运行，2026-12-03 16:39:40 那轮）

| 步骤 | 调用 | 结果 |
|---|---|---|
| 建连接 | `createConnectionWithType:0 andIdentifier:` | 返回 `__NSCFString`，内容是**框架自己分配的 UUID**（请求的 identifier 被丢弃） |
| 查连接 | `serverConnection` | 非 nil（`server=up`） |
| 建端点 | `createEndpointWithTransportType:5 andProtocol:4 … publishConnection:1` | 成功，`endpointUUIDs` 里出现该 UUID |
| 发布连接 | `publishConnectionWithUUID:` | **true** |
| 装回调 | 建端点时传 `andDataOutHandler:` | **成功**：`endpointDataOutHandlers` 里出现 `<connectionUUID>_<endpointUUID> = __NSMallocBlock__` |
| 登记配件信息 | `setAccessoryInfo:forEndpointWithUUID:` | **false**（换成空 NSDictionary 也是 false） |
| 读配件信息 | `accessoryInfoForEndpointWithUUID:` | **nil** |
| 读端点属性 | `propertiesForEndpointWithUUID:` | **nil** |
| 写端点属性 | `setProperty:value:forEndpointWithUUID:`（Name/Model/Manufacturer/SerialNumber 逐个） | **全部 false** |
| 写端点属性集 | `setProperties:forEndpointWithUUID:` | **false** |
| 读连接配件信息 | `accessoryInfoForConnectionWithUUID:` | 结构存在，但 Name / Model / Manufacturer / HardwareVersion / FirmwareVersionActive / PPID **全是 `<null>`** |
| 发数据（配件→宿主） | `sendOutgoingData:forEndpointWithUUID:connectionUUID:withReply:` | 调用无异常，trace 有 `deliver 6B` ×3（探测帧 `FF 55 02 00 ED 10` 同族） |
| 收数据（宿主→配件） | `dataOutHandler` 回调 | **一次都没有**（trace 无 `inbound` 行） |

失败判定标准写在 `out/trace.txt`：探测 3 次（1.2 s 间隔）后 `gaveUp`，符合 `LinkProfile.capturePending`。

## 排除过的假设（每一条都真机验过）

1. **句柄用错** —— `createConnection` 回显的是框架 UUID，不是入参 identifier。改用回显值后建端点才第一次成功。
2. **transportType / protocol 取值变了** —— 扫了 `0…8 × 0…8 × publish 0/1` 全组合，成功点稳定落在 `t=5 p=4`（与 iAP2 / Generic 一致），其余组合 `created=nil`。取值没变。
3. **publish 时机** —— 先试 `publishConnection:1`（建的同时发布），再试建完再 `publishConnectionWithUUID:`，两者都 `true`，对结果无影响。
4. **回调没装上** —— 见证据表：handler 确实进了 `endpointDataOutHandlers`，key 格式 `<connectionUUID>_<endpointUUID>`。
5. **返回值 ABI 不符** —— `processIncomingData:forEndpointWithUUID:` 实测 `B32@0:8@16@24`（BOOL），我方契约曾按 `v@:@@` 校验而报错；已改为只比参数不比返回。
6. **`endpointUUIDsForConnectionWithUUID:` 返回类型** —— 实测是 **NSSet**，按 NSArray 桥接会 `-[__NSSingleObjectSetI objectAtIndex:]: unrecognized selector` 直接 SIGABRT。已归一化。
7. **属性字典格式** —— 4 键 / 7 键 / 空字典都返回 false，说明不是键名问题。

## 一个必须记住的坑（自伤）

把 **Swift 闭包装进 `NSDictionary`** 再传给 `setEndpointDataOutHandlers:`，进程会被 AMFI 打死：

```
EXC_BAD_ACCESS (SIGKILL)
termination: namespace CODESIGNING, indicator "Invalid Page"
faultingThread: 3   ← 后台跑 attach 的那条
```

`dataOutHandler` 只能通过建端点时的 `andDataOutHandler:` 形参传（形参类型必须是 `void (^)(NSData *)`），
运行期再塞字典这条路走不通。`TransportShim` 里对应的封装已删除。

## 判断

iOS 26/27 起这条私有通道很可能加了对客户端进程的 entitlement 要求
（`com.apple.private.coreaccessories` 一类，仅系统进程持有）。普通 App：

- 能拿到 `ACCTransportClient` 单例；
- 能建连接、建端点、发布、装回调（**全是本地对象图**）；
- 任何需要 daemon 记账的写入一律 `false` / `nil`。

也就是说这不是"参数还没试对"，而是**门在 daemon 那边**。

## 下一步（二选一，都不在这条死路上继续烧）

1. **对照实验**：同一份 IPA、同一份诊断，装到一台 **iOS 18** 的机器上跑。
   - 若 `setAccessoryInfo` 变 `true`、出现 `inbound` → 结论是"iOS 27 收紧"，虚拟配件只能在旧系统上做。
   - 若同样 `false` → 结论是"我们的实现还缺前置步骤（例如必须先通过 secure tunnel / 认证）"，再回头查。
   这一步只要 5 分钟，信息量最大。
2. **转形态 A**：用 PCB1 那套真实配件（芯片签名已打通，见 `hw/MFI-CHIP-2.md`），App 侧只做
   `ExternalAccessory` 客户端。这条路不依赖任何私有 API，能上架。

## 复现命令

```
gh workflow run apple.yml --ref main                      # 构建（约 4 分钟）
gh run download <run> -n RelayLink-adhoc-ipa -D out/dl-ipa
pymobiledevice3 apps install out/dl-ipa/RelayLink.ipa
pymobiledevice3 apps pull com.xjoufs.azazel /Documents/trace.txt out/trace.txt
```

诊断文件有两份：`trace.txt`（时序，含 `deliver` / `inbound` / 各 setter 返回值）、
`diagnostic.txt`（最近 400 行人类可读日志，含类方法表）。
