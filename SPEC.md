# RelayLink — 规格先行（Specification First）

本目录是一份 **clean-room 重写**。它不是、也不得成为任何现有实现的衍生作品。
所有设计决策必须能从下列两类来源独立推出：

- **P** = 公开资料：iAP2 / NMEA-0183 / X.509 / PKCS#7 / PKCS#8 的公开描述，Apple 公开文档，CoreAccessories 的可观测调用形态。
- **C** = 自有抓包：从真实配件与宿主的链路上采集的字节流（存放于 `captures/`，不入库）。

**任何一条设计如果只能说"因为原来那样写"，就必须删掉重做。**

---

## 1. 清洁室纪律

| 角色 | 允许接触 | 禁止接触 |
|---|---|---|
| 规格作者 | 公开资料、自有抓包 | 任何既有实现源码 |
| 实现作者 | 本 SPEC、`captures/`、平台 SDK 头文件 | 任何既有实现源码 |
| 复核者 | 全部产物 + 相似度报告 | — |

实际约束（本仓库当前状态，必须如实记录在 `PROVENANCE.md`）：

> 本次首版由**读过既有实现**的分析者起草。因此本版本定位是 **spec-first 的重构稿，不是可用于对抗的清洁室成品**。
> 在对外发布前必须补做一步：由未接触既有实现的人，仅凭本 SPEC 重写 `Sources/RelayLink/` 并替换现有文件，
> 或至少逐文件签署"本文件的设计可由 SPEC 独立推出"的复核意见。相似度测量（`Tools/similarity.py`）
> 是这一复核的量化输入，不是免责证明。

---

## 2. 事实层与表达层

版权保护表达，不保护思想、事实与互操作必需的接口。据此把全部知识切成两层。

### 2.1 事实层（可自由使用，与任何实现相同）

| 项 | 值 | 来源 |
|---|---|---|
| 链路帧起始字节 | `0xFF` | P |
| 链路控制位 | `SYN 0x80` / `ACK 0x40` / `EAK 0x20` / `RST 0x10` / `SLP 0x08` | P |
| 校验 | CRC16-CCITT，覆盖 control..payload | P |
| 帧上限 | 4096 字节载荷 | C（SYN 协商值，需抓包确认）|
| 探测序列 | `FF 55 02 00 EE 10` 回显 | C |
| 鉴权握手 | `0x1D00` StartIdentification → `0x1D01` IdentificationInformation → `0x1D02` Accepted / `0x1D03` Rejected | P |
| 认证交换 | `0xAA00` 证书请求 → `0xAA01`；`0xAA02` challenge → `0xAA03`；`0xAA04` 失败 / `0xAA05` 成功 | P |
| 定位服务 | `0xFFFA` StartLocation / `0xFFFB` LocationInformation / `0xFFFC` StopLocation | P |
| 认证原语 | 挑战为 32 字节（SHA-256 预哈希），签名输出 64 字节 raw `R‖S` | P |
| 语句格式 | NMEA-0183 `$GPGGA` / `$GPRMC`，`*` 后两位十六进制 XOR 校验 | P |
| 虚拟传输调用形态 | 连接类型 0、传输类型 5、协议 4（iAP2）| P（CoreAccessories 可观测行为）|

**这一层的每个字节都应该是相同的**——相同不构成相似，它是互操作的代价。

### 2.2 表达层（必须原创，且必须与既有实现不同）

- 模块如何切分、职责边界画在哪里；
- 并发模型（本项目：`actor` + `AsyncStream` + 纯值状态机；不使用回调委托链）；
- 重传与确认的数据结构（本项目：`AckLedger` 值类型 + 单调时基；不引入"跨超时保留半帧"的概念）；
- 错误如何冒泡（本项目：`Effect` 由状态机返回，I/O 在边界层执行）；
- 命名、注释、文件组织、参数表的组织方式（本项目：声明式 `SentenceSpec` 表驱动）。

---

## 3. 待抓包确认清单（V）

以下数值目前按"合理默认"落地，标在 `LinkProfile.capturePending`。**上线前必须逐项用 `captures/` 校验，通过后改成 `.verified(...)`。**

1. 帧长度字段是否包含 2 字节校验和（`layout.lengthCountsChecksum`）。
2. 校验多项式与初值（`CRC16.ccitt` 目前为 `0x1021` / `0xFFFF`）。
3. SYN 协商三元组（版本、接收窗口、最大载荷）。
4. 重传间隔与累积确认间隔。
5. 探测序列的重试次数与超时。

---

## 4. 与原实现的架构差异声明

本表是**主动声明差异**，用于说明"为什么结构不同"，不是相似度剪裁手段。每行的理由都来自表达层的自由选择。

| 维度 | 本项目 | 差异理由 |
|---|---|---|
| 分层 | `Frame`(编解码) / `Channel`(传输+确认) / `Session`(状态机) / `Director`(内容编排) / `Bridge`(平台符号) | 按"纯函数 / 有状态 I/O / 决策 / 内容 / 平台"切，每个模块可单独测试 |
| 流控 | `AckLedger` 值类型，`sweep(now:)` 纯函数返回待重传集合 | 时基单调、可注入，测试无需睡线程 |
| 拆帧 | `FrameDecoder` 结构体 + 内部缓冲，`next()` 拉取 | 缓冲天然跨调用存活，不需要"保留半帧"的特殊路径 |
| 状态机 | `Session` 是 `Sendable` 值类型，`handle(_:) -> [Effect]` | 决策与副作用分离，状态迁移可穷举测试 |
| 退出编排 | `DismantleStage` 阶梯枚举驱动 | 阶段是数据，不是硬编码顺序 |
| NMEA | `SentenceSpec` 声明式表 + 统一 `SentenceBuilder` | 新增语句只加数据 |
| ASN.1 | 先解析成 `DERNode` 树，再由适配器取值 | 解析与语义分离 |
| 平台绑定 | `SymbolContract` 表在加载时一次性校验并缓存 IMP | 校验集中，调用点零开销 |

---

## 5. 验收标准

1. `Tools/similarity.py` 对既有实现的归一化 5-gram Jaccard **每文件 < 0.12**，且最长公共标识符序列 < 8 token。
2. 状态机全迁移有测试覆盖（`Tests/RelayLinkTests/SessionTests.swift`）。
3. `LinkProfile` 的每一项都能指向 SPEC §2.1 的一行或 §3 的一条待验证项。
4. `IdentityVault` 在私钥与证书公钥不匹配时抛错，不静默降级。
