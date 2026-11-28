# 清洁室来源记录

这份文件是将来唯一能证明"独立创作"的东西。**每写一个文件就补一行**，不要事后补写。
时间一律用本地时间 + 时区。

## 1. 人员与隔离

| 角色 | 姓名/代号 | 隔离方式 | 起止 |
|---|---|---|---|
| 规格作者 | [SPEC_AUTHOR] | 未接触既有实现源码 | [YYYY-MM-DD] |
| 实现作者 | [IMPL_AUTHOR] | 仅读 SPEC.md + captures/ | [YYYY-MM-DD] |
| 复核者 | [REVIEWER] | 只读本目录 + 相似度报告 | [YYYY-MM-DD] |

隔离的物理措施（勾选实际采用的）：

- [ ] 实现作者的机器上不存在既有实现的克隆
- [ ] 代码评审在只读分支进行，评审者不看既有实现
- [ ] 抓包文件统一放在 `captures/`，来源合法（自有设备 / 本人账号）
- [ ] 搜索引擎快照、论坛贴、博客等二手描述一律不作为来源（只认 SPEC 与抓包）

## 2. 来源清单

| 编号 | 来源 | 类型 | 取得日期 | 存放 |
|---|---|---|---|---|
| S1 | iAP2 链路层描述（控制位/帧结构/CRC） | P | [DATE] | 引用不外存 |
| S2 | NMEA-0183 语句定义 | P | [DATE] | 引用不外存 |
| S3 | PKCS#7 / PKCS#8 / SEC1 编码规则 | P | [DATE] | 引用不外存 |
| S4 | CoreAccessories 调用形态抓取 | P | [DATE] | `captures/api-shape.md` |
| S5 | 自有链路抓包 | C | [DATE] | `captures/session-*.bin` |

## 3. 逐文件签署

| 文件 | 作者 | 设计可独立推出的依据 | 日期 |
|---|---|---|---|
| `Sources/RelayLink/LinkProfile.swift` | [IMPL_AUTHOR] | SPEC §2.1 + S5 | [DATE] |
| `Sources/RelayLink/Frame.swift` | [IMPL_AUTHOR] | SPEC §2.1（CRC、控制位）+ S1 | [DATE] |
| `Sources/RelayLink/Channel.swift` | [IMPL_AUTHOR] | SPEC §2.2（流控自主设计）| [DATE] |
| `Sources/RelayLink/Session.swift` | [IMPL_AUTHOR] | SPEC §2.1（消息号）+ §2.2（状态机）| [DATE] |
| `Sources/RelayLink/Sentences.swift` | [IMPL_AUTHOR] | S2 | [DATE] |
| `Sources/RelayLink/DER.swift` | [IMPL_AUTHOR] | S3 | [DATE] |
| `Sources/RelayLink/Identity.swift` | [IMPL_AUTHOR] | S3 + SPEC §2.1（32B→64B）| [DATE] |
| `Sources/RelayLink/Director.swift` | [IMPL_AUTHOR] | S2 + S5 | [DATE] |
| `Sources/RelayLink/AccessoryBridge.swift` | [IMPL_AUTHOR] | S4 | [DATE] |
| `Sources/RelayShim/TransportShim.h` | [IMPL_AUTHOR] | S4 + Apple 公开的 objc_msgSend 文档 | [DATE] |
| `Sources/RelayShim/TransportShim.m` | [IMPL_AUTHOR] | S4 + Apple 公开的 objc_msgSend 文档 | [DATE] |
| `Sources/RelayShim/RelayShim.h` | [IMPL_AUTHOR] | 伞头文件，无设计内容 | [DATE] |

## 4. 首版声明（必须保留，不得删除）

首版由**已阅读过既有实现**的分析者在 [DATE] 起草，定位为 **spec-first 重构稿**，不满足清洁室成品的隔离要求。
对外发布、上架或商业化**之前**执行下列之一；内部技术验证阶段不做要求（本目录当前即处于该阶段），
执行后在本节下方追加记录：

- **A. 重写**：由未接触既有实现的人仅凭 `SPEC.md` 重写 `Sources/RelayLink/`，逐文件替换；
- **B. 复核**：由未接触既有实现的人逐文件出具"该文件的设计可由 SPEC 独立推出"的意见书。

未完成 A 或 B 之前，本目录只能作为内部技术验证使用。

## 5. 相似度记录

| 运行日期 | 工具 | 对端 | 每文件最大 Jaccard | 最长公共序列 | 结论 |
|---|---|---|---|---|---|
| 2026-11-28 | `Tools/similarity.py`（shingle=5，阈值 0.12） | `E:\WLOC\_ref\Reloc`（26 个源文件） | 0.0149（`Director.swift` ↔ `CredentialStore.swift`） | 14 token（通用语法片段） | 通过 |
| 2026-11-28 | 同上（新增 `Sources/RelayShim/` 之后） | 同上 | 0.0213（`TransportShim.h` ↔ `RLStreamSocket.h`，ObjC 头文件样板） | 8 token | 通过 |

补充数据：整体词汇表 Jaccard 0.2372；9 个本端文件中 3 个与对端任何文件的 5-gram 交集为空。
复现命令：`python Tools/similarity.py <对端目录>`。
