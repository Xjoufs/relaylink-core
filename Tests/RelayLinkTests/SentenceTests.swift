import XCTest
@testable import RelayLink

final class SentenceTests: XCTestCase {

    /// 取自 NMEA-0183 的公开示例语句，校验和可独立复算。
    func testKnownChecksumVectors() {
        let ggaBody = "GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"
        let rmcBody = "GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W"
        XCTAssertEqual(NMEA.checksum(ggaBody), "47")
        XCTAssertEqual(NMEA.checksum(rmcBody), "6A")
    }

    func testEncodeFollowsSpecFieldOrder() {
        let sentence = NMEA.encode(SentenceCatalog.gga, [
            "utcTime": "123519",
            "latitude": "4807.038",
            "latitudeHemisphere": "N",
            "longitude": "01131.000",
            "longitudeHemisphere": "E",
            "fixQuality": "1",
            "satellites": "08",
            "horizontalDilution": "0.9",
            "altitude": "545.4",
            "geoidSeparation": "46.9"
        ])
        XCTAssertEqual(sentence, "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    }

    func testEmptyValuesBecomeEmptyFields() {
        let sentence = NMEA.encode(SentenceCatalog.rmc, ["utcTime": "120000"])
        XCTAssertTrue(sentence.hasPrefix("$GPRMC,120000,,,,,,"))
        XCTAssertEqual(sentence.filter { $0 == "*" }.count, 1)
    }

    func testDegreeMinuteConversion() {
        let latitude = NMEA.degreesMinutes(48.1173, degreesWidth: 2)
        XCTAssertEqual(latitude.magnitude, "4807.0380")
        XCTAssertEqual(latitude.hemisphere, "N")

        let longitude = NMEA.degreesMinutes(11.5167, degreesWidth: 3)
        XCTAssertEqual(longitude.magnitude, "01131.0020")
        XCTAssertEqual(longitude.hemisphere, "E")

        XCTAssertEqual(NMEA.degreesMinutes(-33.8688, degreesWidth: 2).hemisphere, "S")
        XCTAssertEqual(NMEA.degreesMinutes(-70.6693, degreesWidth: 3).hemisphere, "W")
    }
}

final class DirectorTests: XCTestCase {

    func testPassiveEmitsNothing() {
        var jitter = JitterSource()
        let director = Director(mode: .passive)
        XCTAssertEqual(director.payload(at: Date(), jitter: &jitter), [])
    }

    /// 同一 seed 必得同一序列：抖动可回放是这条链路可测试的前提。
    func testJitterIsDeterministic() {
        var first = JitterSource(seed: 42)
        var second = JitterSource(seed: 42)
        let base = Position(latitude: 31.2304, longitude: 121.4737, altitude: 12)
        let date = Date(timeIntervalSince1970: 1_700_000_000)

        XCTAssertEqual(Director(mode: .injecting(base)).payload(at: date, jitter: &first),
                       Director(mode: .injecting(base)).payload(at: date, jitter: &second))
    }

    func testJitterStaysWithinDeclaredAmplitude() {
        var jitter = JitterSource(horizontalMeters: 0.6, verticalMeters: 0.3, seed: 7)
        let base = Position(latitude: 31.2304, longitude: 121.4737, altitude: 12)
        for _ in 0..<500 {
            let sampled = jitter.applied(to: base)
            let latitudeMeters = (sampled.latitude - base.latitude) * 111_320
            XCTAssertLessThanOrEqual(abs(latitudeMeters), 0.6 + 1e-9)
            XCTAssertLessThanOrEqual(abs(sampled.altitude - base.altitude), 0.3 + 1e-9)
        }
    }

    /// 降级态必须"还在说话，但自称不可信"：质量 0 与状态 V。
    func testDegradedSpeaksButDisclaims() {
        var jitter = JitterSource()
        let sentences = Director(mode: .degraded).payload(at: Date(), jitter: &jitter)
        XCTAssertEqual(sentences.count, 2)
        XCTAssertTrue(sentences[0].hasPrefix("$GPGGA,"))
        XCTAssertTrue(sentences[0].contains(",0,00,35.0,"))
        XCTAssertTrue(sentences[1].hasPrefix("$GPRMC,"))
        XCTAssertTrue(sentences[1].contains(",V,"))
    }
}
