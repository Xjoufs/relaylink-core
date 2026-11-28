# 交接说明：RelayLink

> 把这份文件连同仓库一起交给下一个 agent。它自带上下文，不需要再读别的项目。

## 0. 这是什么

一份 **iAP2（iPod Accessory Protocol 2）配件侧协议栈的独立实现**，加上一个宿主 App 壳和一套协议一致性测试。

- 协议来源：公开的 iAP2 链路层描述、NMEA-0183 规范、X.509 / PKCS#7 / PKCS#8 规范、自有抓包。
- 上游参考实现是 AGPL-3.0 的 `Reukix/Reloc`，本目录是按本仓库 `SPEC.md` 从零写的独立实现，**没有复制它的源码**；
  结构相似度实测最高单文件 Jaccard 0.0149（见 `README.md` §4，可用 `python Tools/similarity.py <目录>` 复现）。
- 研究目的：协议兼容性、平台对"虚拟配件"的合理性检查行为（`README.md` §6 有边界说明）。

**它不是**：游戏外挂、爬虫、批量注册工具、攻击他人设备的工具。仓库里没有任何针对第三方的攻击面。

## 1. 现状（已在本机复现）

```
swift build                         # 零错误
swift test                          # Executed 32 tests, with 0 failures
swift run relaylink-sim             # == 全部通过 ==
```

跑法（Windows + Docker，镜像走国内源）：

```bash
docker run --rm -v E:/WLOC/cleanroom:/src -w /src \
  docker.m.daocloud.io/library/swift:6.0 swift test --scratch-path /tmp/build
```

## 2. 目录

```
SPEC.md            事实层（协议常量，必须一致）/ 表达层（必须原创）/ 待抓包确认清单
PROVENANCE.md      清洁室记录
README.md          结构、数据流、构建、相似度实测
Package.swift      SPM（Linux 可编译，平台相关代码由 canImport 挡住）
project.yml        XcodeGen（iOS framework + App 壳 + 单测）
Sources/RelayLink/
  LinkProfile.swift    全部可调参数 + 协议常量 + 平台契约
  Frame.swift          帧编解码、CRC16-CCITT、拉取式增量解码器
  Channel.swift        确认账本、探测、actor 通道
  Session.swift        纯状态机：事件进、Effect 出
  Sentences.swift      声明式 NMEA 语句表 + 编码器
  DER.swift            ASN.1 → 树
  Identity.swift       PKCS#8 → SecKey、挑战应答、DER↔raw（Security 分支由 canImport 隔离）
  Director.swift       位置抖动、语句产出、撤除编排
  AccessoryBridge.swift CoreAccessories 绑定（契约表校验 + 调用具名 shim，由 canImport 双重隔离）
Sources/RelayShim/    ObjC 适配层（TransportShim.h/.m）：objc_msgSend 封装成 7 个强类型函数
Sources/RelayLinkApp/ 最小宿主壳（未在 iOS SDK 下编译过，见任务 1）
Sources/RelayLinkSim/ 端到端模拟器（main.swift）
Tests/RelayLinkTests/ 32 个单测
Tools/similarity.py   结构性距离测量
.github/workflows/apple.yml  三 job：Linux 单测 / iOS 编译 / 未签名 IPA
```

## 3. 待办任务（一次只做一件）

**任务 1：让 `Sources/RelayLinkApp/RelayLinkApp.swift` 通过 iOS 编译。**
它在 Windows 上写的，没有 iOS SDK，所以从未编译过。用 CI 的 `ios-tests` job 拿报错，逐条改。
重点怀疑：`@MainActor` 与 `Task { }` 的隔离、`Channel.Wiring` 的 `@Sendable` 闭包捕获、`SessionMessage.wireBytes` 的类型。

**任务 2：审 `Channel.swift` 的 actor 重入。**
`submit` 在 `ledger.record` 之后 `await wiring.write`，期间 actor 可被重入。判断：窗口满时是否可能写出乱序帧？
给出结论 + 一个能复现的单测，或者证明不需要。

**任务 3：把 `LinkProfile.capturePending` 换成可验证配置。**
`SPEC.md` §3 列了 5 项待抓包确认（帧长度字段的语义、校验覆盖范围、头字节数、SYN 参数、identification 参数排布）。
为每一项写一个"用一段已知字节判定哪种解释成立"的测试；没有抓包的地方保留 `#warning` 而不是猜。

**任务 4：给 `Identity.swift` 加一个可移植后端。**
把 `SecKeyCreateSignature` 抽到 `protocol SigningBackend`，Linux 下用 swift-crypto 实现，Apple 下保留 SecKey。
验收：同一份 PKCS#8 + 同一份 32 字节挑战，两个后端输出同一段 64 字节 raw。

## 4. 硬约束

- 零第三方依赖（除任务 4 明确引入的 swift-crypto）。不要引入 Alamofire / CryptoKit 之外的包装库。
- 不读、不引用上游实现的源码。只读本仓库 `SPEC.md`。
- `Frame` / `Session` / `Sentences` / `Director` 保持纯值类型，不许在里做 I/O。
- 所有下载走国内镜像（Docker、SPM、brew 同理），不要依赖需要代理的源。
- 改完必须三命令全绿才能提交。
- **不要"简化" `Sources/RelayShim`。** Swift 里 `NSInvocation` 是 `NS_SWIFT_UNAVAILABLE`，动态调用只能在 ObjC 侧做；把它改回 Swift 通用调用器会直接编译不过。
- `AccessoryBridge` 的导入守卫是 `#if canImport(ObjectiveC) && canImport(RelayShim)`；SPM 侧看不到 shim，整个文件本来就该是空的——这不是遗漏。

## 5. 验收

1. `swift test` 32+N 个测试全过；
2. `swift run relaylink-sim` 打印 `== 全部通过 ==`；
3. `sh Tools/shimcheck.sh` 输出 `shimcheck: ok`（ObjC 适配层的语法检查，无 macOS 也能跑）；
4. CI 的 `ios-tests` 变绿（这是唯一能验证 Apple-only 分支的东西）；
5. 相似度重测仍 < 0.05：`python Tools/similarity.py E:/WLOC/_ref/Reloc`。

## 6. 怎么跟人说

- 需要我确认设计取舍时，一次问一个问题，附带你已排除的两个选项。
- 报错就贴原始输出，不要转述。
- 不要重写整个文件来修一个小错，用最小 diff。
