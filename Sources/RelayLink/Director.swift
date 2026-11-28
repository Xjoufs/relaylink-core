import Foundation

// MARK: - 位置
//
// 表达层选择：位置是一个纯值，抖动是另一个纯值，语句是它们的函数。
// 没有单例、没有全局时钟、没有隐式状态，整条链路可在测试里逐帧断言。

public struct Position: Sendable, Equatable {
    public var latitude: Double
    public var longitude: Double
    public var altitude: Double

    public init(latitude: Double, longitude: Double, altitude: Double = 0) {
        self.latitude = latitude
        self.longitude = longitude
        self.altitude = altitude
    }
}

/// 确定性抖动源：同一 seed 必得同一序列，便于回放测试。
/// 用 xorshift64*，不引第三方依赖。
public struct JitterSource: Sendable {
    public var horizontalMeters: Double
    public var verticalMeters: Double
    private var state: UInt64

    public init(horizontalMeters: Double = 0.6, verticalMeters: Double = 0.3, seed: UInt64 = 0x9E3779B97F4A7C15) {
        self.horizontalMeters = horizontalMeters
        self.verticalMeters = verticalMeters
        self.state = seed == 0 ? 0x9E3779B97F4A7C15 : seed
    }

    /// [-1, 1) 的均匀样本。
    public mutating func unit() -> Double {
        state ^= state >> 12
        state ^= state << 25
        state ^= state >> 27
        let value = state &* 0x2545F4914F6CDD1D
        return Double(value >> 11) / Double(1 << 53) * 2 - 1
    }

    public mutating func applied(to position: Position) -> Position {
        // 1 度纬度约 111_320 m，经度按纬度余弦收缩。
        let latitudeShift = (unit() * horizontalMeters) / 111_320.0
        let cosine = max(cos(position.latitude * .pi / 180), 0.01)
        let longitudeShift = (unit() * horizontalMeters) / (111_320.0 * cosine)
        let altitudeShift = unit() * verticalMeters
        return Position(latitude: position.latitude + latitudeShift,
                        longitude: position.longitude + longitudeShift,
                        altitude: position.altitude + altitudeShift)
    }
}

// MARK: - 内容编排

public struct Director: Sendable {

    public enum Mode: Sendable, Equatable {
        case passive                    // 不产出任何语句
        case injecting(Position)        // 注入合成位置
        case degraded                   // 仍然说话，但明确说"我不可信"
    }

    public var mode: Mode = .passive

    /// 声明给宿主的定位质量。数值来自 SPEC §2.1 的语句格式说明。
    public var fixQuality: Int = 2
    public var satellites: Int = 12
    public var horizontalDilution: Double = 0.5
    public var degradedDilution: Double = 35.0
    /// 静止时给一个非零的极小速度，避免被判定为"冻结"。
    public var idleSpeedKnots: Double = 0.4

    public init(mode: Mode = .passive) {
        self.mode = mode
    }

    /// 一次采样产出的完整语句组。顺序固定：先 GGA 后 RMC。
    public func payload(at date: Date, jitter: inout JitterSource) -> [String] {
        switch mode {
        case .passive:
            return []

        case .injecting(let base):
            let sampled = jitter.applied(to: base)
            let latitude = NMEA.degreesMinutes(sampled.latitude, degreesWidth: 2)
            let longitude = NMEA.degreesMinutes(sampled.longitude, degreesWidth: 3)

            let gga = NMEA.encode(SentenceCatalog.gga, [
                "utcTime": NMEA.UTC.time(date),
                "latitude": latitude.magnitude,
                "latitudeHemisphere": latitude.hemisphere,
                "longitude": longitude.magnitude,
                "longitudeHemisphere": longitude.hemisphere,
                "fixQuality": String(fixQuality),
                "satellites": String(format: "%02d", satellites),
                "horizontalDilution": String(format: "%.1f", horizontalDilution),
                "altitude": String(format: "%.1f", sampled.altitude),
                "geoidSeparation": "0.0",
                "correctionAge": "",
                "stationIdentifier": ""
            ])

            let rmc = NMEA.encode(SentenceCatalog.rmc, [
                "utcTime": NMEA.UTC.time(date),
                "status": "A",
                "latitude": latitude.magnitude,
                "latitudeHemisphere": latitude.hemisphere,
                "longitude": longitude.magnitude,
                "longitudeHemisphere": longitude.hemisphere,
                "speedKnots": String(format: "%.2f", idleSpeedKnots),
                "courseDegrees": "0.0",
                "utcDate": NMEA.UTC.day(date),
                "magneticVariation": "",
                "magneticVariationSide": ""
            ])

            return [gga, rmc]

        case .degraded:
            // 说"我在，但我不知道自己在哪"：质量归零、dilution 拉满、状态置 V。
            // 这比直接沉默更难被判定为断链。
            let gga = NMEA.encode(SentenceCatalog.gga, [
                "utcTime": NMEA.UTC.time(date),
                "fixQuality": "0",
                "satellites": "00",
                "horizontalDilution": String(format: "%.1f", degradedDilution),
                "altitude": "0.0",
                "geoidSeparation": "0.0"
            ])
            let rmc = NMEA.encode(SentenceCatalog.rmc, [
                "utcTime": NMEA.UTC.time(date),
                "status": "V",
                "speedKnots": "0.00",
                "courseDegrees": "0.0",
                "utcDate": NMEA.UTC.day(date)
            ])
            return [gga, rmc]
        }
    }
}

// MARK: - 撤除编排
//
// 状态机给阶段，这里把阶段翻译成具体动作，并负责"只有原生定位真的回来了
// 才宣布恢复"这一条时序约束。

public struct DismantleChoreographer: Sendable {

    public enum Outcome: Sendable, Equatable {
        case waiting          // 继续等
        case finished         // 可以宣布恢复
    }

    public private(set) var stage: Session.DismantleStage?
    /// 收到 `resetLink` 之后开始计时的时刻。
    public private(set) var releasedAt: ContinuousClock.Instant?
    public let minimumQuietPeriod: Duration

    public init(minimumQuietPeriod: Duration = .seconds(2)) {
        self.minimumQuietPeriod = minimumQuietPeriod
    }

    public mutating func begin(_ stage: Session.DismantleStage) {
        self.stage = stage
    }

    /// 链路已摘除。之后必须安静一段时间，再要求原生定位有真实回包。
    public mutating func noteReleased(at instant: ContinuousClock.Instant) {
        releasedAt = instant
    }

    public func evaluate(nativeFixAvailable: Bool, now: ContinuousClock.Instant) -> Outcome {
        guard let releasedAt else { return .waiting }
        guard now - releasedAt >= minimumQuietPeriod else { return .waiting }
        return nativeFixAvailable && stage == .awaitNativeFix ? .finished : .waiting
    }
}
