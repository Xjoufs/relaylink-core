# RelayLink

一份 **spec-first 的 clean-room 重写稿**：按 iAP2 / NMEA-0183 / X.509 的公开描述与自有抓包，
从零构造"虚拟配件 → 宿主订阅定位"这条链路。不读、也不复制任何既有实现的代码。

它不是某个项目的分支，模块名、分层、并发模型、数据结构、命名体系全部独立选定。
**协议常量必须相同**（`0xFFFB` 就是定位信息、GGA 就是这个字段顺序），这是互操作的代价，不是相似性。

---

## 1. 目录

```
cleanroom/
├── SPEC.md                     规格：事实层 / 表达层分界，待抓包确认清单
├── PROVENANCE.md               清洁室来源记录（人员隔离、逐文件签署、相似度）
├── project.yml                 XcodeGen 工程定义（iOS 17）
├── Sources/RelayLink/
│   ├── LinkProfile.swift       全部可调参数 + 协议常量 + 平台契约
│   ├── Frame.swift             帧编解码、CRC16-CCITT、拉取式增量解码器
│   ├── Channel.swift           确认账本、探测、actor 通道
│   ├── Session.swift           纯状态机：事件进、Effect 出
│   ├── Sentences.swift         声明式 NMEA 语句表 + 编码器
│   ├── DER.swift               ASN.1 → 树，形状识别（证书/私钥）
│   ├── Identity.swift          PKCS#8 → SecKey，挑战应答，DER↔raw 签名
│   ├── Director.swift          位置/抖动/语句产出、撤除编排
│   └── AccessoryBridge.swift   CoreAccessories 绑定（契约表校验 + 调用具名 shim）
├── Sources/RelayShim/          ObjC 适配层：objc_msgSend 封装成 7 个强类型函数
├── Tests/RelayLinkTests/       帧、状态机、账本、语句、签名编码、DER
└── Tools/similarity.py         对任意既有实现做结构性距离测量
```

## 2. 数据流

```
宿主字节 ──► FrameDecoder ──► Frame ──► Session.handle ──► [Effect]
                (纯)                        (纯)              │
                                                             ▼
        CoreAccessories ◄── Channel.submit ◄──── Director.payload（语句组）
             ▲                                        ▲
             └────────── DetectionProbe                 └── JitterSource（确定性）
```

三个"纯"是这张图的关键：解码、决策、内容生成都不碰 I/O，所以能逐帧断言，
而副作用全部收敛到 `Channel` 与 `VirtualAccessory` 两个边界上。

## 3. 构建

Xcode 路径（产出 iOS framework）：

```bash
brew install xcodegen
xcodegen generate
xcodebuild -scheme RelayLink -destination 'platform=iOS Simulator,name=iPhone 15' test
```

没有 Mac 也能编译并端到端跑一遍——`Package.swift` 走 SPM，平台相关代码（`Security`、`CoreAccessories`）
由 `canImport` 条件挡住：

```bash
docker run --rm -v /path/to/cleanroom:/src -w /src docker.m.daocloud.io/library/swift:6.0 swift build
docker run --rm -v /path/to/cleanroom:/src -w /src docker.m.daocloud.io/library/swift:6.0 swift test
docker run --rm -v /path/to/cleanroom:/src -w /src docker.m.daocloud.io/library/swift:6.0 swift run relaylink-sim
```

`swift run relaylink-sim` 是 `Sources/RelayLinkSim/main.swift`：宿主与配件两端各写一个最小实体，
中间全是库里的真代码（帧编解码、CRC、状态机、语句生成），按真实字节跑完
识别 → 鉴权 → 订阅 → 三个定位帧 → 撤除阶梯 → 帧往返 → NMEA 校验和 → 签名编码 → actor 通道 → 探测握手。
没有 MFi 凭据，所以挑战应答那一步用固定 64 字节假签名，只验形状不验签名。

ObjC 适配层（`Sources/RelayShim/`）不参与 SPM 构建，但可以单独做语法检查——
用 `Tools/shim-stubs/` 里的桩头文件，证明 typedef、函数指针 cast、nullability 区段站得住：

```bash
sh Tools/shimcheck.sh            # 有 docker 就进容器跑
docker run --rm --entrypoint sh -v "$PWD":/src -w /src \
  docker.m.daocloud.io/library/swift:6.0 Tools/shimcheck.sh   # 已经在容器里
```

这不等于编过 iOS：链接、真实 selector、ARM64 ABI 只有 macOS runner 能验。

初始化时需要一个 MFi 身份：`IdentityVault(certificateChainP7B:privateKeyPKCS8:)`。
凭据不进仓库（`.gitignore` 里已挡），也不在本文档里。

## 4. 结构性距离（实测）

```
python Tools/similarity.py <既有实现目录>
```

归一化方式：去注释、去字符串字面量、拆驼峰、转小写，然后取 5-gram 求 Jaccard。

| 本端文件 | 最相似的对端文件 | Jaccard | 最长公共 token 序列 |
|---|---|---|---|
| AccessoryBridge.swift | RLVirtualAccessoryTransport.m | 0.0020 | 6 |
| Channel.swift | — | 0.0000 | 0 |
| DER.swift | — | 0.0000 | 0 |
| Director.swift | CredentialStore.swift | 0.0149 | 14 |
| Frame.swift | IAP2Link.swift | 0.0013 | 5 |
| Identity.swift | RLMFiSigner.m | 0.0115 | 10 |
| LinkProfile.swift | RLVirtualAccessoryTransport.m | 0.0011 | 6 |
| Sentences.swift | NMEAGenerator.swift | 0.0047 | 9 |
| Session.swift | — | 0.0000 | 0 |

- 最高单文件 Jaccard **0.0149**
- 整体词汇表 Jaccard 0.2372（两边都在写 Swift/ObjC，属性、`init`、`guard let` 这类语法词必然共享）
- 最长公共序列 14 token，出现在 `Director.swift` 与一份**与定位无关**的凭据存储文件之间，属通用语法片段

## 5. 还没做完的部分

1. **抓包校验**：`LinkProfile.capturePending` 里的每一项都要用 `captures/` 核对，通过后换成 `.verified(...)`。
2. **清洁室复核**：见 `PROVENANCE.md` §4，对外发布 / 上架 / 商业化之前执行；内部技术验证阶段不做要求。
3. **真实链路**：`VirtualAccessory` 目前只实现了连接/端点/投递三条路径，读回调（宿主→我们的字节）需要在集成时接上。
4. **后台保活**：本稿只做到"协议层正确 + 可测"，保活策略属于产品决策，未纳入。

## 6. 边界

- 这套代码只是"协议实现"。**能不能真的跑起来，取决于有没有 MFi 凭据**——凭据不在任何开源许可的覆盖范围内。
- 用它做位置注入，等于向系统声明自己是一个可信外设。这个声明本身是否被接受，取决于平台侧的合理性检查
  （抓包里已经能看到：距离异常时会退订），不是本代码能控制的。
- `SPEC.md` §2.1 列的是事实，随便用；§2.2 列的是表达，必须自己长出来。

## 7. 没有 Mac 怎么办

macOS 不是一整块必需品，拆成四件事，只有一件真的绕不过去：

| 要做的事 | 没有 Mac 的路子 | 能到什么程度 |
|---|---|---|
| 编译、跑单测、跑端到端 | Docker `swift:6.0`（Linux） | 已完成，35 个单测 + 模拟器全绿 |
| 编译 `Security` / `CoreAccessories` 分支 | GitHub Actions 的 `macos-15` runner 当编译器 | 已实测：iOS 侧零编译错误 + 35 个单测在模拟器上通过；真机行为仍测不到 |
| 安装到 iPhone | CI 出未签名 IPA → Windows 上用 Sideloadly / AltStore 重签 | 可以装，免费证书 7 天有效 |
| MFi 凭据、`CoreAccessories` 真实行为 | 绕不过 | 需要真机 + Apple MFi 会员资质 |

流水线在 `.github/workflows/apple.yml`，三个 job 各管一件：`linux-spm`、`ios-tests`、`unsigned-ipa`。
artifact 下载慢就把链接套一层 `ghproxy` 类的国内加速前缀。

### 实测记录（2026-11-28，run #46111257612）

| 项 | 结果 |
|---|---|
| `linux-spm` | ✅ 67s，`swift test` 35 passed，`relaylink-sim` == 全部通过 ==，`shimcheck: ok` |
| `ios-tests` | ✅ 模拟器上 35 tests / 0 failures，`** TEST SUCCEEDED **` |
| `unsigned-ipa` | ✅ 21s，产出 `RelayLink-unsigned.ipa` 137 KB |
| IPA 结构 | `Payload/RelayLinkApp.app` + 内嵌 `Frameworks/RelayLink.framework`，5 个文件 |
| 架构 | 主二进制与 framework 均 `0xfeedfacf` / `cputype 0x100000c` = arm64 |
| 部署目标 | `MinimumOSVersion 17.0`，`DTSDKName iphoneos18.5` |
| 签名 | 无 `_CodeSignature`、无 `embedded.mobileprovision` —— 干净未签名，装机前必须重签 |

runner 标签的坑：`macos-13` / `macos-14` 镜像已退役，写了也只会排队到超时后被取消（`cancelled`，`runner=` 为空）。
`macos-15` 是当前可用标签。别把"排不到机器"误读成"代码编不过"——判据是 `runner_name` 是否为空。

两个坑：

- 免费 Apple ID 重签出来的 App 带 `get-task-allow`，进程身份与正式签名不同。真机验证 `isProducedByAccessory`
  这类判断时，先把这层差异记在账上。
- 当前坐标是写死的（`InjectionModel.target`），真机接入时应该换成 `CLLocationManager` 拿到的东西，
  否则注入点和你的实际位置差了半个地球，平台的合理性检查会直接把订阅掐掉。


### Ad Hoc 签名流水线（`signed-ipa`）

普通 push 不跑它，只在 Actions 页面手动触发 `apple.yml` 时执行，走 `ios-signing` environment 取四样东西：

| 名字 | 类型 | 内容 |
|---|---|---|
| `IOS_BUNDLE_ID` | variable | 登记进 App ID 的 bundle id（默认建议 `com.xjoufs.relaylink`） |
| `APPLE_TEAM_ID` | variable | 开发者 Team ID（10 位） |
| `IOS_DISTRIBUTION_P12_BASE64` | secret | 分发证书 `.p12` 的 base64 |
| `IOS_DISTRIBUTION_P12_PASSWORD` | secret | 上面那个 `.p12` 的密码 |
| `IOS_ADHOC_PROFILE_BASE64` | secret | Ad Hoc `.mobileprovision` 的 base64 |
| `IOS_DEVICE_UDID` | secret | 目标手机的 UDID（去掉短横线也可以，脚本按 20–40 位十六进制校验） |

`scripts/sign-ios.sh` 在建临时 keychain、装描述文件、归档、导出前后各做一次校验：Team 是否一致、
App ID 是否精确匹配（不接受通配符）、手机是否在 `ProvisionedDevices` 里、`get-task-allow` 必须是 false、
导出后 `codesign --verify --deep --strict` 与内嵌描述文件必须与输入逐字节相同。任一不满足直接失败，不会产出半成品。

装机：

```powershell
pymobiledevice3 install out\RelayLink.ipa
```

### 板子池（`sign-relay.py`）

一块芯片 ~2.2 次/秒 就是容量天花板，想扩容只能加板子。中继因此改成池：

- 每块板接入时先拉一次证书，算指纹；**池内证书必须一致**，不一致的板子直接踢掉
  （手机会拿 A 的证书去验 B 的签名，混装必挂；真要多证书得在 App 侧做设备亲和）。
- 请求按「当前最闲」分配，每块板一把锁，同一时刻只允许一笔在飞。
- 全部忙 → 立刻回 `0xFE busy`；全部掉线 → `0xFF no board`。
- 某块板在转发中死掉 → 出池，同一条请求换下一块重来（取证书与签名都可重放）。

台架自测（两个假板子共用一张证书）：

```powershell
python Tools\sign-relay.py --mock-boards 2 --board-port 9001
python Tools\sign-relay.py --board-host 127.0.0.1:9001,127.0.0.1:9002 --app-port 9453
python Tools\sign-test.py --host 127.0.0.1 --port 9453 --loop 4
```

实测：两块板交替服务、`验签 通过`、`通过 4/4`；接入第三块异证书板 → 日志 `证书指纹 ... 与池基准 ... 不一致，拒收`；
把两块板全停掉 → 客户端拿到 `status=255`（no board）而不是挂住。
