import Foundation

// MARK: - NMEA-0183
//
// 表达层选择：语句用声明式字段表描述，编码器只有一份。
// 新增语句 = 加一条数据，不改编码逻辑。

public struct SentenceField: Sendable, Equatable {
    public let name: String
    /// 缺值时的占位，NMEA 用空字段表示"无数据"。
    public let blank: String
    public init(_ name: String, blank: String = "") {
        self.name = name
        self.blank = blank
    }
}

public struct SentenceSpec: Sendable, Equatable {
    public let talker: String     // "GP"
    public let kind: String       // "GGA"
    public let fields: [SentenceField]

    public var identifier: String { "$" + talker + kind }

    public init(talker: String, kind: String, fields: [SentenceField]) {
        self.talker = talker
        self.kind = kind
        self.fields = fields
    }
}

public enum SentenceCatalog {

    /// 定位质量与星空视图。字段顺序符合 NMEA-0183 的 GGA 定义。
    public static let gga = SentenceSpec(talker: "GP", kind: "GGA", fields: [
        SentenceField("utcTime"),          // hhmmss.ss
        SentenceField("latitude"),         // ddmm.mmmm
        SentenceField("latitudeHemisphere"),
        SentenceField("longitude"),        // dddmm.mmmm
        SentenceField("longitudeHemisphere"),
        SentenceField("fixQuality"),       // 0 = 无效, 1 = GPS, 2 = 差分
        SentenceField("satellites"),
        SentenceField("horizontalDilution"),
        SentenceField("altitude"),
        SentenceField("altitudeUnit", blank: "M"),
        SentenceField("geoidSeparation"),
        SentenceField("geoidUnit", blank: "M"),
        SentenceField("correctionAge"),
        SentenceField("stationIdentifier")
    ])

    public static let rmc = SentenceSpec(talker: "GP", kind: "RMC", fields: [
        SentenceField("utcTime"),
        SentenceField("status"),           // A = 有效, V = 无效
        SentenceField("latitude"),
        SentenceField("latitudeHemisphere"),
        SentenceField("longitude"),
        SentenceField("longitudeHemisphere"),
        SentenceField("speedKnots"),
        SentenceField("courseDegrees"),
        SentenceField("utcDate"),          // ddmmyy
        SentenceField("magneticVariation"),
        SentenceField("magneticVariationSide")
    ])
}

public enum NMEA {

    /// 校验和：`$` 与 `*` 之间所有字节的 XOR，两位大写十六进制。
    public static func checksum(_ body: String) -> String {
        var accumulator: UInt8 = 0
        for byte in body.utf8 { accumulator ^= byte }
        return String(format: "%02X", accumulator)
    }

    /// 按字段表拼一条语句。缺值取 `blank`，字段顺序由表决定。
    public static func encode(_ spec: SentenceSpec, _ values: [String: String]) -> String {
        let body = ([spec.talker + spec.kind] + spec.fields.map { values[$0.name] ?? $0.blank })
            .joined(separator: ",")
        return "$" + body + "*" + checksum(body)
    }

    /// 十进制度 → NMEA 的度分格式（度不补零到 3 位，分补到 4 位）。
    /// 纬度最多 2 位度、经度最多 3 位度，由 `degreesWidth` 决定。
    public static func degreesMinutes(
        _ decimal: Double,
        degreesWidth: Int
    ) -> (magnitude: String, hemisphere: String) {
        let hemisphere: String
        switch (degreesWidth, decimal) {
        case (3, _): hemisphere = decimal < 0 ? "W" : "E"
        default:     hemisphere = decimal < 0 ? "S" : "N"
        }
        let absolute = abs(decimal)
        let degrees = Int(absolute)
        let minutes = (absolute - Double(degrees)) * 60
        let magnitude = String(format: "%0\(degreesWidth)d%07.4f", degrees, minutes)
        return (magnitude, hemisphere)
    }

    /// 日期/时间格式化使用 UTC，NMEA 不认本地时区。
    public enum UTC {
        private static let timeFormatter: DateFormatter = {
            let formatter = DateFormatter()
            formatter.locale = Locale(identifier: "en_US_POSIX")
            formatter.timeZone = TimeZone(secondsFromGMT: 0)
            formatter.dateFormat = "HHmmss.SS"
            return formatter
        }()

        private static let dateFormatter: DateFormatter = {
            let formatter = DateFormatter()
            formatter.locale = Locale(identifier: "en_US_POSIX")
            formatter.timeZone = TimeZone(secondsFromGMT: 0)
            formatter.dateFormat = "ddMMyy"
            return formatter
        }()

        public static func time(_ date: Date) -> String { timeFormatter.string(from: date) }
        public static func day(_ date: Date) -> String { dateFormatter.string(from: date) }
    }
}
