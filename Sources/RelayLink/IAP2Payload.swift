// iAP2 消息体里的参数编码。
//
// 控制消息（0x1D01 识别、0xFFFB 定位）的负载不是裸字符串，而是一串"参数"：
//   长度(2, 含这 4 字节头) | 编号(2) | 数据
// 文本参数的数据是 UTF-8 再补一个 0 结尾。宿主按编号取字段，发裸字符串会被判为
// 识别信息不合法（回 0x1D03），所以识别体必须严格按下面这套编号拼。

import Foundation

public enum IAP2Payload {

    /// 单个参数：长度字段包含自己这 4 字节头。
    public static func parameter(_ identifier: UInt16, _ data: [UInt8]) -> [UInt8] {
        let total = data.count + 4
        guard total <= Int(UInt16.max) else { return [] }
        return [
            UInt8((total >> 8) & 0xFF), UInt8(total & 0xFF),
            UInt8((identifier >> 8) & 0xFF), UInt8(identifier & 0xFF),
        ] + data
    }

    /// 文本参数：UTF-8 + 结尾 0。
    public static func text(_ identifier: UInt16, _ value: String) -> [UInt8] {
        parameter(identifier, Array(value.utf8) + [0x00])
    }

    /// 0x1D01 识别信息的负载。
    /// 编号含义：0 名称 / 1 型号 / 2 厂商 / 3 序列号 / 4 固件版本 / 5 硬件版本 /
    /// 6 本配件会发的消息 / 7 本配件会收的消息 / 8 供电能力 / 9 取电电流 /
    /// 12 当前语言 / 13 支持语言 / 16 传输组件 / 22 定位组件。
    public static func identification(
        name: String = "RelayLink Lab",
        model: String = "RL-1",
        manufacturer: String = "RelayLink",
        serialNumber: String = "RL-LOCAL-001",
        firmwareVersion: String = "1.0",
        hardwareVersion: String = "1.0"
    ) -> [UInt8] {
        var body: [UInt8] = []
        body += text(0, name)
        body += text(1, model)
        body += text(2, manufacturer)
        body += text(3, serialNumber)
        body += text(4, firmwareVersion)
        body += text(5, hardwareVersion)
        // 会发的：0xFFFB 定位信息；会收的：0xFFFA 开始、0xFFFC 停止。
        body += parameter(6, [0xFF, 0xFB])
        body += parameter(7, [0xFF, 0xFA, 0xFF, 0xFC])
        body += parameter(8, [0x00])          // 不供电
        body += parameter(9, [0x00, 0x00])    // 取电 0 mA
        body += text(12, "en")
        body += text(13, "en")

        // 传输组件：0 编号=0，1 名称，2 子组件列表（空）。
        var transport: [UInt8] = []
        transport += parameter(0, [0x00, 0x00])
        transport += text(1, "Location Transport")
        transport += parameter(2, [])
        body += parameter(16, transport)

        // 定位组件：0 编号=0，1 名称，17 GGA，18 RMC。
        var location: [UInt8] = []
        location += parameter(0, [0x00, 0x00])
        location += text(1, "GPS")
        location += parameter(17, [])
        location += parameter(18, [])
        body += parameter(22, location)
        return body
    }

    /// 反向解析：把消息体拆成参数表。长度字段包含它自己的 4 字节头。
    public static func parse(_ body: [UInt8]) -> [(identifier: UInt16, data: [UInt8])] {
        var result: [(identifier: UInt16, data: [UInt8])] = []
        var offset = 0
        while offset + 4 <= body.count {
            let total = Int(body[offset]) << 8 | Int(body[offset + 1])
            let identifier = UInt16(body[offset + 2]) << 8 | UInt16(body[offset + 3])
            guard total >= 4, offset + total <= body.count else { return result }
            result.append((identifier, Array(body[(offset + 4)..<(offset + total)])))
            offset += total
        }
        return result
    }

    /// 取编号 0 的第一个参数（挑战、证书、签名都装在这里）。
    public static func firstParameter(_ body: [UInt8], identifier: UInt16 = 0) -> [UInt8]? {
        parse(body).first { $0.identifier == identifier }?.data
    }

    /// 0xFFFB 定位信息的负载：每条语句一个编号 0 的文本参数。
    public static func location(sentences: [String]) -> [UInt8] {
        var body: [UInt8] = []
        for sentence in sentences {
            body += text(0, sentence)
        }
        return body
    }
}
