# iOS 上的虚拟配件通道：实测结论（截至 2026-12-03 21:00）

本文只记录**实测得到的事实**与**已被证伪的假设**。每条结论后面标了证据来源（trace 行 / syslog 行 / 方法表），后续任何人接手都可以复现。

---

## 1. 已经打通的部分（可复现，不再需要猜）

| 环节 | 结果 | 证据 |
|---|---|---|
| 建连接 | 成功，返回值是**框架自己分配的 UUID**，不是我们传入的 identifier | `freshConn=D3B976C7 ident=8F25CE64 sameAsOld=false` |
| 建端点 | 成功，`createEndpoint` 返回对象 | `-> created=obj endpoints=1` |
| 端点主键 | **复合键 `<连接UUID>_<端点UUID>`** | `endpointKey=D3B976C7-…_FB878F2B-…` |
| 反查 | 复合键能反查到连接 UUID 与端点 identifier | `map endpoint->conn=D3B976C7 ident=52A02251` |
| 写配件信息 | 端点级 `setAccessoryInfo` / `setProperties` / `setProperty` 全部返回 true | `setAccessoryInfo(dict) -> true` 起 4 行 |
| 回调注册 | 装上了，是堆 block | `handlers={ "…_…" = "<__NSMallocBlock__…>" }` |
| 配件→宿主 | `processIncomingData:forEndpointWithUUID:` 传复合键被接受 | `deliver 6B accepted=true` |
| 宿主→配件 | dataOutHandler 真的会被调用 | `inbound 6B: FF 55 02 00 EE 11` |
| 链路同步 | 收到宿主 `EE 11`，立刻回 `EE 10` | `回链路同步 EE 10` |
| 服务端登记 | `accessoryd` 建了 `ACCEndpoint2_t`、`transportType [Generic]`、`protocol [iAP2]` | syslog `Created endpoint <ACCEndpoint2_t: …>` / `Found iAP endpoint, mapping accessory info to first iAP endpoint` |

## 2. 三个曾经卡住很久、现在已定性的坑

1. **连接会变陈旧**。用挂载时创建的那条连接去建端点，`createEndpoint` 恒返回 nil；改成"现场新建一条连接、立刻在上面建端点"，每次都成功。`ci.ps1` 不 push 也误导过一阵（改动没进产物）。
2. **主键是复合键**。裸端点 UUID、我们自编的 identifier 都不行；必须是 `<连接UUID>_<端点UUID>`，而它只能从 `endpointUUIDsForConnectionWithUUID:` 或 `createEndpoint` 的返回值里拿。
3. **返回值语义不可当判据**。同一条调用，客户端读到的 `result: 0`，服务端同时记 `didn't find endpointUUID`——这个 0 不携带成败信息。此前"写入口恒 false"的结论全部作废，真正的判据只有"端点是否存在"。

## 3. 当前卡点

链路同步（`EE 11` → `EE 10`）已经完成，但**宿主不再发下一帧**：按标准流程下一帧应当是 `0x1D00 StartIdentification`，我们收到后回 `0x1D01`。现在它没有出现。

同时读回 `endpoint accessory=` 时：

```
AccessoryDeviceUID   = "<null>"
AccessoryPlatformID  = "<null>"
DeviceCompatibility  = "<null>"
```

而我们写过 `setProperty(Name/Model/Manufacturer/SerialNumber)`，这些值出现在 `endpoint props=` 里——说明**配件信息写错了层**：方法表里有 `accessoryInfoForConnectionWithUUID:`、`addToDictionaryProperty:values:forConnectionWithUUID:`，正本在**连接级**，端点级只是另一个容器。

## 4. 已证伪的假设（不要重复踩）

- 「15 km 距离限制导致挂载失败」——不是。15 km 是挂载成功之后宿主发现坐标离真实位置太远、下发 `0xFFFC` 退订的行为。
- 「服务端不认这个虚拟连接」——错。`accessoryd` 完整建了连接与 iAP2 端点。
- 「回调没装上」——装上过；真正的问题是端点根本不存在时键查不到。
- 「把 Swift 闭包装进字典传过去」——会让进程被代码签名校验打死（`EXC_BAD_ACCESS` / `SIGKILL` / `termination namespace CODESIGNING, indicator "Invalid Page"`），不要再用。

## 5. 下一步（按证据排序）

1. 连接级写入配件信息（`setAccessoryInfo:forConnectionWithUUID:`），补 `AccessoryDeviceUID` / `AccessoryPlatformID` / `DeviceCompatibility`，再看宿主是否发 `0x1D00`。
2. 若仍不发：抓 `accessoryd` 在挂载后 20 秒的完整日志，确认它是否在等某个属性/事件，而不是在等我们发帧。
3. 收到 `0x1D00` 后依次接 `0x1D01`（识别信息）、`0xAA00`→`0xAA01`（证书）、`0xAA02`→`0xAA03`（签名），签名请求转发给板子上的安全芯片完成，私钥不进 App。

## 6. 复现命令

```
# 构建（macOS 作业 + 签名 IPA）
gh workflow run apple.yml --ref main --repo Xjoufs/relaylink-cleanroom
gh run download <run-id> -n RelayLink-adhoc-ipa -D out\dl-ipa

# 安装与拉起（锁屏时拉不起来，属系统行为）
pymobiledevice3 apps install out\dl-ipa\RelayLink.ipa
pymobiledevice3 developer dvt launch com.xjoufs.azazel

# 取诊断（trace 里关键行：endpointKey / map endpoint->conn / deliver / inbound）
pymobiledevice3 apps pull com.xjoufs.azazel /Documents/trace.txt out\trace.txt

# 服务端日志
pymobiledevice3 syslog live -pn accessoryd > out\syslog.txt
```
