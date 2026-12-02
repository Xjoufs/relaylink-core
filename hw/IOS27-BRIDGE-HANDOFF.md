# 交接：私有传输框架在 iOS 27 上的运行时兼容排查

## 一句话
一个 iOS App 通过 `dlopen` 加载系统私有框架 `CoreAccessories.framework`，用 `ACCTransportClient` 注册一个虚拟配件端点。在 iOS 18 / 26 上工作正常，在 **iOS 27.2.1** 上连续三处 ABI 变化把流程打断。现在需要有人把「运行时自适应」这一层写对。

## 环境事实（都是实测，不要怀疑）
- 设备：`iPhone17,2`，**iOS 27.2.1**，UDID `00008140-000E04E83A7B001C`
- 构建：GitHub Actions `macos-15` + Xcode 26.6，Swift 6（strict concurrency complete）
- 签名：Ad Hoc（`Apple Distribution` + 含 UDID 的 profile），已能成功安装运行
- 代码：Swift 主逻辑 + 一个 Objective-C shim（`Sources/RelayShim/TransportShim.m`）做 `objc_msgSend` 强类型转发。**Swift 侧不能直接用 `NSInvocation`（`NS_SWIFT_UNAVAILABLE`），所以动态调用必须留在 ObjC。**
- 产物：`E:\WLOC\cleanroom\out\adhoc\RelayLink.ipa`（196 KB，可安装）
- 仓库：`Xjoufs/relaylink-cleanroom`（private）

## 已调用的私有 API 面
| 用途 | selector | 返回值 |
|---|---|---|
| 取客户端 | `+[ACCTransportClient sharedClient]` | `id` |
| 建连接 | `-createConnectionWithType:andIdentifier:` | `id` |
| 建端点 | `-createEndpointWithTransportType:andProtocol:andIdentifier:forConnection:` ← **已不存在** | `id` |
| 喂数据 | `-processIncomingData:forEndpointWithUUID:` | 曾是 `void`，**现为 `BOOL`** |
| 销毁端点 | `-destroyEndpointWithUUID:` | `void` |
| 销毁连接 | `-destroyConnectionWithUUID:` | `void` |

## 三次失败的实际报错（按时间顺序）
```
1) classUnavailable("ACCTransportClient")
   → 旧写法用 dlsym 找符号，拿不到。改成 class_getClassList 全量枚举 + 名字模糊匹配。

2) selectorUnavailable("createEndpointWithTransportType:andProtocol:andIdentifier:forConnection:")
   → 类找到了，但这条 selector 在 iOS 27 上不存在。
   → 现改为运行时探测四个候选：
       a. createEndpointWithTransportType:andProtocol:andIdentifier:forConnection:
       b. createEndpointWithTransportType:andProtocol:andIdentifier:connection:
       c. createEndpointWithTransportType:andProtocol:andIdentifier:connectionUUID:
       d. createEndpointWithTransportType:andProtocol:andIdentifier:
     全不在时把该类所有含 "endpoint" 的方法名打进错误信息。

3) contractViolated(selector: "processIncomingData:forEndpointWithUUID:",
                     expected: "v@:@@", actual: "B@:@@")
   → 返回值从 void 变成 BOOL。
```

## 当前代码状态
- 工作树里有一处**未提交**改动：`ContractValidator.verify` 不再比对返回值类型（`zip(...).dropFirst()`），只严格比对参数个数与类型。理由：返回值类型不影响参数传递 ABI，且 shim 里调用后一律 `return YES`、从不读真实返回值。
- 这处改动**没有经过编译**（本机 Docker 引擎起不来），只有语法层面的信心。

## 要你做的事
1. **判断第 3 次失败的正确处理方式**：是「放宽返回值校验」更稳，还是「按运行时的 `method_getTypeEncoding` 分派到 void / BOOL 两个函数指针」更稳？给出理由。
2. **给出更强的探测层**：希望改成——启动时把 `ACCTransportClient` 全类方法列表连同 `method_getTypeEncoding` 一次性 dump 到文件，失败时这份 dump 自动随诊断带回。请直接给出可直接编译的 ObjC 实现（`class_copyMethodList` + `method_getTypeEncoding` + 写 `NSData` 到 `Documents/`）。
3. **预判接下来还会断在哪**：`createEndpoint...` 那条新 selector 的参数表可能与旧版不同（比如第四个参数从 `id` 变成 `NSUUID *`/`NSString *`）。给出「参数个数与类型都在运行时比对后再调用」的通用写法，不要针对单条 selector 硬编码。
4. 对第 1 条里 `id` 返回值：如果新版本返回 `BOOL` 或 `NSError **` 形态，怎么在不崩溃的前提下兼容？给一段防御式代码。

## 硬约束（改代码时不要破坏）
- 不引入第三方依赖；ObjC 侧不新增可变参数 `objc_msgSend` 直调（ARM64 参数全走寄存器，cast 错类型会静默读错）。
- 所有失败的诊断信息必须**可带回**：`note()` 已同时写 `NSLog`、UI、`Documents/diagnostic.txt`（保留最近 20 行）。
- 取回诊断：`pymobiledevice3 apps pull com.xjoufs.azazel /Documents/diagnostic.txt out\diagnostic.txt`
- CI：`gh workflow run apple.yml --ref main`，单次约 3 分钟 macOS；改完必须先本地 `bash -n` / 编译校验再推。

## 可复现的最小验证
```
gh run download <id> -n RelayLink-adhoc-ipa -D out\adhoc
pymobiledevice3 apps install out\adhoc\RelayLink.ipa
# 打开 App → 点「挂载并开始」→ 看屏幕上的失败原因
pymobiledevice3 apps pull com.xjoufs.azazel /Documents/diagnostic.txt out\diagnostic.txt
```
